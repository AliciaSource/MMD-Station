from ..blender_compat import assign_action
from ..execution_guard import scene_access_allowed
import concurrent.futures
import ctypes
import math
import os
import struct
import time
import traceback
from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from pathlib import Path

import bpy
import numpy as np
from bpy.app.handlers import persistent
from mathutils import Matrix, Quaternion, Vector

from ..mmd_ik_runtime import evaluator as ik_evaluator
from ..mmd_rigid_scale import uniform_rigid_world_scale
from .ffi import (
    BodyDesc,
    JointDesc,
    Solver,
    Transform,
    Vec3,
    default_library,
    pmx_euler_to_blender_quaternion,
    transform_to_components,
)
from . import fast_scene, mmd_host, mmd_pose_source, pmx_editor_host, pmx_export, pose_math
from .fast_playback import PlaybackClock, PlaybackPoses
from .pose_pipeline import PoseInputAdapter, PoseView
from .presentation_proxy import PhysicsPresentationProxy, put_back_sources
from .time_driver import PreviewDeadlineScheduler, PreviewTimeDriver


SHAPES = {"SPHERE": 0, "BOX": 1, "CAPSULE": 2}
SUPPORTED_IMPORT_SCALES = (0.08, 0.1)
_ACTIVE_SESSIONS = {}
_ACTIVE_WORLDS = {}
_STEP_EXECUTOR = None
_SOURCE_PHYSICS_CACHE = {}
_RUNTIME_SUSPENDED = False
_MIN_TIMER_DELAY = 0.001
_VIEW_LAYER_UPDATE_DEPTH = 0
_TIMER_DEADLINE = PreviewDeadlineScheduler(minimum_delay=_MIN_TIMER_DELAY)
_REST_MATRIX_KEY = "mmd_station_physics_rest_matrix"
# The solvers' fixed step, as the single-precision value they use.
_FIXED_STEP_SECONDS = float(np.float32(1.0 / 60.0))
_POSED_MATRIX_KEY = "mmd_station_physics_posed_matrix"


def _update_view_layer():
    global _VIEW_LAYER_UPDATE_DEPTH
    _VIEW_LAYER_UPDATE_DEPTH += 1
    try:
        bpy.context.view_layer.update()
    finally:
        _VIEW_LAYER_UPDATE_DEPTH -= 1


def _tag_view3d_redraw():
    window_manager = getattr(bpy.context, "window_manager", None)
    if window_manager is None:
        return
    for window in window_manager.windows:
        screen = window.screen
        if screen is None:
            continue
        for area in screen.areas:
            if area.type == "VIEW_3D":
                area.tag_redraw()


def _uniform_world_scale(obj, tolerance=1.0e-4):
    return uniform_rigid_world_scale(obj, tolerance)


def _supported_import_scale(value, tolerance=1.0e-4):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    for supported in SUPPORTED_IMPORT_SCALES:
        if abs(value - supported) <= supported * tolerance:
            return supported
    return None


def _native_model_import_scale(root, tolerance=1.0e-4):
    import_scale = float(root.empty_display_size) * 0.2
    supported = _supported_import_scale(import_scale, tolerance)
    if supported is not None:
        return supported
    stored = root.get("spx_mmd_import_scale")
    supported = _supported_import_scale(stored, tolerance)
    if supported is not None:
        return supported
    return 0.08


def _inspect_model_import_scale(root, tolerance=1.0e-4):
    native_scale = _native_model_import_scale(root, tolerance)
    selected_scale = _supported_import_scale(
        getattr(root, "spx_mmd_import_scale_override", "0.08"),
        tolerance,
    )
    if selected_scale is None:
        selected_scale = native_scale
    return selected_scale, selected_scale != native_scale


def _model_import_scale(root, tolerance=1.0e-4):
    import_scale, _overridden = _inspect_model_import_scale(root, tolerance)
    return import_scale


def _model_api():
    from ..mmd_physics import _mmd_api

    model_api, _rigid_api, _rigid_module = _mmd_api()
    return model_api


def _model_armature(root):
    return _model_api().find_armature_object(root)


def _model_motion_anchor(armature):
    return armature.matrix_world.copy()


def _rigid_objects(root):
    return [
        obj
        for obj in _model_api().iterate_rigid_body_objects(root)
        if obj.rigid_body is not None
    ]


def _joint_objects(root):
    return [
        obj
        for obj in _model_api().iterate_joint_objects(root)
        if obj.rigid_body_constraint is not None
    ]


def _matrix_values(matrix):
    return [matrix[row][column] for row in range(4) for column in range(4)]


def _stored_matrix(obj, key=_REST_MATRIX_KEY):
    values = obj.get(key)
    if values is None or len(values) != 16:
        return None
    return Matrix(tuple(tuple(values[index:index + 4]) for index in range(0, 16, 4)))


def _alignment_rest_matrix(obj, captured_matrix, refresh):
    """The rest matrix "update rigid body/Joint to current pose" works from, kept on
    the object.

    An object the operator has placed before carries its rest matrix and the matrix
    it was given. Still where it was put, its rest matrix stands; changed since, the
    change is taken back to the rest pose with it. An object placed by a version that
    did not record where keeps its stored rest matrix unless the armature is in rest
    position, when what it shows now becomes the rest, as it always did.
    """
    rest = _stored_matrix(obj)
    posed = _stored_matrix(obj, _POSED_MATRIX_KEY)
    if rest is not None and posed is not None:
        if _matrix_changed(captured_matrix, posed):
            rest = rest @ posed.inverted_safe() @ captured_matrix
    elif rest is None or refresh:
        rest = captured_matrix.copy()
    obj[_REST_MATRIX_KEY] = _matrix_values(rest)
    return rest


def _pose_deltas(armature, rigids, joints):
    """Per object, the transform from the rest pose to the current one: a rigid body
    goes with its bone, a joint with its first body, or its second when the first has
    no bone. Objects that go with nothing are left out."""
    armature_world = armature.matrix_world.copy()
    rigid_deltas = {}
    for rigid in rigids:
        bone_name = rigid.mmd_rigid.bone
        pose_bone = armature.pose.bones.get(bone_name) if bone_name else None
        if pose_bone is None:
            continue
        rest_bone_world = armature_world @ pose_bone.bone.matrix_local
        pose_bone_world = armature_world @ pose_bone.matrix
        rigid_deltas[rigid] = pose_bone_world @ rest_bone_world.inverted_safe()
    deltas = dict(rigid_deltas)
    for joint in joints:
        constraint = joint.rigid_body_constraint
        anchor = constraint.object1 if constraint is not None else None
        if anchor not in rigid_deltas and constraint is not None:
            anchor = constraint.object2
        delta = rigid_deltas.get(anchor)
        if delta is not None:
            deltas[joint] = delta
    return deltas


def _physics_rest_world(obj, pose_delta):
    """Where a rigid body or joint object stands in the rest pose, and whether that
    is somewhere else than where it stands now.

    Normally it stands there. "Update rigid body/Joint to current pose" moves these
    objects onto a pose and leaves on each its rest matrix and the matrix it gave it:
    an object still where it was put is at its rest matrix, one changed since is taken
    back by the same transform. An object moved by a version that did not record
    where counts as moved only while it stands exactly where the current pose would
    put it, which is how such a file is left by "update, then preview".
    """
    current = obj.matrix_world
    rest = _stored_matrix(obj)
    if rest is None:
        return current.copy(), False
    posed = _stored_matrix(obj, _POSED_MATRIX_KEY)
    if posed is not None:
        if not _matrix_changed(current, posed):
            return rest, _matrix_changed(current, rest)
        return rest @ posed.inverted_safe() @ current, True
    if (
        pose_delta is not None
        and _matrix_changed(current, rest)
        and not _matrix_changed(current, pose_delta @ rest)
    ):
        return rest, True
    return current.copy(), False


def _authored_object_world_matrix(obj, cache=None):
    cache = {} if cache is None else cache
    stored = cache.get(obj)
    if stored is not None:
        return stored.copy()
    if obj.parent is None:
        matrix = obj.matrix_basis.copy()
    else:
        matrix = (
            _authored_object_world_matrix(obj.parent, cache)
            @ obj.matrix_parent_inverse
            @ obj.matrix_basis
        )
    cache[obj] = matrix.copy()
    return matrix


def _object_channels(obj):
    """An object's own transform values, exactly as stored."""
    return (
        obj.location.copy(),
        obj.rotation_euler.copy(),
        obj.rotation_quaternion.copy(),
        tuple(obj.rotation_axis_angle),
        obj.scale.copy(),
    )


def _restore_object_channels(obj, channels):
    location, euler, quaternion, axis_angle, scale = channels
    obj.location = location
    obj.rotation_euler = euler
    obj.rotation_quaternion = quaternion
    obj.rotation_axis_angle = axis_angle
    obj.scale = scale


def _physics_alignment_source_action(armature):
    animation_data = armature.animation_data
    action = animation_data.action if animation_data is not None else None
    if action is None or not action.get("mmd_station_physics_generated", False):
        return action
    source_uid = str(action.get("mmd_station_physics_source_uid", ""))
    source = next(
        (
            candidate
            for candidate in bpy.data.actions
            if not candidate.get("mmd_station_physics_generated", False)
            and str(candidate.get("mmd_station_action_uid", "")) == source_uid
        ),
        None,
    )
    if source is None:
        raise RuntimeError("当前物理烘焙结果对应的源 Action 已不存在，无法安全更新刚体")
    return source


def align_model_physics_to_pose(root):
    if root is None:
        raise RuntimeError("请先选择 MMD 模型")
    if is_running(root):
        raise RuntimeError("请先停止该模型的物理预览")
    armature = _model_armature(root)
    if armature is None:
        raise RuntimeError("所选 MMD 模型没有 Armature")
    rigids = _rigid_objects(root)
    joints = _joint_objects(root)
    if not rigids:
        raise RuntimeError("所选 MMD 模型没有刚体")

    original_pose_position = armature.data.pose_position
    original_action = (
        armature.animation_data.action
        if armature.animation_data is not None
        else None
    )
    alignment_action = _physics_alignment_source_action(armature)
    authored_matrix_cache = {}
    captured_rigids = {
        obj: _authored_object_world_matrix(obj, authored_matrix_cache)
        for obj in rigids
    }
    captured_joints = {
        obj: _authored_object_world_matrix(obj, authored_matrix_cache)
        for obj in joints
    }

    refresh_references = original_pose_position == "REST"
    rigid_rest_matrices = {
        obj: _alignment_rest_matrix(obj, captured_rigids[obj], refresh_references)
        for obj in rigids
    }
    joint_rest_matrices = {
        obj: _alignment_rest_matrix(obj, captured_joints[obj], refresh_references)
        for obj in joints
    }
    aligned_rigids = 0
    rigid_body_world = bpy.context.scene.rigidbody_world
    rigid_body_world_enabled = bool(
        rigid_body_world is not None and rigid_body_world.enabled
    )
    if rigid_body_world_enabled:
        rigid_body_world.enabled = False
        _update_view_layer()
    alignment_completed = False
    try:
        if alignment_action is not original_action:
            assign_action(armature.animation_data, alignment_action)
            dynamic_bones = {
                rigid.mmd_rigid.bone
                for rigid in rigids
                if int(rigid.mmd_rigid.type) != 0 and rigid.mmd_rigid.bone
            }
            for bone_name in dynamic_bones:
                pose_bone = armature.pose.bones.get(bone_name)
                if pose_bone is not None:
                    pose_bone.matrix_basis.identity()
            armature.update_tag(refresh={"OBJECT"})
            current_frame = bpy.context.scene.frame_current
            current_subframe = bpy.context.scene.frame_subframe
            bpy.context.scene.frame_set(current_frame, subframe=current_subframe)
            _update_view_layer()
        deltas = _pose_deltas(armature, rigids, joints)
        for rigid in rigids:
            delta = deltas.get(rigid)
            if delta is None:
                continue
            rigid.matrix_world = delta @ rigid_rest_matrices[rigid]
            aligned_rigids += 1

        aligned_joints = 0
        for joint in joints:
            delta = deltas.get(joint)
            if delta is None:
                continue
            joint.matrix_world = delta @ joint_rest_matrices[joint]
            aligned_joints += 1
        # Where each object was put, so that previews and the next update can tell an
        # object still standing there from one changed since.
        posed_matrix_cache = {}
        for obj in (*rigids, *joints):
            obj[_POSED_MATRIX_KEY] = _matrix_values(
                _authored_object_world_matrix(obj, posed_matrix_cache)
            )
        _update_view_layer()
        alignment_completed = True
    except Exception:
        if alignment_action is not original_action:
            assign_action(armature.animation_data, original_action)
            armature.update_tag(refresh={"OBJECT"})
            bpy.context.scene.frame_set(
                bpy.context.scene.frame_current,
                subframe=bpy.context.scene.frame_subframe,
            )
            _update_view_layer()
        raise
    finally:
        if rigid_body_world_enabled and not alignment_completed:
            rigid_body_world.enabled = True
            _update_view_layer()
    _tag_view3d_redraw()
    return aligned_rigids, aligned_joints


def _proxy_physics_objects(proxy, objects):
    proxy_id = str(proxy.get("surface_proxy_physics_id", ""))
    return {
        obj
        for obj in objects
        if (
            proxy_id
            and obj.get("surface_proxy_physics_id") == proxy_id
        )
        or obj.get("surface_proxy_object") == proxy.name
    }


def _set_bone_connections(armature, values):
    if not values:
        return
    view_layer = bpy.context.view_layer
    previous_active = view_layer.objects.active
    previous_mode = previous_active.mode if previous_active is not None else "OBJECT"
    previous_selection = list(bpy.context.selected_objects)
    if previous_active is not None and previous_mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")
    for obj in previous_selection:
        obj.select_set(False)
    armature.select_set(True)
    view_layer.objects.active = armature
    bpy.ops.object.mode_set(mode="EDIT")
    try:
        for name, use_connect in values.items():
            edit_bone = armature.data.edit_bones.get(name)
            if edit_bone is not None and edit_bone.parent is not None:
                edit_bone.use_connect = use_connect
    finally:
        bpy.ops.object.mode_set(mode="OBJECT")
        armature.select_set(False)
        for obj in previous_selection:
            obj.select_set(True)
        view_layer.objects.active = previous_active
        if previous_active is not None and previous_mode != "OBJECT":
            bpy.ops.object.mode_set(mode=previous_mode)


def _unanchored_dynamic_components(rigids, joints):
    body_indices = {obj: index for index, obj in enumerate(rigids)}
    neighbors = [set() for _rigid in rigids]
    for joint in joints:
        constraint = joint.rigid_body_constraint
        first = body_indices.get(constraint.object1)
        second = body_indices.get(constraint.object2)
        if first is None or second is None or first == second:
            continue
        neighbors[first].add(second)
        neighbors[second].add(first)

    components = []
    remaining = set(range(len(rigids)))
    while remaining:
        pending = [remaining.pop()]
        component = set(pending)
        while pending:
            current = pending.pop()
            for neighbor in neighbors[current]:
                if neighbor in remaining:
                    remaining.remove(neighbor)
                    component.add(neighbor)
                    pending.append(neighbor)
        if any(int(rigids[index].mmd_rigid.type) == 0 for index in component):
            continue
        dynamic = [
            rigids[index].name
            for index in sorted(component)
            if int(rigids[index].mmd_rigid.type) != 0
        ]
        if dynamic:
            components.append(tuple(dynamic))
    return tuple(components)


def _bone_depth(pose_bone):
    depth = 0
    parent = pose_bone.parent
    while parent is not None:
        depth += 1
        parent = parent.parent
    return depth


def _transform_rows(values):
    """Solver transforms as rows of px, py, pz, qx, qy, qz, qw."""
    if isinstance(values, ctypes.Array):
        return np.frombuffer(values, dtype=np.float32).reshape(-1, 7)
    return np.array(
        [
            (
                value.position.x, value.position.y, value.position.z,
                value.rotation.x, value.rotation.y, value.rotation.z, value.rotation.w,
            )
            for value in values
        ],
        dtype=np.float32,
    ).reshape(-1, 7)


def _resolve_hierarchical_bone_targets(
    armature,
    animation_pose,
    physics_targets,
    ordered_bones=None,
):
    resolved = {}
    if ordered_bones is None:
        ordered_bones = sorted(armature.pose.bones, key=_bone_depth)
    for pose_bone in ordered_bones:
        animation_matrix = animation_pose[pose_bone.name]
        parent = pose_bone.parent
        if parent is None:
            inherited = animation_matrix
        else:
            local_animation = animation_pose[parent.name].inverted_safe() @ animation_matrix
            inherited = resolved[parent.name] @ local_animation
        target = physics_targets.get(pose_bone.name)
        if target is not None:
            mode, physics_matrix = target
            if mode == 2:
                inherited = Matrix.LocRotScale(
                    inherited.translation,
                    physics_matrix.to_quaternion(),
                    inherited.to_scale(),
                )
            else:
                inherited = physics_matrix
        resolved[pose_bone.name] = inherited
    return resolved


def _pmx_native_matrix_transform(matrix, import_scale, library=None):
    position, rotation, _object_scale = matrix.decompose()
    euler = rotation.to_euler("YXZ")
    pmx_euler = (-float(euler.x), -float(euler.z), -float(euler.y))
    export_scale = 1.0 / import_scale
    return Transform(
        Vec3.from_value(tuple(float(value) * export_scale for value in position)),
        pmx_euler_to_blender_quaternion(pmx_euler, library=library),
    )


def _pmx_native_object_transform(obj, import_scale, library=None, rest_world=None):
    """``rest_world``: the object's rest matrix when it stands somewhere else."""
    transform = _pmx_native_matrix_transform(
        obj.matrix_world if rest_world is None else rest_world,
        import_scale,
        library=library,
    )
    if library is None or library.path.name != "mmd_physics_solver_mmd_abi6.dll":
        return transform
    pmx_euler = _pmx_source_euler(obj, rest_world)
    return Transform(
        transform.position,
        pmx_euler_to_blender_quaternion(
            (pmx_euler.x, pmx_euler.y, pmx_euler.z),
            library=library,
        ),
    )


def _pmx_source_euler(obj, rest_world=None):
    if rest_world is None:
        euler = obj.rotation_euler
    else:
        euler = rest_world.decompose()[1].to_euler("YXZ")
    return Vec3(-float(euler.x), -float(euler.z), -float(euler.y))


def _mmd_physics_name(obj, attribute):
    value = getattr(obj, attribute)
    return value.name_j or value.name_e or obj.name


def _read_pmx_physics(path, bones=None):
    """Name, rigid bodies and joints of a PMX. The bones are appended to a given list."""
    data = memoryview(Path(path).read_bytes())
    offset = 0

    def read(format_string):
        nonlocal offset
        values = struct.unpack_from("<" + format_string, data, offset)
        offset += struct.calcsize("<" + format_string)
        return values[0] if len(values) == 1 else values

    def skip(size):
        nonlocal offset
        offset += size
        if offset > len(data):
            raise ValueError("PMX data is truncated")

    def text():
        nonlocal offset
        size = read("i")
        raw = bytes(data[offset:offset + size])
        offset += size
        return raw.decode(encoding, errors="replace")

    if bytes(data[:4]) != b"PMX ":
        raise ValueError("Not a PMX file")
    offset = 8
    header_size = read("B")
    header = bytes(data[offset:offset + header_size])
    skip(header_size)
    if len(header) < 8:
        raise ValueError("Invalid PMX header")
    encoding = "utf-16-le" if header[0] == 0 else "utf-8"
    additional_uvs = header[1]
    vertex_index_size = header[2]
    texture_index_size = header[3]
    material_index_size = header[4]
    bone_index_size = header[5]
    morph_index_size = header[6]
    rigid_index_size = header[7]

    model_name = text()
    text()
    text()
    text()

    for _index in range(read("i")):
        skip(32 + additional_uvs * 16)
        deform = read("B")
        if deform == 0:
            skip(bone_index_size)
        elif deform == 1:
            skip(bone_index_size * 2 + 4)
        elif deform in {2, 4}:
            skip(bone_index_size * 4 + 16)
        elif deform == 3:
            skip(bone_index_size * 2 + 40)
        else:
            raise ValueError(f"Unsupported PMX vertex deform {deform}")
        skip(4)
    skip(read("i") * vertex_index_size)
    for _index in range(read("i")):
        text()
    for _index in range(read("i")):
        text()
        text()
        skip(66 + texture_index_size * 2)
        shared_toon = read("B")
        skip(1 if shared_toon else texture_index_size)
        text()
        skip(4)
    bone_index = {1: "b", 2: "h", 4: "i"}[bone_index_size]
    for _index in range(read("i")):
        name = text()
        text()
        bone = {
            "name": name,
            "position": read("3f"),
            "parent": read(bone_index),
            "level": read("i"),
        }
        flags = read("H")
        skip(bone_index_size if flags & 0x0001 else 12)
        if flags & (0x0100 | 0x0200):
            bone["append"] = (read(bone_index), read("f"), flags & 0x0100, flags & 0x0200)
        if flags & 0x0400:
            bone["axis"] = read("3f")
        if flags & 0x0800:
            skip(24)
        if flags & 0x2000:
            skip(4)
        if flags & 0x0020:
            target, loops, limit = read(bone_index), read("i"), read("f")
            links = []
            for _link in range(read("i")):
                link = read(bone_index)
                links.append((link, read("6f") if read("B") else None))
            bone["ik"] = {"target": target, "loops": loops, "limit": limit, "links": links}
        if bones is not None:
            bones.append(bone)
    for _index in range(read("i")):
        text()
        text()
        skip(1)
        morph_type = read("B")
        count = read("i")
        sizes = {
            0: morph_index_size + 4,
            1: vertex_index_size + 12,
            2: bone_index_size + 28,
            3: vertex_index_size + 16,
            4: vertex_index_size + 16,
            5: vertex_index_size + 16,
            6: vertex_index_size + 16,
            7: vertex_index_size + 16,
            8: material_index_size + 113,
            9: morph_index_size + 4,
            10: rigid_index_size + 25,
        }
        if morph_type not in sizes:
            raise ValueError(f"Unsupported PMX morph type {morph_type}")
        skip(count * sizes[morph_type])
    for _index in range(read("i")):
        text()
        text()
        skip(1)
        for _element in range(read("i")):
            kind = read("B")
            skip(morph_index_size if kind else bone_index_size)

    rigids = []
    for _index in range(read("i")):
        name = text()
        text()
        skip(bone_index_size + 4)
        size = read("3f")
        skip(12)
        rotation = read("3f")
        mass = read("f")
        skip(17)
        rigids.append((name, rotation, size, mass, len(rigids)))

    joints = []
    for _index in range(read("i")):
        name = text()
        text()
        skip(1 + rigid_index_size * 2 + 12)
        rotation = read("3f")
        minimum_location = read("3f")
        maximum_location = read("3f")
        minimum_rotation = read("3f")
        maximum_rotation = read("3f")
        spring_constant = read("3f")
        spring_rotation_constant = read("3f")
        joints.append((
            name,
            rotation,
            minimum_location,
            maximum_location,
            minimum_rotation,
            maximum_rotation,
            spring_constant,
            spring_rotation_constant,
        ))
    return model_name, rigids, joints


def _load_source_physics(root, rigids, joints, moved_rest=lambda obj: None):
    import_folder = root.get("import_folder")
    if not import_folder:
        return None
    rigid_names = [_mmd_physics_name(obj, "mmd_rigid") for obj in rigids]
    joint_names = [_mmd_physics_name(obj, "mmd_joint") for obj in joints]
    required_rigids = Counter(rigid_names)
    required_joints = Counter(joint_names)
    candidates = []
    for path in Path(import_folder).glob("*.pmx"):
        key = (str(path), path.stat().st_mtime_ns)
        source = _SOURCE_PHYSICS_CACHE.get(key)
        if source is None:
            source = _read_pmx_physics(path)
            _SOURCE_PHYSICS_CACHE[key] = source
        model_name, source_rigids, source_joints = source
        source_rigid_counts = Counter(item[0] for item in source_rigids)
        source_joint_counts = Counter(item[0] for item in source_joints)
        if any(source_rigid_counts[name] < count for name, count in required_rigids.items()):
            continue
        if any(source_joint_counts[name] < count for name, count in required_joints.items()):
            continue
        candidates.append((
            model_name in {root.mmd_root.name, root.mmd_root.name_e},
            len(source_rigids) == len(rigids),
            len(source_joints) == len(joints),
            source_rigids,
            source_joints,
            path,
        ))
    if not candidates:
        return None
    (
        _name_match,
        _rigid_count_match,
        _joint_count_match,
        source_rigids,
        source_joints,
        source_path,
    ) = max(candidates, key=lambda item: item[:3])

    def aligned_source_items(objects, source_items, attribute):
        by_name = defaultdict(deque)
        for item in source_items:
            by_name[item[0]].append(item)
        values = []
        for obj in objects:
            fallback = _pmx_source_euler(obj, moved_rest(obj))
            matches = by_name[_mmd_physics_name(obj, attribute)]
            if not matches:
                values.append(None)
                continue
            item = matches.popleft()
            rotation = item[1]
            fallback_values = (fallback.x, fallback.y, fallback.z)
            if max(abs(a - b) for a, b in zip(fallback_values, rotation)) > 2.0e-5:
                values.append(None)
            else:
                values.append(item)
        return values

    rigid_items = aligned_source_items(
        rigids,
        source_rigids,
        "mmd_rigid",
    )
    joint_items = aligned_source_items(joints, source_joints, "mmd_joint")

    return (
        [Vec3.from_value(item[1]) if item is not None else _pmx_source_euler(obj, moved_rest(obj))
         for obj, item in zip(rigids, rigid_items)],
        [Vec3.from_value(item[1]) if item is not None else _pmx_source_euler(obj, moved_rest(obj))
         for obj, item in zip(joints, joint_items)],
        rigid_items,
        joint_items,
        source_path,
    )


def _apply_source_joint_values(descs, source_items):
    for desc, item in zip(descs, source_items):
        if item is None:
            continue
        minimum_location = item[2]
        maximum_location = item[3]
        minimum_rotation = item[4]
        maximum_rotation = item[5]
        linear_spring = item[6]
        angular_spring = item[7]
        desc.linear_lower = Vec3(
            minimum_location[0], minimum_location[2], minimum_location[1])
        desc.linear_upper = Vec3(
            maximum_location[0], maximum_location[2], maximum_location[1])
        desc.angular_upper = Vec3(
            -minimum_rotation[0], -minimum_rotation[2], -minimum_rotation[1])
        desc.angular_lower = Vec3(
            -maximum_rotation[0], -maximum_rotation[2], -maximum_rotation[1])
        desc.linear_spring = Vec3(
            linear_spring[0], linear_spring[2], linear_spring[1])
        desc.angular_spring = Vec3(
            angular_spring[0], angular_spring[2], angular_spring[1])


def _apply_source_body_values(descs, source_items, library):
    for desc, item in zip(descs, source_items):
        if item is None:
            continue
        size = item[2]
        if int(desc.shape) == 1:
            desc.size = Vec3(size[0], size[2], size[1])
        else:
            desc.size = Vec3(size[0], size[1], size[2])
        desc.mass = item[3]
        desc.transform.rotation = pmx_euler_to_blender_quaternion(
            item[1],
            library=library,
        )


def _mmd_position_roundtrip(position, bone_position):
    def float32(value):
        return ctypes.c_float(value).value

    return Vec3(
        float32(float32(position.x - bone_position.x) + bone_position.x),
        float32(float32(position.y - bone_position.y) + bone_position.y),
        float32(float32(position.z - bone_position.z) + bone_position.z),
    )


def _body_desc(
    obj,
    armature,
    import_scale=1.0,
    library=None,
    rest_world=None,
    armature_world=None,
):
    """A body where it stands in the rest pose, bound to its bone's rest pose.

    ``rest_world``: the object's rest matrix when it stands somewhere else;
    ``armature_world``: the armature's world matrix the rest pose is taken in.
    """
    rigid = obj.mmd_rigid
    body = obj.rigid_body
    blocked = tuple(rigid.collision_group_mask)
    collision_mask = sum(1 << index for index, value in enumerate(blocked) if not value)
    pose_bone = armature.pose.bones.get(rigid.bone) if rigid.bone else None
    if armature_world is None:
        armature_world = armature.matrix_world
    object_world = obj.matrix_world if rest_world is None else rest_world
    bone_world = armature_world @ pose_bone.bone.matrix_local if pose_bone else object_world
    object_scale = _uniform_world_scale(obj)
    export_scale = 1.0 / import_scale
    shape_size = Vector(rigid.size) * object_scale
    shape_size *= export_scale
    object_transform = _pmx_native_object_transform(
        obj,
        import_scale,
        library=library,
        rest_world=rest_world,
    )
    bone_transform = _pmx_native_matrix_transform(bone_world, import_scale, library=library)
    if (
        pose_bone is not None
        and library is not None
        and library.path.name == "mmd_physics_solver_mmd_abi6.dll"
    ):
        rest_bone_world = armature_world @ pose_bone.bone.head_local
        rest_bone_position = Vec3.from_value(
            tuple(float(value) * export_scale for value in rest_bone_world)
        )
        object_transform = Transform(
            _mmd_position_roundtrip(object_transform.position, rest_bone_position),
            object_transform.rotation,
        )
    return BodyDesc(
        int(rigid.type),
        SHAPES.get(rigid.shape, 0),
        object_transform,
        bone_transform,
        int(pose_bone is not None),
        Vec3.from_value(shape_size),
        max(float(body.mass), 0.0),
        float(body.linear_damping),
        float(body.angular_damping),
        float(body.restitution),
        float(body.friction),
        int(rigid.collision_group_number),
        collision_mask,
    )


def _constraint_vector(constraint, pattern):
    return Vec3(
        float(getattr(constraint, pattern.format(axis="x"))),
        float(getattr(constraint, pattern.format(axis="y"))),
        float(getattr(constraint, pattern.format(axis="z"))),
    )


def _scaled_vec3(value, scale):
    return Vec3.from_value(Vector((value.x, value.y, value.z)) * scale)


def _matrix_changed(first, second, epsilon=1.0e-5):
    if first == second:
        return False
    return any(
        abs(first[row][column] - second[row][column]) > epsilon
        for row in range(4)
        for column in range(4)
    )


def _scene_frame_rate(scene):
    fps_base = float(scene.render.fps_base)
    fps = float(scene.render.fps) / fps_base if fps_base > 0.0 else 60.0
    return max(fps, 1.0e-6)


def _scene_time_seconds(scene):
    return (
        float(scene.frame_current) + float(scene.frame_subframe)
    ) / _scene_frame_rate(scene)


def _scene_is_playing(scene):
    window_manager = getattr(bpy.context, "window_manager", None)
    if window_manager is not None:
        for window in window_manager.windows:
            screen = window.screen
            if window.scene is scene and screen is not None and screen.is_animation_playing:
                return True
    screen = getattr(bpy.context, "screen", None)
    return bool(screen is not None and screen.is_animation_playing)


def _joint_desc(obj, body_indices, import_scale=1.0, library=None, rest_world=None):
    constraint = obj.rigid_body_constraint
    if constraint.object1 not in body_indices or constraint.object2 not in body_indices:
        return None
    joint = obj.mmd_joint
    object_scale = _uniform_world_scale(obj)
    export_scale = 1.0 / import_scale
    linear_lower = _constraint_vector(constraint, "limit_lin_{axis}_lower")
    linear_upper = _constraint_vector(constraint, "limit_lin_{axis}_upper")
    linear_lower = _scaled_vec3(linear_lower, object_scale * export_scale)
    linear_upper = _scaled_vec3(linear_upper, object_scale * export_scale)
    return JointDesc(
        body_indices[constraint.object1],
        body_indices[constraint.object2],
        _pmx_native_object_transform(obj, import_scale, library=library, rest_world=rest_world),
        linear_lower,
        linear_upper,
        _constraint_vector(constraint, "limit_ang_{axis}_lower"),
        _constraint_vector(constraint, "limit_ang_{axis}_upper"),
        Vec3.from_value(joint.spring_linear),
        Vec3.from_value(joint.spring_angular),
    )


class PreviewSession:
    def __init__(self, scene, settings, root, armature=None, fast_display=None):
        self.scene = scene
        self.settings = settings
        self.root = root
        self.root_name = root.name
        self.preview_scope = settings.preview_scope
        self.solver_target = settings.preview_solver_target
        # The PMX Editor DLL is driven the way PMX Editor drives its own
        # (pmx_editor_host), on the values a PMX exported now would hold.
        self.editor_drive = self.solver_target == "PMX"
        self.editor_model = None
        self.fast_display = (
            getattr(settings, "preview_display_mode", "BLENDER") == "FAST"
            if fast_display is None
            else bool(fast_display)
        )
        self.fast_presenter = None
        self.fast_scene = None
        self.playback_poses = None
        self.library = default_library(self.solver_target)
        self.import_scale = _model_import_scale(root)
        self.world_scale = 1.0 / self.import_scale
        self.armature = armature or _model_armature(root)
        if self.armature is None:
            raise RuntimeError("所选 MMD 模型没有 Armature")
        self.armature_name = self.armature.name
        self.motion_anchor_origin = _model_motion_anchor(self.armature)
        self.saved_root_matrix = root.matrix_world.copy()
        self.saved_armature_matrix = self.armature.matrix_world.copy()
        self.saved_pose_basis = {
            pose_bone.name: pose_bone.matrix_basis.copy()
            for pose_bone in self.armature.pose.bones
        }
        self._saved_channels = tuple(
            np.empty(len(self.armature.pose.bones) * width, dtype=np.float32)
            for width in (3, 4, 3)
        )
        for name, buffer in zip(
            ("location", "rotation_quaternion", "scale"),
            self._saved_channels,
        ):
            self.armature.pose.bones.foreach_get(name, buffer)
        all_rigids = _rigid_objects(root)
        all_joints = _joint_objects(root)
        self.saved_rigid_matrices = {
            rigid.name: rigid.matrix_world.copy() for rigid in all_rigids
        }
        self.saved_joint_matrices = {
            joint.name: joint.matrix_world.copy() for joint in all_joints
        }
        self.saved_object_channels = {
            obj.name: _object_channels(obj) for obj in (*all_rigids, *all_joints)
        }
        if settings.preview_scope == "CURRENT_PROXY":
            proxy = settings.physics_proxy
            if proxy is None:
                raise RuntimeError("当前代理预览需要先选择“当前代理网格”")
            proxy_objects = _proxy_physics_objects(
                proxy,
                [*all_rigids, *all_joints],
            )
            proxy_rigids = {obj for obj in all_rigids if obj in proxy_objects}
            if not proxy_rigids:
                raise RuntimeError("当前代理尚未生成可预览的刚体")
            self.rigids = [
                obj
                for obj in all_rigids
                if obj in proxy_rigids or int(obj.mmd_rigid.type) == 0
            ]
            joint_objects = [obj for obj in all_joints if obj in proxy_objects]
        else:
            self.rigids = all_rigids
            joint_objects = all_joints
        if not self.rigids:
            raise RuntimeError("所选 MMD 模型没有可预览的刚体")
        if self.editor_drive:
            self.rigids = pmx_export.export_order(self.rigids)
            joint_objects = pmx_export.export_order(joint_objects)
        self.rigid_names = [rigid.name for rigid in self.rigids]
        self.dynamic_rigid_count = sum(
            int(rigid.mmd_rigid.type) != 0 for rigid in self.rigids
        )
        dynamic_bone_names = {
            rigid.mmd_rigid.bone
            for rigid in self.rigids
            if int(rigid.mmd_rigid.type) != 0 and rigid.mmd_rigid.bone
        }
        self.saved_bone_connections = {
            name: self.armature.data.bones[name].use_connect
            for name in dynamic_bone_names
            if name in self.armature.data.bones
            and self.armature.data.bones[name].parent is not None
            and self.armature.data.bones[name].use_connect
        }
        self.unanchored_dynamic_components = _unanchored_dynamic_components(
            self.rigids,
            joint_objects,
        )
        try:
            _set_bone_connections(
                self.armature,
                {name: False for name in self.saved_bone_connections},
            )
            _update_view_layer()
            # Where every rigid body and joint stands in the rest pose. Taken once:
            # resets put the objects back as they are now.
            deltas = _pose_deltas(self.armature, all_rigids, all_joints)
            self.rest_worlds = {
                obj.name: _physics_rest_world(obj, deltas.get(obj))
                for obj in (*all_rigids, *all_joints)
            }
            body_indices = {obj: index for index, obj in enumerate(self.rigids)}
            joint_descs = []
            joint_source_eulers = []
            self.joints = []
            if self.editor_drive:
                # The file holds every joint, in the exporter's order.
                self.joints = list(joint_objects)
                joint_objects = ()
            for joint in joint_objects:
                desc = _joint_desc(
                    joint,
                    body_indices,
                    self.import_scale,
                    library=self.library,
                    rest_world=self._moved_rest(joint),
                )
                if desc is not None and desc.body_a != desc.body_b:
                    joint_descs.append(desc)
                    joint_source_eulers.append(
                        _pmx_source_euler(joint, self._moved_rest(joint))
                    )
                    self.joints.append(joint)
            self.joint_names = [joint.name for joint in self.joints]
            if self.editor_drive:
                self._build_editor_descriptors()
            else:
                self.body_descs = [
                    _body_desc(
                        obj,
                        self.armature,
                        self.import_scale,
                        library=self.library,
                        rest_world=self._moved_rest(obj),
                        armature_world=self.saved_armature_matrix,
                    )
                    for obj in self.rigids
                ]
                self.joint_descs = joint_descs
                self.body_source_eulers = [
                    _pmx_source_euler(obj, self._moved_rest(obj)) for obj in self.rigids
                ]
                self.joint_source_eulers = joint_source_eulers
            self.source_pmx_path = None
            self.source_rigid_indices = (None,) * len(self.rigids)
            source_physics = (
                _load_source_physics(self.root, self.rigids, self.joints, self._moved_rest)
                if self.solver_target == "MMD"
                else None
            )
            if source_physics is not None:
                (
                    self.body_source_eulers,
                    self.joint_source_eulers,
                    source_body_items,
                    source_joint_items,
                    self.source_pmx_path,
                ) = source_physics
                self.source_rigid_indices = tuple(
                    None if item is None else item[4]
                    for item in source_body_items
                )
                _apply_source_body_values(
                    self.body_descs,
                    source_body_items,
                    self.library,
                )
                _apply_source_joint_values(self.joint_descs, source_joint_items)
        except Exception:
            self._restore_saved_pose()
            _set_bone_connections(self.armature, self.saved_bone_connections)
            _update_view_layer()
            raise
        self.bone_offsets = {}
        self.bone_drivers = {}
        self.saved_basis = {}
        for index, rigid in enumerate(self.rigids):
            bone_name = rigid.mmd_rigid.bone
            pose_bone = self.armature.pose.bones.get(bone_name) if bone_name else None
            if pose_bone is None:
                continue
            # A body is bound to its bone in the rest pose.
            bone_world = self.saved_armature_matrix @ pose_bone.bone.matrix_local
            self.bone_offsets[index] = (
                bone_world.inverted_safe() @ self.rest_worlds[rigid.name][0]
            )
            if int(rigid.mmd_rigid.type) != 0:
                self.saved_basis[bone_name] = self.saved_pose_basis[bone_name].copy()
                self.bone_drivers[bone_name] = index
        self.presentation_proxy = None
        self.output_armature = self.armature
        self.pending_animation = None
        self._refresh_hotpath_bindings()
        self.last_output_basis = self._capture_driver_rows()
        self.last_frame = (self.scene.frame_current, self.scene.frame_subframe)
        self.start_frame = self.last_frame
        self.auto_reset_count = 0
        self.consecutive_tick_failures = 0
        self.snapshot_reset_pending = False
        self.mmd_step_count = 0
        self.offline_bake = False
        self.closed = False
        self.world = None
        self.solver = None
        self.body_offset = 0
        self.joint_offset = 0
        self.joint_pull = None
        self.pending_type_zero_displays = ()
        self.pose_input = PoseInputAdapter(self)
        self.input_pending = False
        # The physics bones were put back on the motion to read the pose, and the
        # solver's results have not been written onto them again yet.
        self.output_displaced = False
        # Frame the pose source evaluates at when the scene is not where the
        # motion is (baking from the action).
        self.pose_frame = None
        self.pose_source = None
        if getattr(settings, "preview_pose_source", "BLENDER") == "MMD":
            if self.solver_target != "MMD":
                self._abort_start()
                raise RuntimeError("MMD 姿态来源只能配合「MMD 本体」物理 DLL 使用")
            try:
                self.pose_source = mmd_pose_source.MmdPoseSource(self)
            except Exception:
                self._abort_start()
                raise

    def _moved_rest(self, obj):
        """The rest matrix of a rigid body or joint object that "update rigid
        body/Joint to current pose" left somewhere else; None for one at rest."""
        matrix, moved = self.rest_worlds[obj.name]
        return matrix if moved else None

    def _build_editor_descriptors(self):
        """Bodies and joints as the PMX exported now holds them, each body bound to
        its bone's rest pose, and the model PMX Editor's sequence acts on."""
        scale = 1.0 / self.import_scale
        body_indices = {obj: index for index, obj in enumerate(self.rigids)}
        body_values = [
            pmx_export.rigid_values(obj, scale, self._moved_rest(obj)) for obj in self.rigids
        ]
        joint_values = [
            pmx_export.joint_values(obj, scale, body_indices, self._moved_rest(obj))
            for obj in self.joints
        ]
        pose_bones = self.armature.pose.bones
        self.body_descs = []
        for obj, values in zip(self.rigids, body_values):
            bone_name = obj.mmd_rigid.bone
            pose_bone = pose_bones.get(bone_name) if bone_name else None
            rest = (
                None
                if pose_bone is None
                else _pmx_native_matrix_transform(
                    self.saved_armature_matrix @ pose_bone.bone.matrix_local,
                    self.import_scale,
                    library=self.library,
                )
            )
            self.body_descs.append(pmx_export.body_desc(values, rest, self.library))
        self.joint_descs = [
            pmx_export.joint_desc(values, len(body_values), self.library)
            for values in joint_values
        ]
        self.body_source_eulers = [
            _pmx_source_euler(obj, self._moved_rest(obj)) for obj in self.rigids
        ]
        self.joint_source_eulers = [
            _pmx_source_euler(obj, self._moved_rest(obj)) for obj in self.joints
        ]
        self.editor_model = pmx_editor_host.EditorModel(
            [values["mode"] for values in body_values],
            pmx_editor_host.locked_joints(
                [values["position"] for values in body_values],
                [
                    (
                        values["kind"], values["body_a"], values["body_b"],
                        values["position"], values["linear_lower"], values["linear_upper"],
                    )
                    for values in joint_values
                ],
            ),
        )

    def _refresh_rest_bindings(self, layout):
        """Per body that a bone places: its slot, that bone, and the bone's rest."""
        # PMX Editor moves a body without a bone with the bone the file lists first.
        fallback = (
            layout.index.get(pmx_export.first_bone_name(self.armature), 0)
            if self.editor_drive
            else None
        )
        slots = []
        indices = []
        for slot, pose_bone in enumerate(self.rigid_pose_bones):
            index = fallback if pose_bone is None else layout.index[pose_bone.name]
            if index is not None:
                slots.append(slot)
                indices.append(index)
        bones = self.armature.data.bones
        start = pose_math.from_blender_matrix(self.saved_armature_matrix)
        rest_world = np.array(
            [
                start @ pose_math.from_blender_matrix(bones[layout.names[index]].matrix_local)
                for index in indices
            ],
            dtype=np.float64,
        ).reshape(-1, 4, 4)
        self._rest_slots = np.asarray(slots, dtype=np.int64)
        self._rest_bone_indices = np.asarray(indices, dtype=np.int64)
        self._rest_world_inverse = np.linalg.inv(rest_world)
        self._to_solver, self._from_solver = pmx_editor_host.solver_basis(self.import_scale)

    def _pose_skins(self, pose_matrices=None):
        """Each bone-placed body's bone transform since the rest pose, solver space."""
        if pose_matrices is None:
            pose_matrices = pose_math.read_pose_matrices(self.armature.pose.bones)
        return pmx_editor_host.skins(
            pose_matrices,
            self._rest_bone_indices,
            pose_math.from_blender_matrix(self.armature.matrix_world),
            self._rest_world_inverse,
            self._to_solver,
            self._from_solver,
        )

    def _fill_editor_targets(self, pose_matrices=None):
        """Where PMX Editor puts each body for a pose: skin * initial."""
        model = self.editor_model
        pmx_editor_host.placed_rows(
            model.initial_rows,
            self._pose_skins(pose_matrices),
            model.target_rows,
        )

    def _place_bodies_on_pose(self):
        """MMD DLL, poses from Blender: the bodies were created where they stand in
        the rest pose. Put each where the current pose has its bone and stop it
        there, which is where MikuMikuDance's physics reset puts them, and take that
        as where the bone-following ones come from."""
        slots = self._rest_slots
        if not len(slots):
            return
        solver = self.solver
        offset = self.body_offset
        buffer = solver.basis_transforms()
        rows = np.frombuffer(buffer, dtype=np.float32).reshape(-1, pmx_editor_host.ROW)
        targets = (buffer._type_ * len(slots))()
        target_rows = np.frombuffer(targets, dtype=np.float32).reshape(-1, pmx_editor_host.ROW)
        pmx_editor_host.placed_rows(rows[offset + slots], self._pose_skins(), target_rows)
        quaternions = pose_math.matrices_to_quaternions(
            target_rows[:, 3:].reshape(-1, 3, 3).astype(np.float64)
        )
        for position, slot in enumerate(slots):
            index = offset + int(slot)
            if self.rigid_modes[slot] == 0:
                w, x, y, z = quaternions[position]
                # The target the next step starts interpolating from.
                solver.set_body_target_transform(index, target_rows[position, :3], (x, y, z, w))
            solver.reset_body_matrix(index, targets[position])

    def _abort_start(self):
        """Undo what __init__ changed in the scene before it gives up."""
        _set_bone_connections(self.armature, self.saved_bone_connections)
        _update_view_layer()

    @property
    def canonical_output(self):
        """Whether solver results are written into the model armature."""
        return not self.fast_display and self.output_armature is self.armature

    def enable_fast_presenter(self):
        from .fast_presenter import FastPresenter, invisible_dependents, presentable_meshes

        meshes = presentable_meshes(self.root, self.armature, bpy.context.view_layer)
        if not meshes:
            raise RuntimeError("极速模式需要至少一个由模型骨架变形的可见网格")
        if not bpy.app.background:
            # Without a GPU context the pipeline still runs, nothing is drawn.
            self.fast_presenter = FastPresenter(self, meshes)
        # The rigid bodies in the scene stay where they are: what shows their motion is
        # the display's own drawing.
        physics = [
            obj
            for obj in (*_rigid_objects(self.root), *_joint_objects(self.root))
            if obj.visible_get()
        ]
        self.fast_scene = fast_scene.FastScene(
            self.armature,
            (*meshes, *invisible_dependents(self.armature, meshes), *physics),
        )

    def enable_presentation_proxy(self):
        if (
            self.fast_display
            or self.preview_scope != "MODEL"
            or self.presentation_proxy is not None
        ):
            return False
        proxy = PhysicsPresentationProxy(
            self.scene,
            self.root,
            self.armature,
            tuple(_model_api().iterate_mesh_objects(self.root)),
            self.bone_drivers,
        )
        self.presentation_proxy = proxy
        self.output_armature = proxy.armature
        self._refresh_hotpath_bindings()
        self.last_output_basis = self._capture_driver_rows()
        self.pose_input.invalidate()
        return True

    def leave_scene(self):
        """Put the scene back as it is without the preview, for a file to be saved.
        Poses set by hand stay. Returns what enter_scene needs."""
        pose_bones = self.armature.pose.bones
        solved = {}
        if self.presentation_proxy is not None:
            self.presentation_proxy.close()
            self.presentation_proxy = None
            self.output_armature = self.armature
            self._refresh_hotpath_bindings()
        if self.canonical_output:
            for name in self.driver_names:
                solved[name] = pose_bones[name].matrix_basis.copy()
                pose_bones[name].matrix_basis = self.saved_basis[name]
            self._restore_start_snapshot(preserve_pose=True)
        _set_bone_connections(self.armature, self.saved_bone_connections)
        return solved

    def enter_scene(self, solved):
        _set_bone_connections(
            self.armature, {name: False for name in self.saved_bone_connections}
        )
        for name, matrix_basis in solved.items():
            self.armature.pose.bones[name].matrix_basis = matrix_basis
        if solved:
            self.show_result()
            self.last_output_basis = self._capture_driver_rows()
        self.pose_input.invalidate()

    def show_result(self):
        """Start the merged view of the default display, where the model allows it."""
        try:
            self.enable_presentation_proxy()
        except RuntimeError as error:
            self.presentation_proxy_error = str(error)

    def _refresh_hotpath_bindings(self):
        pose_bones = self.armature.pose.bones
        output_pose_bones = self.output_armature.pose.bones
        self.rigid_modes = tuple(int(rigid.mmd_rigid.type) for rigid in self.rigids)
        self.rigid_debug_scales = tuple(
            rigid.matrix_world.to_scale() for rigid in self.rigids
        )
        self.joint_debug_scales = tuple(
            joint.matrix_world.to_scale() for joint in self.joints
        )
        self.rigid_pose_bones = tuple(
            pose_bones.get(rigid.mmd_rigid.bone)
            if rigid.mmd_rigid.bone
            else None
            for rigid in self.rigids
        )
        self.driver_pose_bones = {
            name: pose_bones.get(name)
            for name in self.bone_drivers
        }
        self.output_driver_pose_bones = {
            name: output_pose_bones.get(name)
            for name in self.bone_drivers
        }
        self.driver_depths = {
            name: _bone_depth(pose_bone)
            for name, pose_bone in self.driver_pose_bones.items()
            if pose_bone is not None
        }
        required_pose_bones = {}
        for pose_bone in self.driver_pose_bones.values():
            while pose_bone is not None:
                required_pose_bones[pose_bone.name] = pose_bone
                pose_bone = pose_bone.parent
        self.ordered_pose_bones = tuple(
            sorted(required_pose_bones.values(), key=_bone_depth)
        )
        layout = pose_math.PoseLayout(self.armature)
        self.pose_layout = layout
        drivers = tuple(
            (name, index)
            for name, index in self.bone_drivers.items()
            if name in layout.index
        )
        self.driver_names = tuple(name for name, _index in drivers)
        self.driver_rigid_slots = np.array(
            [index for _name, index in drivers],
            dtype=np.int64,
        )
        self.driver_indices = layout.indices(self.driver_names)
        self._resolver = pose_math.PhysicsResolve(
            layout,
            self.driver_indices,
            [self.rigid_modes[index] for _name, index in drivers],
        )
        self._writer = pose_math.BulkPoseWriter(layout, self.driver_indices)
        self._fast_resolver = (
            pose_math.PhysicsResolve(
                layout,
                self.driver_indices,
                [self.rigid_modes[index] for _name, index in drivers],
                members=layout.descendants(self.driver_indices),
                followers=pose_math.AppendFollowers(
                    layout, self.armature.pose.bones, self.driver_indices
                ),
            )
            if self.fast_display
            else None
        )
        self.saved_driver_basis = np.array(
            [pose_math.from_blender_matrix(self.saved_basis[name]) for name in self.driver_names],
            dtype=np.float64,
        ).reshape(-1, 4, 4)
        self._target_slots = tuple(
            index
            for index, pose_bone in enumerate(self.rigid_pose_bones)
            if pose_bone is not None and index in self.bone_offsets
        )
        self._target_bone_indices = layout.indices(
            self.rigid_pose_bones[index].name for index in self._target_slots
        )
        self._target_keys = None
        self._target_world = None
        self._target_cache = [None] * len(self._target_slots)
        # Only bone-following bodies take their motion from the target; for
        # dynamic bodies it is bookkeeping the host never reads back.
        self._kinematic_target_slots = np.array(
            [
                slot
                for slot, index in enumerate(self._target_slots)
                if self.rigid_modes[index] == 0
            ],
            dtype=np.int64,
        )
        # Bone targets of the bone-following bodies as the solver takes them, one
        # array shared with numpy for blending between two poses.
        self._kinematic_blend_targets = (Transform * len(self._kinematic_target_slots))()
        self._kinematic_blend_rows = np.frombuffer(
            self._kinematic_blend_targets, dtype=np.float32
        ).reshape(-1, 7)
        self._kinematic_goal = None
        self._kinematic_applied = None
        self._refresh_rest_bindings(layout)
        if hasattr(self, "pose_input"):
            self.pose_input.refresh_bindings()

    @property
    def pending_animation_pose(self):
        if self.pending_animation is None:
            return None
        return PoseView(self.pose_layout, self.pending_animation, self._resolver.members)

    def _capture_driver_rows(self):
        """Exact basis rows of the driver bones, for change detection."""
        if not len(self.driver_indices):
            return None
        return pose_math.read_basis_raw(self.output_armature.pose.bones)[
            self.driver_indices
        ]

    def _capture_driver_basis(self):
        return {
            name: pose_bone.matrix_basis.copy()
            for name, pose_bone in self.output_driver_pose_bones.items()
            if pose_bone is not None
        }

    def _restore_driver_basis(self):
        channels = self._saved_channels
        if len(channels[0]) == self.pose_layout.count * 3:
            self._writer.restore_channels(
                self.armature,
                channels,
                lambda index: self.saved_basis[self.pose_layout.names[index]],
            )
            return
        for name, matrix_basis in self.saved_basis.items():
            pose_bone = self.driver_pose_bones.get(name)
            if pose_bone is not None:
                pose_bone.matrix_basis = matrix_basis

    def _optimized_input_enabled(self):
        return (
            (
                self.solver_target == "PMX"
                or self.solver_target == "MMD" and self.mmd_step_count >= 4
            )
            and not self.pose_input.native_input_active
            and len(_ACTIVE_SESSIONS) == 1
            and _ACTIVE_SESSIONS.get(self.root_name) is self
            and self.world is not None
            and len(self.world.sessions) == 1
        )

    def _submit_pose_targets(self, pose_matrices=None, kinematic_only=False):
        if self.editor_drive:
            # Once a frame, before its steps, as PMX Editor does.
            self._fill_editor_targets(pose_matrices)
            self.editor_model.place_static(self.solver)
            return ()
        if pose_matrices is None:
            pose_matrices = pose_math.read_pose_matrices(self.armature.pose.bones)
        rows = pose_matrices[self._target_bone_indices]
        keys = rows.astype(np.float32).reshape(len(rows), 16)
        armature_world = self.armature.matrix_world.copy()
        if self._target_keys is None or self._target_world != armature_world:
            # First submission for this solver or a moved model: everything.
            kinematic_only = False
            self._target_keys = np.full_like(keys, np.nan)
        wanted = (
            self._kinematic_target_slots
            if kinematic_only
            else np.arange(len(rows), dtype=np.int64)
        )
        stale = wanted[(keys[wanted] != self._target_keys[wanted]).any(axis=1)]
        # The conversion goes through the solver library, so only bones that
        # really moved are converted again.
        for slot in stale:
            self._target_cache[slot] = _pmx_native_matrix_transform(
                armature_world @ pose_math.to_blender_matrix(rows[slot]),
                self.import_scale,
                library=self.library,
            )
        self._target_keys[wanted] = keys[wanted]
        self._target_world = armature_world
        targets = tuple(
            (self._target_slots[slot], self._target_cache[slot]) for slot in wanted
        )
        for index, target in targets:
            self.solver.set_bone_target(self.body_offset + index, target)
        self._remember_kinematic_goal()
        return targets

    def _remember_kinematic_goal(self):
        """The bone targets the bone-following bodies now have, as rows of position
        and quaternion, next to the ones they had after the last step."""
        slots = self._kinematic_target_slots
        if not len(slots) or any(self._target_cache[slot] is None for slot in slots):
            self._kinematic_goal = None
            return
        goal = self._kinematic_blend_rows
        for position, slot in enumerate(slots):
            target = self._target_cache[slot]
            goal[position] = (
                target.position.x, target.position.y, target.position.z,
                target.rotation.x, target.rotation.y, target.rotation.z, target.rotation.w,
            )
        self._kinematic_goal = goal.copy()
        if self._kinematic_applied is None:
            self._kinematic_applied = self._kinematic_goal.copy()

    def _blend_kinematic_targets(self, factor):
        """Give the solver the bone targets ``factor`` of the way from the last step's
        to the current ones. Solver and prepared arrays only: may run on the worker."""
        goal = self._kinematic_goal
        applied = self._kinematic_applied
        if goal is None or applied is None:
            return
        rows = self._kinematic_blend_rows
        if factor >= 1.0:
            rows[:] = goal
        else:
            rows[:] = applied + (goal - applied) * factor
            first = applied[:, 3:7]
            second = goal[:, 3:7]
            second = np.where((first * second).sum(axis=1)[:, np.newaxis] < 0.0, -second, second)
            rotation = first + (second - first) * factor
            rows[:, 3:7] = rotation / np.linalg.norm(rotation, axis=1)[:, np.newaxis]
            # A bone that did not move keeps exactly the values it had.
            still = (applied == goal).all(axis=1)
            rows[still] = goal[still]
        offset = self.body_offset
        targets = self._kinematic_blend_targets
        solver = self.solver
        for position, slot in enumerate(self._kinematic_target_slots):
            solver.set_bone_target(offset + self._target_slots[slot], targets[position])

    def _commit_kinematic_goal(self):
        if self._kinematic_goal is not None:
            self._kinematic_applied = self._kinematic_goal

    def _rebind_blender_data(self, force=False):
        if not force:
            try:
                if (
                    self.root.name == self.root_name
                    and self.armature.name == self.armature_name
                    and len(self.armature.pose.bones) == self.pose_layout.count
                ):
                    return False
            except (AttributeError, ReferenceError):
                pass
        scene = bpy.context.scene
        root = bpy.data.objects.get(self.root_name)
        armature = bpy.data.objects.get(self.armature_name)
        rigids = [bpy.data.objects.get(name) for name in self.rigid_names]
        joints = [bpy.data.objects.get(name) for name in self.joint_names]
        if root is None or armature is None:
            raise RuntimeError("启动快照对应的 MMD 模型或 Armature 已不存在")
        if any(rigid is None for rigid in rigids):
            raise RuntimeError("启动快照中的刚体已不存在")
        if any(joint is None for joint in joints):
            raise RuntimeError("启动快照中的 Joint 已不存在")
        changed = (
            self.root is not root
            or self.armature is not armature
            or len(self.rigids) != len(rigids)
            or len(self.joints) != len(joints)
            or any(old is not current for old, current in zip(self.rigids, rigids))
            or any(old is not current for old, current in zip(self.joints, joints))
            or len(armature.pose.bones) != self.pose_layout.count
        )
        self.scene = scene
        self.settings = scene.surface_proxy_creator
        self.root = root
        self.armature = armature
        if self.presentation_proxy is None:
            self.output_armature = armature
        else:
            output_armature = self.presentation_proxy.armature
            if output_armature is None:
                self.presentation_proxy.close()
                self.presentation_proxy = None
                self.output_armature = armature
            else:
                self.output_armature = output_armature
        self.rigids = rigids
        self.joints = joints
        if changed:
            self._refresh_hotpath_bindings()
            self.pose_input.invalidate()
        if not self.closed:
            self.settings.preview_running = True
        return changed

    def rebuild_descriptors(self):
        if self.editor_drive:
            self._build_editor_descriptors()
            return
        body_indices = {obj: index for index, obj in enumerate(self.rigids)}
        self.body_descs = [
            _body_desc(
                obj,
                self.armature,
                self.import_scale,
                library=self.library,
                rest_world=self._moved_rest(obj),
                armature_world=self.saved_armature_matrix,
            )
            for obj in self.rigids
        ]
        self.body_source_eulers = [
            _pmx_source_euler(obj, self._moved_rest(obj)) for obj in self.rigids
        ]
        self.joint_descs = []
        self.joint_source_eulers = []
        for joint in self.joints:
            desc = _joint_desc(
                joint,
                body_indices,
                self.import_scale,
                library=self.library,
                rest_world=self._moved_rest(joint),
            )
            if desc is not None and desc.body_a != desc.body_b:
                self.joint_descs.append(desc)
                self.joint_source_eulers.append(
                    _pmx_source_euler(joint, self._moved_rest(joint))
                )
        source_physics = (
            _load_source_physics(self.root, self.rigids, self.joints, self._moved_rest)
            if self.solver_target == "MMD"
            else None
        )
        if source_physics is not None:
            (
                self.body_source_eulers,
                self.joint_source_eulers,
                source_body_items,
                source_joint_items,
                self.source_pmx_path,
            ) = source_physics
            self.source_rigid_indices = tuple(
                None if item is None else item[4] for item in source_body_items
            )
            _apply_source_body_values(
                self.body_descs,
                source_body_items,
                self.library,
            )
            _apply_source_joint_values(self.joint_descs, source_joint_items)

    def _broad_pose_reset_detected(self):
        if self.offline_bake or not self.canonical_output:
            return False
        driver_count = len(self.driver_indices)
        current_frame = (self.scene.frame_current, self.scene.frame_subframe)
        if (
            current_frame != self.last_frame
            or not driver_count
            or self.last_output_basis is None
        ):
            return False
        current = self._capture_driver_rows()
        changed = int(
            (np.abs(current - self.last_output_basis) > 1.0e-5).any(axis=1).sum()
        )
        required = max(2, math.ceil(driver_count * 0.2))
        if driver_count == 1:
            required = 1
        return changed >= required

    def _restore_saved_pose(self):
        solved = ik_evaluator.owned_bone_names(self.root)
        for name, matrix_basis in self.saved_pose_basis.items():
            pose_bone = self.armature.pose.bones.get(name)
            if pose_bone is not None and name not in solved:
                pose_bone.matrix_basis = matrix_basis

    def _restore_start_snapshot(self, preserve_pose=False):
        self._rebind_blender_data(force=True)
        self.pose_input.invalidate()
        root_delta = self.root.matrix_world @ self.saved_root_matrix.inverted_safe()
        if not preserve_pose:
            if (self.scene.frame_current, self.scene.frame_subframe) == self.start_frame:
                self._restore_saved_pose()
            elif self.canonical_output:
                # The saved pose is the one of another frame. Here only what the
                # preview wrote is taken off again.
                self._restore_driver_basis()
        # A world matrix written back comes out of Blender a rounding away from what
        # was written. While the model has not been moved, the objects get their own
        # values back instead, so that running a preview leaves them, and a PMX
        # exported from them, exactly as they were.
        root_unmoved = self.root.matrix_world == self.saved_root_matrix
        # Finding an object by name goes through all of them.
        found = {obj.name: obj for obj in (*self.rigids, *self.joints)}
        for saved_matrices in (self.saved_rigid_matrices, self.saved_joint_matrices):
            for name, matrix_world in saved_matrices.items():
                obj = found.get(name) or bpy.data.objects.get(name)
                if obj is None:
                    continue
                if root_unmoved:
                    _restore_object_channels(obj, self.saved_object_channels[name])
                else:
                    obj.matrix_world = root_delta @ matrix_world
        _update_view_layer()

    def reset_solver(self, preserve_pose=False):
        if self.closed:
            return
        if preserve_pose:
            self.world.reset(preserve_pose_session=self)
        else:
            self.world.reset()

    def _prepare_mmd_tools_step(self):
        self.input_pending = False
        if self._rebind_blender_data():
            self.reset_solver()
            self.auto_reset_count += 1
            self.settings.preview_status = (
                f"运行中：Blender 数据重建后已恢复启动快照 {self.auto_reset_count} 次"
            )
        broad_pose_reset = self._broad_pose_reset_detected()
        if broad_pose_reset:
            from ..mmd_ik_runtime.evaluator import is_live

            # A full user-transforms clear is an authored input, not a request
            # to restore the old pose. Reset physics without replaying solved
            # IK output into the independent native evaluator's input cache.
            identity = Matrix.Identity(4)
            cleared_pose = is_live(self.root) and all(
                not _matrix_changed(pose_bone.matrix_basis, identity, epsilon=1.0e-6)
                for pose_bone in self.armature.pose.bones
            )
            self.reset_solver(preserve_pose=cleared_pose)
            self.auto_reset_count += 1
            self.settings.preview_status = (
                f"运行中：已自动重置物理 {self.auto_reset_count} 次"
            )
        if self.fast_display and self.world.playback.active:
            if self.playback_poses is None:
                self.playback_poses = PlaybackPoses()
            behind = self.world.playback.behind
            seconds = _scene_time_seconds(self.scene)
            pose = self.playback_poses.pose(
                seconds,
                behind,
                lambda: pose_math.read_pose_matrices(self.armature.pose.bones),
            )
            if self.pose_source is not None:
                self.pose_source.aim(
                    self.scene.frame_current_final - behind * _scene_frame_rate(self.scene)
                )
            self._submit_pose_targets(pose, kinematic_only=True)
            self.pose_input.invalidate()
            self.pending_animation = pose
            return
        self.playback_poses = None
        if self.pose_source is not None:
            self.pose_source.aim(self.pose_frame)
        optimized_input = self._optimized_input_enabled()
        interactive = bool(getattr(self, "_interactive_timer_tick", False))
        if self.presentation_proxy is not None:
            self.presentation_proxy.sync_from_canonical(self.armature)
        if not optimized_input:
            self.pose_input.invalidate()
        else:
            raw_changed, _driver_changed = self.pose_input.raw_input_changes()
            cached = self.pose_input.cached_animation_pose is not None
            evaluated = self.pose_input.external_input_evaluated
            if cached and not raw_changed and not evaluated:
                self.pose_input.reuse_prepared_input()
                return
            if cached and self.pose_input.fast_external_input_safe:
                if evaluated or not raw_changed:
                    self.pose_input.capture_evaluated_input()
                    if self.presentation_proxy is not None:
                        self.presentation_proxy.sync_from_canonical(self.armature)
                    return
                if interactive:
                    # Blender has not evaluated the edit yet. Its own redraw will;
                    # the next tick picks the pose up without forcing an evaluation.
                    # No step until then: with the old pose the bone-following
                    # bodies would stand still for this stretch of time and jump on
                    # the next, and what hangs from them would be jerked.
                    self.pose_input.reuse_prepared_input()
                    self.input_pending = True
                    _tag_view3d_redraw()
                    return
        if self.canonical_output:
            self._restore_driver_basis()
            self.output_displaced = True
        _update_view_layer()
        if self.presentation_proxy is not None:
            self.presentation_proxy.sync_from_canonical(self.armature)
        self.pose_input.input_evaluation_count += 1
        animation_pose = pose_math.read_pose_matrices(self.armature.pose.bones)
        targets = self._submit_pose_targets(animation_pose)
        if optimized_input:
            self.pose_input.cache_prepared_input(animation_pose, targets)
            self.pending_animation = self.pose_input.cached_animation_pose
        else:
            self.pending_animation = animation_pose
            self.pose_input.external_input_evaluated = False

    def prepare_step(self):
        return self._prepare_mmd_tools_step()

    def step_solver(self):
        return self.world.step()

    def _apply_mmd_tools_step(
        self,
        transforms=None,
        bone_transforms=None,
        joint_states=None,
        present_output=True,
        update_debug=None,
        evaluate_output=True,
    ):
        animation = self.pending_animation
        self.output_displaced = False
        if transforms is None:
            transforms = self.solver.transforms()
            bone_transforms = self.solver.bone_transforms()
            joint_states = self.solver.joint_states()
        body_slice = slice(self.body_offset, self.body_offset + len(self.rigids))
        joint_states = joint_states[
            self.joint_offset:self.joint_offset + len(self.joints)
        ]
        output_armature = self.output_armature
        type_zero_displays = []
        self.pending_type_zero_displays = ()
        if update_debug is None:
            update_debug = present_output
        update_debug = bool(
            update_debug
            and self.settings.preview_update_rigids
            and not self.fast_display
        )
        if update_debug:
            body_rows = _transform_rows(transforms)[body_slice]
            for index, rigid in enumerate(self.rigids):
                if self.rigid_modes[index] == 0 and index in self.bone_offsets:
                    pose_bone = self.rigid_pose_bones[index]
                    if present_output and pose_bone is not None:
                        type_zero_displays.append((index, rigid, pose_bone))
                        continue
                elif index in self.bone_offsets and self.rigid_pose_bones[index] is None:
                    continue
                row = body_rows[index]
                rigid.matrix_world = Matrix.LocRotScale(
                    Vector(row[:3].tolist()) * self.import_scale,
                    Quaternion(
                        (float(row[6]), float(row[3]), float(row[4]), float(row[5]))
                    ).normalized(),
                    self.rigid_debug_scales[index],
                )
            for joint, state, scale in zip(
                self.joints,
                joint_states,
                self.joint_debug_scales,
            ):
                position_a, rotation_a = transform_to_components(state.frame_a)
                position_b, _rotation_b = transform_to_components(state.frame_b)
                position = (
                    (Vector(position_a) + Vector(position_b))
                    * (0.5 * self.import_scale)
                )
                joint.matrix_world = Matrix.LocRotScale(
                    position,
                    Quaternion(rotation_a),
                    scale,
                )
        if len(self.driver_indices):
            rows = _transform_rows(bone_transforms)[body_slice][
                self.driver_rigid_slots
            ].astype(np.float64)
            physics = np.zeros((len(rows), 4, 4), dtype=np.float64)
            physics[:, :3, :3] = pose_math.quaternions_to_matrices(rows[:, 3:7])
            physics[:, :3, 3] = rows[:, :3] * self.import_scale
            physics[:, 3, 3] = 1.0
            physics = (
                pose_math.from_blender_matrix(
                    output_armature.matrix_world.inverted_safe()
                )
                @ physics
            )
            if self.fast_display:
                resolved = self._fast_resolver.resolve(animation, physics)
                self._present_fast(
                    resolved, transforms, self._fast_resolver.driver_locals(resolved)
                )
            else:
                resolved = self._resolver.resolve(animation, physics)
                self._writer.write_basis(
                    output_armature,
                    self._resolver.driver_basis(resolved, output_armature.pose.bones),
                )
        elif self.fast_display:
            self._present_fast(animation, transforms)
        if present_output and evaluate_output:
            _update_view_layer()
            self._apply_type_zero_displays(type_zero_displays)
        elif present_output:
            self.pending_type_zero_displays = tuple(type_zero_displays)
        self.pose_input.mark_output(present_output, debugged=update_debug)
        if not present_output and not getattr(self, "suppress_redraw", False):
            _tag_view3d_redraw()
        self.last_output_basis = self._capture_driver_rows()
        self.last_frame = (self.scene.frame_current, self.scene.frame_subframe)
        if self.solver_target == "MMD":
            self.mmd_step_count += 1
        self.pending_animation = None

    def _present_fast(self, pose, transforms, driver_locals=None):
        presenter = self.fast_presenter
        if presenter is None:
            return
        presenter.follow_scene(self.scene)
        presenter.submit(pose)
        if self.settings.preview_fast_content != "MESH":
            rows = _transform_rows(transforms)[
                self.body_offset:self.body_offset + len(self.rigids)
            ].astype(np.float64)
            matrices = np.zeros((len(rows), 4, 4), dtype=np.float64)
            matrices[:, :3, :3] = pose_math.quaternions_to_matrices(rows[:, 3:7])
            matrices[:, :3, 3] = rows[:, :3] * self.import_scale
            matrices[:, 3, 3] = 1.0
            presenter.submit_rigids(matrices)
        if driver_locals is None or self.world.playback.active:
            # Between two frames of the playback, where Blender never is.
            presenter.follow(None, None)
        else:
            # Otherwise the pose shown is the one Blender has evaluated when it
            # draws, with these physics results carried onto it: the mesh stays
            # where the bones are drawn while a bone is dragged.
            presenter.follow(self._fast_resolver, driver_locals)
        if not getattr(self, "suppress_redraw", False):
            _tag_view3d_redraw()

    def _apply_type_zero_displays(self, displays=None):
        if displays is None:
            displays = self.pending_type_zero_displays
        for index, rigid, pose_bone in displays:
            rigid_world = (
                self.armature.matrix_world
                @ pose_bone.matrix
                @ self.bone_offsets[index]
            )
            rigid.matrix_world = Matrix.LocRotScale(
                rigid_world.translation,
                rigid_world.to_quaternion(),
                self.rigid_debug_scales[index],
            )
        self.pending_type_zero_displays = ()

    def apply_step(
        self,
        transforms=None,
        bone_transforms=None,
        joint_states=None,
        present_output=True,
        update_debug=None,
    ):
        return self._apply_mmd_tools_step(
            transforms,
            bone_transforms,
            joint_states,
            present_output=present_output,
            update_debug=update_debug,
        )

    def tick(self, interactive=False):
        interactive = bool(
            interactive or getattr(self, "_interactive_timer_tick", False)
        )
        if (
            self.fast_display
            and interactive
            and len(self.world.sessions) == 1
        ):
            self._tick_fast_async()
            return
        self.world.drain()
        self.prepare_step()
        if self.input_pending:
            self.world.hold_pending_step()
            return
        # A tick may hold no whole step. The results of the last one still have to
        # go back onto the physics bones if reading the pose took them off.
        if self.step_solver() or self.output_displaced:
            optimized = self._optimized_input_enabled()
            self.apply_step(
                *self.world.outputs(),
                present_output=self.pose_input.synchronous_output_due(
                    interactive,
                    optimized,
                ),
                update_debug=self.pose_input.debug_output_due(
                    interactive,
                    optimized,
                ),
            )

    def _tick_fast_async(self):
        """Show the step that ran during the last redraw, then start the next one.

        The solver steps on a worker thread while Blender draws; pose and physics
        shown together always belong to the same step.
        """
        world = self.world
        if world.drain():
            self.apply_step(*world.outputs(), present_output=False, update_debug=False)
        self.prepare_step()
        if self.input_pending:
            world.hold_pending_step()
            return
        world.pending_future = _step_executor().submit(
            world.step_explicit,
            world.take_step_seconds(),
            int(self.settings.preview_substeps),
        )

    def close(self, restore=True):
        if self.closed:
            return
        self.closed = True
        if self.pose_source is not None:
            self.pose_source.close()
            self.pose_source = None
        if self.fast_presenter is not None:
            self.fast_presenter.close()
            self.fast_presenter = None
        if self.fast_scene is not None:
            self.fast_scene.close()
            self.fast_scene = None
        if self.presentation_proxy is not None:
            self.presentation_proxy.close()
            self.presentation_proxy = None
            self.output_armature = self.armature
            self._refresh_hotpath_bindings()
        if restore and self.armature is not None:
            self._restore_start_snapshot()
            _set_bone_connections(self.armature, self.saved_bone_connections)
            _update_view_layer()


class PreviewWorld:
    def __init__(self, key, import_scale, solver_target, library):
        self.key = key
        self.import_scale = import_scale
        self.solver_target = solver_target
        self.library = library
        self.world_scale = 1.0
        self.sessions = []
        self.solver = None
        self.generation = 0
        self.time_driver = PreviewTimeDriver(fixed_hz=60, max_substeps=10)
        self.pending_step_seconds = None
        self.pending_future = None
        # The models' MMD pose sources, collected on the main thread whenever the
        # solver is rebuilt; the step worker reads this and never the sessions. The
        # setting cannot change while a preview runs, so the models all agree.
        self.mmd_sources = ()
        # Simulated time not yet spent on whole 1/60 s steps (MMD pose source).
        self.mmd_time_bank = 0.0
        # The models PMX Editor's sequence acts on, when the world is driven its way;
        # like mmd_sources, collected on the main thread and read by the step worker.
        self.editor_models = ()
        self.editor_time_bank = 0.0
        self.editor_max_steps = pmx_editor_host.MAX_SUBSTEPS
        # Time of ticks that waited for Blender to evaluate an edited pose.
        self.held_seconds = 0.0
        # Where the fast display is while Blender plays.
        self.playback = PlaybackClock()
        # The time of a step comes from the wall clock: a pose is being edited by hand,
        # or the fast display walks from one frame of the playback to the next.
        self.wall_clock = False
        self.wall_time_bank = 0.0
        # The models whose bone-following bodies the MMD DLL walks between two poses;
        # like mmd_sources, collected on the main thread and read by the step worker.
        self.kinematic_walkers = ()
        # MikuMikuDance's rule for bodies a joint has lost, one per model, when the
        # world runs its DLL; like mmd_sources, read by the step worker.
        self.joint_pulls = ()

    def add(self, session):
        self.sessions.append(session)
        session.world = self

    def remove(self, session):
        if session.pose_source is not None:
            # A step on the worker may still be using this model's evaluator.
            self._discard_pending_step()
            self.mmd_sources = tuple(
                source for source in self.mmd_sources if source is not session.pose_source
            )
        if session.editor_model is not None:
            self._discard_pending_step()
            self.editor_models = tuple(
                model for model in self.editor_models if model is not session.editor_model
            )
        if session in self.kinematic_walkers:
            self._discard_pending_step()
            self.kinematic_walkers = tuple(
                walker for walker in self.kinematic_walkers if walker is not session
            )
        self.joint_pulls = tuple(
            pull for pull in self.joint_pulls if pull is not session.joint_pull
        )
        self.sessions.remove(session)
        session.world = None
        session.solver = None

    def drain(self):
        """Wait for a step running on the worker thread; True if it advanced."""
        future = self.pending_future
        if future is None:
            return False
        self.pending_future = None
        return bool(future.result())

    def hold_pending_step(self):
        """Keep the sampled time for a later step instead of spending it now."""
        if self.pending_step_seconds:
            self.held_seconds += self.pending_step_seconds
        self.pending_step_seconds = None

    def take_step_seconds(self):
        """The time the next step covers: the sampled time and what was held."""
        step_seconds = self.pending_step_seconds
        self.pending_step_seconds = None
        if step_seconds is None:
            step_seconds = 1.0 / 60.0
        step_seconds += self.held_seconds
        self.held_seconds = 0.0
        return min(
            step_seconds,
            self.time_driver.fixed_step_seconds * self.time_driver.max_substeps,
        )

    def _advance(self, step_seconds, substeps):
        # May run on a worker thread: touches the solver and arrays the sessions
        # prepared on the main thread, nothing of Blender.
        if self.mmd_sources:
            return mmd_pose_source.advance(self, step_seconds)
        if self.editor_models:
            self.editor_max_steps = max(int(substeps), 1)
            return pmx_editor_host.advance(self, step_seconds, spread=self.wall_clock)
        if self.wall_clock:
            return self._advance_wall_clock(step_seconds, substeps)
        self.solver.step(step_seconds, substeps)
        if self.joint_pulls:
            mmd_host.pull_far_bodies(self.solver, self.joint_pulls)
        for walker in self.kinematic_walkers:
            walker._commit_kinematic_goal()
        return True

    def _advance_wall_clock(self, step_seconds, substeps):
        """MMD DLL while a pose is edited by hand and in the fast display: whole
        1/60 s steps, the bone-following bodies walking evenly from where they were to
        where the pose has them now, so that the velocity the solver derives for them
        is the velocity of the edit or the motion."""
        self.wall_time_bank += step_seconds
        steps = int(self.wall_time_bank / _FIXED_STEP_SECONDS + 1.0e-4)
        if steps <= 0:
            return False
        self.wall_time_bank = max(self.wall_time_bank - steps * _FIXED_STEP_SECONDS, 0.0)
        limit = max(int(substeps), 1)
        if steps > limit:
            steps = limit
            self.wall_time_bank = 0.0
        solver = self.solver
        for step in range(1, steps + 1):
            for walker in self.kinematic_walkers:
                walker._blend_kinematic_targets(step / steps)
            solver.step(_FIXED_STEP_SECONDS, 1)
        if self.joint_pulls:
            mmd_host.pull_far_bodies(solver, self.joint_pulls)
        for walker in self.kinematic_walkers:
            walker._commit_kinematic_goal()
        return True

    def step_explicit(self, step_seconds, substeps):
        if step_seconds <= 0.0:
            return False
        return self._advance(step_seconds, substeps)

    def reset(self, prepared_session=None, preserve_pose_session=None, preserve_pose=False):
        self._discard_pending_step()
        bodies = []
        joints = []
        body_source_eulers = []
        joint_source_eulers = []
        for session in self.sessions:
            if session is not prepared_session:
                if preserve_pose or session is preserve_pose_session:
                    if preserve_pose and session.canonical_output:
                        session._restore_driver_basis()
                    session._restore_start_snapshot(preserve_pose=True)
                else:
                    session._restore_start_snapshot()
                session.rebuild_descriptors()
            session.body_offset = len(bodies)
            session.joint_offset = len(joints)
            bodies.extend(session.body_descs)
            body_source_eulers.extend(session.body_source_eulers)
            for desc in session.joint_descs:
                adjusted = JointDesc.from_buffer_copy(desc)
                adjusted.body_a += session.body_offset
                adjusted.body_b += session.body_offset
                joints.append(adjusted)
            joint_source_eulers.extend(session.joint_source_eulers)
        solver = Solver(
            bodies,
            joints,
            self.world_scale,
            library=self.library,
            body_source_eulers=body_source_eulers,
            joint_source_eulers=joint_source_eulers,
        )
        solver.set_gravity(self.sessions[0].settings.preview_gravity)
        old_solver = self.solver
        self.solver = solver
        for session in self.sessions:
            session.solver = solver
            session.last_output_basis = session._capture_driver_rows()
            session.last_frame = (
                session.scene.frame_current,
                session.scene.frame_subframe,
            )
            session.mmd_step_count = 0
            session.playback_poses = None
            session.pose_input.invalidate()
            # A new solver has seen no bone target yet.
            session._target_keys = None
            session._kinematic_goal = None
            session._kinematic_applied = None
            session.joint_pull = (
                mmd_host.JointPull(
                    session.body_descs, session.joint_descs, session.body_offset
                )
                if self.solver_target == "MMD" and session.joint_descs
                else None
            )
        if old_solver is not None:
            old_solver.close()
        self.joint_pulls = tuple(
            session.joint_pull
            for session in self.sessions
            if session.joint_pull is not None
        )
        self.mmd_sources = tuple(
            session.pose_source
            for session in self.sessions
            if session.pose_source is not None
        )
        if self.mmd_sources:
            mmd_pose_source.restart(self)
        self.editor_models = tuple(
            session.editor_model
            for session in self.sessions
            if session.editor_model is not None
        )
        if self.editor_models:
            # PMX Editor: the model is set up, then the playback starts with a reset
            # on the pose it starts from.
            for session in self.sessions:
                session.editor_model.bind(solver, session.body_offset)
            pmx_editor_host.set_up(solver)
            for session in self.sessions:
                session._fill_editor_targets()
            pmx_editor_host.reset(solver, self.editor_models)
            self.editor_time_bank = 0.0
        elif not self.mmd_sources:
            for session in self.sessions:
                session._place_bodies_on_pose()
        self.kinematic_walkers = (
            () if self.editor_models or self.mmd_sources else tuple(self.sessions)
        )
        self.time_driver.reset()
        self.pending_step_seconds = None
        self.held_seconds = 0.0
        self.wall_time_bank = 0.0
        self.generation += 1

    def step(self, substeps=None):
        # Parallel workers receive only the already-sampled primitive value.
        if substeps is None:
            substeps = self.sessions[0].settings.preview_substeps
        step_seconds = self.take_step_seconds()
        if step_seconds <= 0.0:
            return False
        return self._advance(step_seconds, substeps)

    def sample_time(self, wall_seconds):
        scene = self.sessions[0].scene
        self.time_driver.max_substeps = max(
            int(self.sessions[0].settings.preview_substeps),
            1,
        )
        playing = _scene_is_playing(scene)
        fast = self.sessions[0].fast_display
        self.wall_clock = fast or not playing
        if playing:
            # Time held while a pose was edited does not belong to a playback.
            self.held_seconds = 0.0
            self.wall_time_bank = 0.0
        last_wall_seconds = self.time_driver.last_wall_seconds
        decision = self.time_driver.sample(
            scene_seconds=_scene_time_seconds(scene),
            wall_seconds=wall_seconds,
            playing=playing,
        )
        if decision.reset_required:
            self.playback.stop()
            # Physics starts again from the frame the timeline went to; the start
            # snapshot would put another pose there.
            self.reset(preserve_pose=True)
            decision = self.time_driver.sample(
                scene_seconds=_scene_time_seconds(scene),
                wall_seconds=wall_seconds,
                playing=_scene_is_playing(scene),
            )
        step_seconds = decision.step_seconds
        if fast and playing and last_wall_seconds is not None:
            step_seconds = self.playback.advance(
                step_seconds, wall_seconds - last_wall_seconds, 1.0 / _scene_frame_rate(scene)
            )
        elif self.playback.active:
            step_seconds += self.playback.stop()
        self.pending_step_seconds = step_seconds
        return decision

    def outputs(self):
        return (
            self.solver.transforms(),
            self.solver.bone_transforms(),
            self.solver.joint_states(),
        )

    def _discard_pending_step(self):
        try:
            self.drain()
        except Exception:
            # The solver is about to be replaced; its last step no longer matters.
            traceback.print_exc()

    def close(self):
        self._discard_pending_step()
        if self.solver is not None:
            self.solver.close()
            self.solver = None


def is_running(root=None):
    if root is None:
        return bool(_ACTIVE_SESSIONS)
    return root.name in _ACTIVE_SESSIONS


def suspend_for_undo_redo():
    global _RUNTIME_SUSPENDED
    _RUNTIME_SUSPENDED = bool(_ACTIVE_SESSIONS)
    return _RUNTIME_SUSPENDED


def resume_after_undo_redo():
    global _RUNTIME_SUSPENDED
    rebound = 0
    try:
        for session in tuple(_ACTIVE_SESSIONS.values()):
            if session._rebind_blender_data(force=True):
                rebound += 1
            session.pose_input.invalidate()
    finally:
        _RUNTIME_SUSPENDED = False
    return rebound


def active_session_info():
    return tuple(
        (
            session.root_name,
            session.import_scale,
            session.world_scale,
            session.root.spx_mmd_interaction_group_id,
            session.solver_target,
        )
        for session in _ACTIVE_SESSIONS.values()
    )


def preview_roots(scene):
    def sort_key(obj):
        try:
            model_id = int(obj.get("spx_mmd_preview_id", 0))
        except (TypeError, ValueError):
            model_id = 0
        return (model_id <= 0, model_id if model_id > 0 else 0, obj.name.casefold())

    return tuple(
        sorted(
            (
                obj
                for obj in scene.objects
                if getattr(obj, "mmd_type", "") == "ROOT"
            ),
            key=sort_key,
        )
    )


def ensure_preview_model_ids(scene):
    roots = preview_roots(scene)
    used = set()
    missing = []
    newly_assigned = set()
    for root in roots:
        try:
            model_id = int(root.get("spx_mmd_preview_id", 0))
        except (TypeError, ValueError):
            model_id = 0
        if model_id > 0 and model_id not in used:
            used.add(model_id)
        else:
            missing.append(root)

    next_id = max(int(scene.get("spx_mmd_next_preview_id", 1)), max(used, default=0) + 1)
    for root in missing:
        while next_id in used:
            next_id += 1
        root["spx_mmd_preview_id"] = next_id
        newly_assigned.add(root.name)
        used.add(next_id)
        next_id += 1
    if int(scene.get("spx_mmd_next_preview_id", 0)) != next_id:
        scene["spx_mmd_next_preview_id"] = next_id

    valid_groups = {str(model_id) for model_id in used}
    for root in roots:
        native_scale = _native_model_import_scale(root)
        if _supported_import_scale(root.get("spx_mmd_import_scale")) != native_scale:
            root["spx_mmd_import_scale"] = native_scale
        selected_scale = _supported_import_scale(getattr(root, "spx_mmd_import_scale_override", None))
        if not root.get("spx_mmd_scale_user_selected") or selected_scale is None:
            if selected_scale != native_scale:
                root["spx_mmd_scale_assignment"] = True
                try:
                    root.spx_mmd_import_scale_override = f"{native_scale:g}"
                finally:
                    del root["spx_mmd_scale_assignment"]
        own_id = str(int(root["spx_mmd_preview_id"]))
        if (
            root.name in newly_assigned
            or getattr(root, "spx_mmd_interaction_group_id", "") not in valid_groups
        ):
            root.spx_mmd_interaction_group_id = own_id
    return roots


def preview_model_id(root):
    try:
        model_id = int(root.get("spx_mmd_preview_id", 0))
    except (TypeError, ValueError):
        return None
    return model_id if model_id > 0 else None


def renumber_preview_models(scene):
    if is_running():
        raise RuntimeError("请先停止全部物理预览，再重新排序模型编号")
    roots = ensure_preview_model_ids(scene)
    previous = tuple(
        (
            root,
            int(root["spx_mmd_preview_id"]),
            root.spx_mmd_interaction_group_id,
        )
        for root in roots
    )
    id_map = {
        old_id: new_id
        for new_id, (_root, old_id, _group_id) in enumerate(previous, 1)
    }
    for new_id, (root, _old_id, _group_id) in enumerate(previous, 1):
        root["spx_mmd_preview_id"] = new_id
    scene["spx_mmd_next_preview_id"] = len(previous) + 1
    for new_id, (root, _old_id, old_group_id) in enumerate(previous, 1):
        try:
            mapped_group_id = id_map.get(int(old_group_id), new_id)
        except (TypeError, ValueError):
            mapped_group_id = new_id
        root.spx_mmd_interaction_group_id = str(mapped_group_id)
    return roots


@persistent
def _ensure_preview_model_ids_after_load(_dummy):
    for scene in bpy.data.scenes:
        # A file saved while a preview ran says that one is running.
        scene.surface_proxy_creator.preview_running = False
        scene.surface_proxy_creator.property_unset("preview_status")
        try:
            ensure_preview_model_ids(scene)
        except (AttributeError, RuntimeError):
            pass


_LEFT_FOR_SAVING = []


@persistent
def _leave_before_save(_filepath):
    for session in _ACTIVE_SESSIONS.values():
        _LEFT_FOR_SAVING.append((session, session.leave_scene()))
    _update_view_layer()


@persistent
def _enter_after_save(_filepath):
    while _LEFT_FOR_SAVING:
        session, solved = _LEFT_FOR_SAVING.pop()
        session.enter_scene(solved)
    _update_view_layer()


@persistent
def _put_back_views(_scene):
    put_back_sources({
        session.presentation_proxy.collection_name
        for session in _ACTIVE_SESSIONS.values()
        if session.presentation_proxy is not None
    })


@persistent
def _stop_before_load(_filepath):
    # The timer ends with the file, and the sessions hold its objects.
    stop_preview()


@persistent
def _ensure_preview_model_ids_after_update(scene, _depsgraph):
    if not scene_access_allowed():
        return
    if is_running():
        if _VIEW_LAYER_UPDATE_DEPTH:
            return
        updated_ids = {
            getattr(update.id, "original", update.id)
            for update in _depsgraph.updates
        }
        for session in tuple(_ACTIVE_SESSIONS.values()):
            if session.scene is not scene:
                continue
            if not any(
                item in updated_ids
                for item in (session.root, session.armature, session.armature.data)
            ):
                continue
            session.pose_input.evaluated_basis = pose_math.read_basis_raw(
                session.armature.pose.bones
            )
            if session.pose_input.deferred_output_pending:
                session.pose_input.deferred_output_pending = False
                raw_changed, _driver_changed = session.pose_input.raw_input_changes()
                if not raw_changed:
                    continue
            session.pose_input.external_input_evaluated = True
        return
    try:
        ensure_preview_model_ids(scene)
    except (AttributeError, RuntimeError):
        pass


def _ensure_preview_model_ids_deferred():
    if not scene_access_allowed():
        return 0.1
    try:
        scenes = tuple(bpy.data.scenes)
    except AttributeError:
        return 0.1
    for scene in scenes:
        try:
            ensure_preview_model_ids(scene)
        except (AttributeError, RuntimeError):
            pass
    return None


@persistent
def _follow_frame_change(scene, _depsgraph=None):
    """Blender does not report going to another frame as an update. The pose of the
    frame is evaluated now. The default display draws it as soon as this round of the
    main loop ends, so the physics is put on it before, also over the keys a motion may
    have on physics bones."""
    if not _ACTIVE_SESSIONS or not scene_access_allowed():
        return
    sessions = [session for session in _ACTIVE_SESSIONS.values() if session.scene is scene]
    for session in sessions:
        session.pose_input.frame_evaluated()
        # Keys on physics bones took the results off them; nobody cleared the pose.
        session.last_frame = None
    if any(not session.fast_display for session in sessions) and bpy.app.timers.is_registered(
        _timer_tick
    ):
        bpy.app.timers.unregister(_timer_tick)
        bpy.app.timers.register(_timer_tick, first_interval=0.0)


_SCENE_HANDLERS = (
    (bpy.app.handlers.frame_change_post, _follow_frame_change),
    (bpy.app.handlers.save_pre, _leave_before_save),
    (bpy.app.handlers.save_post, _enter_after_save),
    (bpy.app.handlers.save_post_fail, _enter_after_save),
    (bpy.app.handlers.undo_post, _put_back_views),
    (bpy.app.handlers.redo_post, _put_back_views),
    (bpy.app.handlers.load_post, _put_back_views),
    (bpy.app.handlers.load_pre, _stop_before_load),
)


def register_model_id_service():
    fast_scene.register_service()
    for handlers, handler in _SCENE_HANDLERS:
        if handler not in handlers:
            handlers.append(handler)
    if _ensure_preview_model_ids_after_load not in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.append(_ensure_preview_model_ids_after_load)
    if _ensure_preview_model_ids_after_update not in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.append(_ensure_preview_model_ids_after_update)
    if not bpy.app.timers.is_registered(_ensure_preview_model_ids_deferred):
        bpy.app.timers.register(_ensure_preview_model_ids_deferred, first_interval=0.0)


def unregister_model_id_service():
    fast_scene.unregister_service()
    for handlers, handler in _SCENE_HANDLERS:
        if handler in handlers:
            handlers.remove(handler)
    if bpy.app.timers.is_registered(_ensure_preview_model_ids_deferred):
        bpy.app.timers.unregister(_ensure_preview_model_ids_deferred)
    if _ensure_preview_model_ids_after_load in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(_ensure_preview_model_ids_after_load)
    if _ensure_preview_model_ids_after_update in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.remove(_ensure_preview_model_ids_after_update)


def model_scale_info(root):
    import_scale, overridden = _inspect_model_import_scale(root)
    return import_scale, 1.0 / import_scale, overridden


def _start_preview(context, root):
    settings = context.scene.surface_proxy_creator
    stop_preview(root=root, restore=True)
    session = PreviewSession(context.scene, settings, root)
    if session.fast_display:
        try:
            session.enable_fast_presenter()
        except Exception:
            session.close(restore=True)
            raise
    session.show_result()
    interaction_group = root.spx_mmd_interaction_group_id
    world_key = (
        "group",
        session.solver_target,
        session.import_scale,
        interaction_group,
    )
    world = _ACTIVE_WORLDS.get(world_key)
    if world is None:
        world = PreviewWorld(
            world_key,
            session.import_scale,
            session.solver_target,
            session.library,
        )
        _ACTIVE_WORLDS[world_key] = world
    world.add(session)
    try:
        world.reset(prepared_session=session)
    except Exception:
        world.remove(session)
        session.close(restore=True)
        if not world.sessions:
            world.close()
            _ACTIVE_WORLDS.pop(world_key, None)
        raise
    _ACTIVE_SESSIONS[root.name] = session
    settings.preview_running = True
    settings.preview_status = f"运行中：{len(_ACTIVE_SESSIONS)} 个模型"
    if not bpy.app.timers.is_registered(_timer_tick):
        _TIMER_DEADLINE.reset()
        bpy.app.timers.register(_timer_tick, first_interval=0.0)
    return session


def start_preview(context):
    settings = context.scene.surface_proxy_creator
    ensure_preview_model_ids(context.scene)
    if settings.preview_scope == "CURRENT_PROXY":
        roots = (settings.mmd_root,) if settings.mmd_root is not None else ()
    else:
        roots = tuple(
            root
            for root in preview_roots(context.scene)
            if root.spx_physics_preview_selected
        )
    if not roots:
        raise RuntimeError("请至少勾选一个 MMD 模型")
    for root in roots:
        if getattr(root, "mmd_type", "") != "ROOT":
            raise RuntimeError(f"{root.name} 不是 MMD Root")
        _model_import_scale(root)
    roots = tuple(root for root in roots if not is_running(root))
    if not roots:
        raise RuntimeError("勾选的 MMD 模型均已在预览")
    started = []
    try:
        for root in roots:
            started.append(_start_preview(context, root))
    except Exception:
        for session in started:
            stop_preview(root=session.root, restore=True)
        raise
    return tuple(started)


def stop_preview(root=None, restore=True):
    global _STEP_EXECUTOR
    if root is None:
        sessions = list(_ACTIVE_SESSIONS.values())
        _ACTIVE_SESSIONS.clear()
        worlds = list(_ACTIVE_WORLDS.values())
        _ACTIVE_WORLDS.clear()
        for world in worlds:
            world.close()
    else:
        session = _ACTIVE_SESSIONS.pop(root.name, None)
        sessions = [session] if session is not None else []
    for session in sessions:
        world = session.world
        if world is not None:
            world.remove(session)
        session.close(restore=restore)
        if root is not None and world is not None:
            if world.sessions:
                world.reset()
            else:
                world.close()
                _ACTIVE_WORLDS.pop(world.key, None)
        if session.settings is not None:
            session.settings.preview_running = bool(_ACTIVE_SESSIONS)
            session.settings.preview_status = (
                f"运行中：{len(_ACTIVE_SESSIONS)} 个模型"
                if _ACTIVE_SESSIONS
                else "已停止"
            )
    if not _ACTIVE_SESSIONS and bpy.app.timers.is_registered(_timer_tick):
        bpy.app.timers.unregister(_timer_tick)
    if not _ACTIVE_SESSIONS:
        _TIMER_DEADLINE.reset()
    if not _ACTIVE_SESSIONS and _STEP_EXECUTOR is not None:
        _STEP_EXECUTOR.shutdown(wait=True)
        _STEP_EXECUTOR = None


def reset_preview(root):
    session = _ACTIVE_SESSIONS.get(root.name) if root is not None else None
    if session is None:
        raise RuntimeError("物理预览尚未启动")
    session.world.reset()
    session.settings.preview_status = "运行中：已恢复启动快照并重置物理"
    return session


def reset_all_previews():
    if not _ACTIVE_WORLDS:
        raise RuntimeError("物理预览尚未启动")
    for world in tuple(_ACTIVE_WORLDS.values()):
        world.reset()
    for session in _ACTIVE_SESSIONS.values():
        session.settings.preview_status = "运行中：已恢复全部启动快照并重置物理"
    return tuple(_ACTIVE_SESSIONS.values())


_JOB_PAUSED = False


def _timer_tick(_wall_seconds=None):
    global _JOB_PAUSED
    if not scene_access_allowed():
        _JOB_PAUSED = True
        return 0.1
    if _JOB_PAUSED:
        _JOB_PAUSED = False
        _TIMER_DEADLINE.reset()
        for world in _ACTIVE_WORLDS.values():
            world.time_driver.reset()
    if not _ACTIVE_SESSIONS:
        _TIMER_DEADLINE.reset()
        return None
    if _RUNTIME_SUSPENDED:
        _TIMER_DEADLINE.reset()
        return 1.0 / 60.0
    started = time.perf_counter()
    wall_seconds = started if _wall_seconds is None else float(_wall_seconds)
    if len(_ACTIVE_SESSIONS) > 1:
        interval = _timer_tick_parallel(tuple(_ACTIVE_SESSIONS.values()), wall_seconds)
    else:
        intervals = []
        interactive = _wall_seconds is None and not bpy.app.background
        for session in list(_ACTIVE_SESSIONS.values()):
            intervals.append(
                _timer_tick_session(
                    session,
                    wall_seconds,
                    interactive=interactive,
                )
            )
        interval = min(intervals)
    if _wall_seconds is not None:
        return interval
    return _TIMER_DEADLINE.next_delay(
        started,
        time.perf_counter(),
        interval,
    )


def _step_executor():
    global _STEP_EXECUTOR
    if _STEP_EXECUTOR is None:
        _STEP_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
            max_workers=max(1, os.cpu_count() or 1),
            thread_name_prefix="mmd-physics",
        )
    return _STEP_EXECUTOR


def _recover_tick_failure(session, error, interval):
    traceback.print_exception(type(error), error, error.__traceback__)
    session.consecutive_tick_failures += 1
    session.snapshot_reset_pending = True
    try:
        session.reset_solver()
        session.snapshot_reset_pending = False
        session.auto_reset_count += 1
        session.settings.preview_status = (
            "运行中：异常后已恢复启动快照 "
            f"({type(error).__name__}: {error})"
        )
    except Exception as recovery_error:
        traceback.print_exc()
        session.settings.preview_status = (
            "运行中：启动快照恢复失败，将继续重试 "
            f"({type(recovery_error).__name__}: {recovery_error})"
        )
    return interval


def _timer_tick_parallel(sessions, wall_seconds):
    intervals = {
        session: 1.0 / max(session.settings.preview_frequency, 1)
        for session in sessions
    }
    prepared = []
    for world in tuple(dict.fromkeys(session.world for session in sessions)):
        try:
            world.drain()
            world.sample_time(wall_seconds)
        except Exception as error:
            session = world.sessions[0]
            _recover_tick_failure(session, error, intervals[session])
    for attempt in range(2):
        prepared.clear()
        generations = {world: world.generation for world in _ACTIVE_WORLDS.values()}
        for session in sessions:
            try:
                if session.snapshot_reset_pending:
                    session.reset_solver()
                    session.snapshot_reset_pending = False
                    session.settings.preview_status = "运行中：已恢复启动快照并继续物理"
                session.prepare_step()
                prepared.append(session)
            except Exception as error:
                _recover_tick_failure(session, error, intervals[session])
        if not any(world.generation != generation for world, generation in generations.items()):
            break
        if attempt == 1:
            return min(intervals.values())
    worlds = tuple(dict.fromkeys(session.world for session in prepared))
    futures = {
        _step_executor().submit(
            world.step, int(world.sessions[0].settings.preview_substeps)
        ): world
        for world in worlds
    }
    stepped_worlds = []
    for future, world in futures.items():
        try:
            if future.result():
                stepped_worlds.append(world)
        except Exception as error:
            session = world.sessions[0]
            _recover_tick_failure(session, error, intervals[session])
    for world in worlds:
        try:
            stepped = world in stepped_worlds
            outputs = None
            for session in prepared:
                if session.world is world and (stepped or session.output_displaced):
                    if outputs is None:
                        outputs = world.outputs()
                    session.apply_step(*outputs)
                    session.consecutive_tick_failures = 0
        except Exception as error:
            session = world.sessions[0]
            _recover_tick_failure(session, error, intervals[session])
    return min(intervals.values())


def _timer_tick_session(session, wall_seconds, interactive=False):
    interval = 1.0 / max(session.settings.preview_frequency, 1)
    try:
        session.world.sample_time(wall_seconds)
    except Exception as error:
        return _recover_tick_failure(session, error, interval)
    if session.snapshot_reset_pending:
        try:
            session.reset_solver()
            session.snapshot_reset_pending = False
            session.settings.preview_status = "运行中：已恢复启动快照并继续物理"
        except Exception as recovery_error:
            traceback.print_exc()
            session.settings.preview_status = (
                "运行中：启动快照恢复失败，将继续重试 "
                f"({type(recovery_error).__name__}: {recovery_error})"
            )
            return interval
    try:
        session._interactive_timer_tick = interactive
        try:
            session.tick()
        finally:
            session._interactive_timer_tick = False
        session.consecutive_tick_failures = 0
    except Exception as error:
        return _recover_tick_failure(session, error, interval)
    return interval
