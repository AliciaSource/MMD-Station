from ..blender_compat import action_fcurves, assign_action, bone_selected
from ..execution_guard import scene_access_allowed
from dataclasses import dataclass, field
from pathlib import Path

import bpy
from bpy.app.handlers import persistent

from .coordinates import (
    blender_pose_matrix,
    blender_position_to_mmd,
    blender_rotation_to_mmd_rows,
    mmd_position_to_blender,
)
from .ffi import NativeBoneSolver
from .model_definition import (
    bone_settings,
    export_bones,
    is_source_definition,
    source_bones,
)
from .runtime import (
    MMDIKRuntimeError,
    canonical_armature,
    refresh_bindings,
    restore_owned_constraints,
    runtime_state,
    set_owned_bones,
)
from .vmd_hook import SOURCE_FRAME_KEY, SOURCE_VMD_KEY
from .vmd_motion import VmdMotion, ik_toggle, ik_toggle_keys, rotation_channel


_SESSIONS = {}
CURRENT_MODEL = "<current model>"
ACTION_SEEN_KEY = "mmd_station_ik_seen"


@dataclass
class UndoRedoPoseTransaction:
    input_basis: dict
    presented_basis: dict
    selected_names: tuple


def _resolve_live_source_path(root):
    source_path = Path(str(root.get("spx_mmd_ik_source_pmx", "")))
    if source_path.is_file():
        return source_path
    import_folder = Path(str(root.get("import_folder", "")))
    candidates = tuple(import_folder.glob("*.pmx")) if import_folder.is_dir() else ()
    if len(candidates) == 1:
        root["spx_mmd_ik_source_pmx"] = str(candidates[0])
        return candidates[0]
    return source_path


def _definition_properties(value, exclude=()):
    """Snapshot authored RNA values without retaining undo-invalidated pointers."""
    if value is None:
        return ()
    entries = []
    for prop in value.bl_rna.properties:
        name = prop.identifier
        if name in {"rna_type", "active_data"} or name in exclude:
            continue
        if prop.type == "COLLECTION":
            item = tuple(_definition_properties(child) for child in getattr(value, name))
        elif prop.is_readonly:
            continue
        else:
            item = getattr(value, name)
            if prop.type == "POINTER":
                item = (
                    item.name_full,
                    item.library.filepath if item.library else "",
                ) if isinstance(item, bpy.types.ID) else None
            elif getattr(prop, "is_array", False):
                item = tuple(item)
            elif isinstance(item, set):
                item = tuple(sorted(item))
        entries.append((name, item))
    return tuple(entries)


def _current_model_definition(root, canonical):
    """Identify the native bone definition, excluding pose and presentation state.

    A memory-only solver has no persistent PMX path. Pose undo may reuse it, but
    rest-bone, hierarchy, IK-limit, append-transform or Morph edits must rebuild.
    Do not use RNA pointers here: Blender can replace them during undo.
    """
    pose_fields = (
        "lock_location", "lock_rotation", "is_mmd_shadow_bone",
        *(prefix + axis for prefix in (
            "lock_ik_", "use_ik_limit_", "ik_min_", "ik_max_",
        ) for axis in "xyz"),
    )
    bones = []
    for pose_bone in canonical.pose.bones:
        bone = pose_bone.bone
        bones.append((
            bone.name, bone.parent.name if bone.parent else "", bone.use_connect,
            tuple(value for row in bone.matrix_local for value in row),
            tuple(bone.tail_local),
            tuple(tuple(item) if hasattr(item, "__len__") else item
                  for item in (getattr(pose_bone, name, None) for name in pose_fields)),
            _definition_properties(getattr(pose_bone, "mmd_bone", None),
                                   exclude=("is_additional_transform_dirty",)),
            tuple(_definition_properties(
                constraint,
                exclude=("mute", "influence") if constraint.type == "IK"
                or constraint.name.lower().startswith("mmd_") else ("influence",),
            )
                  for constraint in pose_bone.constraints
                  if constraint.type in {"IK", "LIMIT_ROTATION"}
                  or constraint.name.lower().startswith("mmd_")),
        ))
    mmd_root = root.mmd_root
    return (
        tuple(bones), mmd_root.ik_loop_factor,
        tuple(tuple(_definition_properties(morph) for morph in getattr(mmd_root, name))
              for name in ("bone_morphs", "group_morphs")),
    )


def _pose_bone_name(pose_bone):
    mmd = getattr(pose_bone, "mmd_bone", None)
    for value in (
        getattr(mmd, "name_j", "") if mmd else "",
        getattr(mmd, "name_e", "") if mmd else "",
        pose_bone.name,
    ):
        if value:
            yield value


def _transform_modal_active():
    window = getattr(bpy.context, "window", None)
    operators = getattr(window, "modal_operators", ()) if window else ()
    return any(
        str(getattr(operator, "bl_idname", "")).startswith("TRANSFORM_OT_")
        for operator in operators
    )


def _transform_modal_pose_matrices(armature):
    if not _transform_modal_active():
        return {}
    active = getattr(bpy.context, "object", None)
    if active is not armature or getattr(active, "mode", "") != "POSE":
        return {}
    return {
        pose_bone.name: pose_bone.matrix_basis.copy()
        for pose_bone in armature.pose.bones
        if bone_selected(pose_bone)
    }


def _bone_map(armature, solver):
    exact = {pose_bone.name: pose_bone for pose_bone in armature.pose.bones}
    aliases = {}
    for pose_bone in armature.pose.bones:
        for name in _pose_bone_name(pose_bone):
            aliases.setdefault(name, pose_bone)
    return tuple(exact.get(name) or aliases.get(name) for name in solver.names)


def _infer_scale(mapping, solver):
    numerator = 0.0
    denominator = 0.0
    for index, pose_bone in enumerate(mapping):
        if pose_bone is None:
            continue
        source = mmd_position_to_blender(solver.rest_positions[index], 1.0)
        target = pose_bone.bone.head_local
        numerator += source[0] * target.x + source[1] * target.y + source[2] * target.z
        denominator += source[0] ** 2 + source[1] ** 2 + source[2] ** 2
    if denominator <= 1.0e-12:
        raise MMDIKRuntimeError("无法从 PMX 与 Runtime Armature 推导导入缩放")
    scale = numerator / denominator
    if not 1.0e-6 < scale < 1000.0:
        raise MMDIKRuntimeError(f"PMX/Blender 坐标缩放异常：{scale:g}")
    return scale


def _is_generated_constraint(constraint, runtime):
    name = constraint.name.lower()
    if name.startswith("mmd_"):
        return True
    return constraint.type == "IK" and getattr(constraint, "target", None) == runtime


def _mute_generated_constraints(runtime):
    muted = []
    for pose_bone in runtime.pose.bones:
        for constraint in pose_bone.constraints:
            if not _is_generated_constraint(constraint, runtime):
                continue
            muted.append((pose_bone.name, constraint.name, bool(constraint.mute)))
            constraint.mute = True
    return muted


def _ik_output_bone_names(armature):
    owned = set()
    for pose_bone in armature.pose.bones:
        for constraint in pose_bone.constraints:
            if (
                constraint.type != "IK"
                or getattr(constraint, "target", None) != armature
            ):
                continue
            link = pose_bone
            remaining = int(constraint.chain_count)
            while link is not None and (remaining > 0 or constraint.chain_count == 0):
                owned.add(link.name)
                link = link.parent
                remaining -= 1
            target_names = {pose_bone.name, constraint.subtarget}
            for target_bone in armature.pose.bones:
                if any(
                    target_constraint.name.lower().startswith("mmd_ik_target_")
                    and getattr(target_constraint, "target", None) == armature
                    and target_constraint.subtarget in target_names
                    for target_constraint in target_bone.constraints
                ):
                    owned.add(target_bone.name)
    for bone_name in tuple(owned):
        parent = armature.pose.bones[bone_name].parent
        while parent is not None:
            if parent.name in owned:
                parent = parent.parent
                continue
            if not any(
                constraint.name.lower().startswith("mmd_")
                for constraint in parent.constraints
            ):
                break
            owned.add(parent.name)
            parent = parent.parent
    return frozenset(owned)


def _ik_input_bone_names(armature, output_names):
    inputs = set(output_names)
    pending = list(output_names)
    while pending:
        bone_name = pending.pop()
        pose_bone = armature.pose.bones.get(bone_name)
        if pose_bone is None:
            continue
        dependencies = []
        if pose_bone.parent is not None:
            dependencies.append(pose_bone.parent)
        for constraint in pose_bone.constraints:
            for target_name in (
                getattr(constraint, "subtarget", ""),
                getattr(constraint, "pole_subtarget", ""),
            ):
                dependency = armature.pose.bones.get(target_name)
                if dependency is not None:
                    dependencies.append(dependency)
        for dependency in dependencies:
            if dependency.name in inputs:
                continue
            inputs.add(dependency.name)
            pending.append(dependency.name)
    return frozenset(inputs)


def _restore_constraints(runtime, muted):
    for bone_name, constraint_name, previous in muted:
        pose_bone = runtime.pose.bones.get(bone_name)
        constraint = pose_bone.constraints.get(constraint_name) if pose_bone else None
        if constraint is not None:
            constraint.mute = previous


def _mute_all_constraints(armature):
    muted = []
    for pose_bone in armature.pose.bones:
        for constraint in pose_bone.constraints:
            muted.append((pose_bone.name, constraint.name, bool(constraint.mute)))
            constraint.mute = True
    return muted


def _raw_pose_matrices(armature, bases, names):
    """Armature-space matrices of the named bones posed by these bases alone."""
    matrices = {}

    def resolve(pose_bone):
        cached = matrices.get(pose_bone.name)
        if cached is not None:
            return cached
        rest = pose_bone.bone.matrix_local
        basis = bases.get(pose_bone.name, pose_bone.matrix_basis)
        if pose_bone.parent is None:
            matrix = rest @ basis
        else:
            parent_matrix = resolve(pose_bone.parent)
            matrix = (
                parent_matrix
                @ pose_bone.parent.bone.matrix_local.inverted_safe()
                @ rest
                @ basis
            )
        matrices[pose_bone.name] = matrix
        return matrix

    for name in names:
        resolve(armature.pose.bones[name])
    return matrices


def _submit_live_pose(session, canonical):
    """Give the solver the pose of the bones the IK depends on; its result is read for
    no others."""
    matrices = _raw_pose_matrices(canonical, session.input_basis, session.input_bone_names)
    session.solver.begin_live_input()
    for index, runtime_bone in enumerate(session.mapping):
        if runtime_bone is None or runtime_bone.name not in session.input_bone_names:
            continue
        source_bone = canonical.pose.bones[runtime_bone.name]
        pose_matrix = matrices[source_bone.name]
        rest_orientation = source_bone.bone.matrix_local.to_3x3().to_4x4()
        head_transform = pose_matrix @ rest_orientation.inverted_safe()
        session.solver.set_live_matrix(
            index,
            blender_position_to_mmd(head_transform.translation, session.scale),
            blender_rotation_to_mmd_rows(head_transform.to_3x3()),
        )


def _live_input_signature(canonical, scene, bone_names=None):
    values = [int(scene.frame_current), float(scene.frame_subframe)]
    pose_bones = (
        canonical.pose.bones
        if bone_names is None
        else (
            canonical.pose.bones[name]
            for name in sorted(bone_names)
            if name in canonical.pose.bones
        )
    )
    for pose_bone in pose_bones:
        values.extend(float(value) for row in pose_bone.matrix_basis for value in row)
    return tuple(values)


def _matrix_near_identity(matrix, tolerance=1.0e-6):
    return max(
        abs(matrix[row][column] - (1.0 if row == column else 0.0))
        for row in range(4)
        for column in range(4)
    ) < tolerance


def _same_pose(first, second, tolerance=1.0e-5):
    """A pose written back from its matrix comes out a rounding away from it."""
    return first == second or all(
        abs(a - b) < tolerance for left, right in zip(first, second) for a, b in zip(left, right)
    )


def _cleared_pose_snapshot(canonical, output_basis):
    changed = []
    for name, output in output_basis.items():
        pose_bone = canonical.pose.bones.get(name)
        if pose_bone is None or pose_bone.matrix_basis == output:
            continue
        changed.append(name)
    if len(changed) < 2 or any(
        not _matrix_near_identity(pose_bone.matrix_basis)
        for pose_bone in canonical.pose.bones
    ):
        return None
    return {
        pose_bone.name: pose_bone.matrix_basis.copy()
        for pose_bone in canonical.pose.bones
    }


def _current_action(armature):
    return armature.animation_data.action if armature.animation_data else None


def _motion_key(armature):
    """The VMD the action of the armature came from and the frame it starts at."""
    action = _current_action(armature)
    path = str(action.get(SOURCE_VMD_KEY, "")) if action is not None else ""
    if not path or not Path(path).is_file():
        return "", 1
    return path, int(action.get(SOURCE_FRAME_KEY, 1))


def _pose_curves(armature):
    return {
        (curve.data_path, curve.array_index): curve
        for curve in action_fcurves(_current_action(armature), armature)
    }


def _key_at(curve, frame):
    """The key of a curve at a frame, None without one."""
    points = curve.keyframe_points
    low, high = 0, len(points)
    while low < high:
        middle = (low + high) // 2
        if points[middle].co.x < frame - 1.0e-4:
            low = middle + 1
        else:
            high = middle
    if low < len(points) and abs(points[low].co.x - frame) < 1.0e-4:
        return points[low]
    return None


def _mmd_name(pose_bone):
    return pose_bone.mmd_bone.name_j or pose_bone.name


def _ik_control_bones(armature):
    """The bones carrying an MMD IK: what the IK constraints point at, or the parent of
    the helper bone mmd_tools puts in between."""
    names = set()
    for pose_bone in armature.pose.bones:
        for constraint in pose_bone.constraints:
            if constraint.type != "IK" or constraint.target != armature:
                continue
            control = armature.pose.bones.get(constraint.subtarget)
            if control is not None and control.mmd_shadow_bone_type == "IK_TARGET":
                control = control.parent
            if control is not None:
                names.add(control.name)
    return frozenset(names)


def _shared_parents(armature, names):
    """Bones all the given ones hang from: moving one carries the whole chain along."""
    shared = None
    for name in names:
        parents = {bone.name for bone in armature.pose.bones[name].parent_recursive}
        shared = parents if shared is None else shared & parents
    return shared or set()


def _basis_channel_values(pose_bone, basis, channel):
    location, rotation, scale = basis.decompose()
    if channel == "location":
        return tuple(location)
    if channel == "scale":
        return tuple(scale)
    if channel == "rotation_quaternion":
        return tuple(rotation)
    if channel == "rotation_euler":
        return tuple(rotation.to_euler(pose_bone.rotation_mode, pose_bone.rotation_euler))
    if channel == "rotation_axis_angle":
        axis, angle = rotation.to_axis_angle()
        return (angle, axis.x, axis.y, axis.z)
    return None


def _build_solver(root, canonical, state, names, motion_key, motion):
    """The solver and where its bones are from: the source PMX, or the current model
    when there is none or its bones and IK settings were changed in Blender."""
    vmd_path, blender_start = motion_key
    source_path = _resolve_live_source_path(root)
    solver = None
    scale = 0.08
    if source_path.is_file():
        solver = NativeBoneSolver(source_path, vmd_path)
        mapping = _bone_map(canonical, solver)
        if not any(item is not None for item in mapping):
            solver.close()
            raise MMDIKRuntimeError("当前模型与 native PMX 骨名完全不匹配")
        scale = _infer_scale(mapping, solver)
    restore_owned_constraints(canonical, state)
    if solver is not None:
        mmd_names = {_mmd_name(canonical.pose.bones[name]) for name in names}
        _data, bones = export_bones(root, canonical, 1.0 / scale, physics=False)
        if is_source_definition(source_bones(source_path), bones, mmd_names):
            return solver, str(source_path)
        solver.close()
    if motion is not None:
        # The current bones can be written in any unit. In that of the motion its file
        # applies to them; a source PMX of another shape says little about it.
        scale = motion.import_scale(
            _pose_curves(canonical),
            [(canonical.pose.bones[name], _mmd_name(canonical.pose.bones[name])) for name in names],
            blender_start,
        ) or scale
    data, _bones = export_bones(root, canonical, 1.0 / scale)
    return NativeBoneSolver(data, vmd_path), CURRENT_MODEL


@dataclass
class Session:
    root_name: str
    runtime_name: str
    pmx_path: str
    vmd_path: str
    blender_start: int
    vmd_start: int
    solver: NativeBoneSolver
    mapping: tuple
    scale: float
    muted_constraints: list
    original_action: object
    last_vmd_frame: int | None = None
    bone_indices: dict = field(default_factory=dict)
    external_transforms: dict = field(default_factory=dict)
    canonical_name: str = ""
    live: bool = False
    updating: bool = False
    input_signature: tuple = ()
    source_vmd: bool = False
    pose_override: bool = False
    input_basis: dict = field(default_factory=dict)
    output_basis: dict = field(default_factory=dict)
    presented_basis: dict = field(default_factory=dict)
    suspended: bool = False
    # The action no longer is the VMD the solver holds.
    action_input: bool = False
    motion: VmdMotion | None = None
    motion_key: tuple = ("", 1)
    action_pointer: int = 0
    # IK switches: solver index, bone and the keys of the switch.
    ik_switches: tuple = ()
    # Bones the IK depends on that nothing animates: they stay where they are posed.
    unkeyed_bones: tuple = ()
    # IK bones that no evaluation puts back on the motion as a whole.
    partly_animated: tuple = ()
    # IK bones that nothing animates, and those whose scale alone nothing does.
    posed_bones: frozenset = frozenset()
    unscaled_bones: frozenset = frozenset()
    edited_bone: str = ""
    # The last evaluation took the pose from Blender, not from the VMD.
    from_blender: bool = False
    bone_settings: tuple = ()
    solver_matrices: dict = field(default_factory=dict)
    desired_pose: dict = field(default_factory=dict)
    output_indices: tuple | None = None
    input_bone_names: frozenset = frozenset()
    undo_redo_transaction: UndoRedoPoseTransaction | None = None
    definition_signature: tuple = ()
    runtime_session_id: str = ""

    def output_bone_names(self):
        indices = (
            range(len(self.mapping))
            if self.output_indices is None
            else self.output_indices
        )
        return frozenset(
            self.mapping[index].name
            for index in indices
            if self.mapping[index] is not None
        )

    def _capture_external_pose(self, canonical, scene):
        if not self.input_signature:
            return False
        current_frame = (int(scene.frame_current), float(scene.frame_subframe))
        if self.input_signature[:2] != current_frame:
            return False
        signature = _live_input_signature(canonical, scene, self.input_bone_names)
        if signature == self.input_signature:
            return False
        cleared = _cleared_pose_snapshot(canonical, self.presented_basis)
        if cleared is not None:
            self.input_basis = cleared
            self.pose_override = True
        else:
            curves = None
            for name, output in self.presented_basis.items():
                pose_bone = canonical.pose.bones.get(name)
                source = self.input_basis.get(name)
                if (
                    pose_bone is None
                    or source is None
                    or _same_pose(pose_bone.matrix_basis, output)
                ):
                    continue
                if curves is None:
                    curves = _pose_curves(canonical)
                if self._is_animated_pose(pose_bone, curves, scene.frame_current_final):
                    self.input_basis[name] = pose_bone.matrix_basis.copy()
                    continue
                self.input_basis[name] = source @ (
                    output.inverted_safe() @ pose_bone.matrix_basis
                )
                self.pose_override = True
        self.input_signature = signature
        return True

    @staticmethod
    def _is_animated_pose(pose_bone, curves, frame):
        """Whether a bone stands where its curves put it: Blender evaluated the action
        again, which is the motion and not somebody posing the bone."""
        path = pose_bone.path_from_id()
        animated = False
        for channel in ("location", rotation_channel(pose_bone)):
            for index, value in enumerate(getattr(pose_bone, channel)):
                curve = curves.get((f"{path}.{channel}", index))
                if curve is None:
                    continue
                if abs(curve.evaluate(frame) - value) > 1.0e-5:
                    return False
                animated = True
        return animated

    def read_action(self, canonical):
        """Look at the action again after it was edited or replaced."""
        curves = _pose_curves(canonical)
        action = _current_action(canonical)
        self.action_pointer = action.as_pointer() if action is not None else 0
        pose_bones = canonical.pose.bones
        controls = _ik_control_bones(canonical)
        self.ik_switches = tuple(
            (self.bone_indices[name], name, ik_toggle_keys(curves, pose_bones[name]))
            for name in sorted(controls)
            if name in self.bone_indices
        )
        names = [
            name for name in self.input_bone_names | controls
            if not pose_bones[name].is_mmd_shadow_bone
        ]
        shared = _shared_parents(canonical, self.output_bone_names() | controls)
        keyed = {path.rpartition(".")[0] for path, _index in curves}
        self.unkeyed_bones = tuple(
            name for name in names
            if name not in shared and pose_bones[name].path_from_id() not in keyed
        )
        self._sort_output_bones(canonical, curves)
        # The bone found edited last time comes first: it mostly still is.
        names.sort(key=lambda name: name != self.edited_bone)
        self.edited_bone = next(
            (
                name for name in names
                if self.source_vmd and not self.motion.matches(
                    curves, pose_bones[name], _mmd_name(pose_bones[name]),
                    self.blender_start, self.scale,
                )
            ),
            "",
        )
        self.action_input = bool(self.edited_bone)

    def _sort_output_bones(self, canonical, curves):
        """What has to be done about each IK bone, which holds the IK result, before
        the next frame's motion is read from it. Nothing for one whose location and
        rotation are both keyed; the pose one without any animation has is known."""
        animation = canonical.animation_data
        layered = animation is not None and len(animation.nla_tracks) > 0
        driven = {
            curve.data_path.rpartition(".")[0]
            for curve in (animation.drivers if animation is not None else ())
        }
        partly = []
        posed = []
        unscaled = []
        for name in self.output_bone_names():
            pose_bone = canonical.pose.bones[name]
            path = pose_bone.path_from_id()
            channels = [
                (f"{path}.{channel}", index)
                for channel in ("location", rotation_channel(pose_bone), "scale")
                for index in range(len(getattr(pose_bone, channel)))
            ]
            keyed = [channel in curves for channel in channels]
            if layered or path in driven:
                partly.append(name)
            elif not any(keyed):
                posed.append(name)
            elif not all(keyed[:-3]) or any(keyed[-3:]) and not all(keyed[-3:]):
                partly.append(name)
            elif not any(keyed[-3:]):
                unscaled.append(name)
        self.partly_animated = tuple(partly)
        self.posed_bones = frozenset(posed)
        self.unscaled_bones = frozenset(unscaled)

    def make_way_for_motion(self):
        """Before Blender evaluates the next frame over the IK result: take it off the
        bones that would keep a part of it. Writing any bone makes Blender copy the
        whole armature for the evaluation, so nothing is written without need."""
        scaled = [
            name for name in self.unscaled_bones
            if name in self.input_basis
            and max(abs(value - 1.0) for value in self.input_basis[name].to_scale()) > 1.0e-5
        ]
        names = (*self.partly_animated, *scaled)
        if names:
            self.restore_input(update=False, names=names)

    def load_motion(self, canonical):
        """Give the solver the motion the armature has now."""
        self.motion_key = _motion_key(canonical)
        self.vmd_path, self.blender_start = self.motion_key
        self.source_vmd = bool(self.vmd_path)
        self.motion = VmdMotion(self.vmd_path) if self.source_vmd else None
        self.solver.set_motion(self.vmd_path)
        self.last_vmd_frame = None
        self.solver_matrices.clear()
        self.read_action(canonical)

    def follow_action(self, canonical, edited):
        if self.motion_key != _motion_key(canonical):
            self.load_motion(canonical)
            return True
        action = _current_action(canonical)
        if edited or self.action_pointer != (action.as_pointer() if action is not None else 0):
            self.read_action(canonical)
            return True
        return False

    def reads_vmd(self, canonical, frame):
        """Whether the pose at a frame is the one in the VMD file."""
        if (
            not self.source_vmd
            or self.pose_override
            or self.action_input
            or frame < self.blender_start
        ):
            return False
        pose_bones = canonical.pose.bones
        return all(
            ik_toggle(pose_bones[name], keys, frame)
            == self.motion.ik_enabled(
                _mmd_name(pose_bones[name]), self.vmd_start + frame - self.blender_start
            )
            for _index, name, keys in self.ik_switches
        ) and all(
            _matrix_near_identity(self.input_basis[name])
            for name in self.unkeyed_bones
            if name in self.input_basis
        )

    def solve(self, canonical, frame):
        """Evaluate the solver for the pose in input_basis at a Blender frame."""
        target = float(
            self.vmd_start + frame - self.blender_start if self.source_vmd else frame
        )
        if self.reads_vmd(canonical, frame):
            self.solver.end_live_input()
            if self.from_blender or self.last_vmd_frame is None or target < self.last_vmd_frame:
                self.solver.reset()
                first = int(self.vmd_start)
            else:
                first = int(self.last_vmd_frame) + 1
            for step in range(first, int(target) + 1):
                self.solver.evaluate(float(step))
            if target != int(target):
                self.solver.evaluate(target)
            self.from_blender = False
        else:
            _submit_live_pose(self, canonical)
            for index, name, keys in self.ik_switches:
                self.solver.set_live_ik_enabled(
                    index, ik_toggle(canonical.pose.bones[name], keys, frame)
                )
            self.solver.evaluate(target)
            self.from_blender = True
        self.last_vmd_frame = target

    def solve_copy(self, armature, frame):
        """Offline: the armature, a copy of the model's, stands in the motion's pose of
        this frame. Put the IK result on it."""
        self.input_basis = {
            pose_bone.name: pose_bone.matrix_basis.copy()
            for pose_bone in armature.pose.bones
        }
        self.solve(armature, frame)
        self._write_output(armature, force=True)

    def restore_copy(self, armature):
        """Take the IK result off the copy again before the next frame's pose."""
        output_names = self.output_bone_names()
        for name, matrix in self.input_basis.items():
            if name in output_names:
                armature.pose.bones[name].matrix_basis = matrix

    def _write_output(self, runtime, force=False):
        """Pose the IK chains the way the solver has them; the bones written.

        A bone whose evaluated matrix already is the wanted one is left alone, unless
        force says that the matrices were not evaluated since the pose changed.
        """
        indices = (
            range(len(self.mapping))
            if self.output_indices is None
            else self.output_indices
        )
        mapped = [
            (index, self.mapping[index])
            for index in indices
            if self.mapping[index] is not None
        ]
        mapped.sort(key=lambda item: len(item[1].parent_recursive))
        desired_items = {index: pose_bone for index, pose_bone in mapped}
        for _index, pose_bone in mapped:
            parent = pose_bone.parent
            while parent is not None:
                parent_index = self.bone_indices.get(parent.name)
                if parent_index is not None:
                    desired_items.setdefault(parent_index, parent)
                parent = parent.parent
        desired = {}
        for index, pose_bone in desired_items.items():
            values = self.solver.matrix(index)
            if self.solver_matrices.get(index) != values:
                self.solver_matrices[index] = values
                self.desired_pose[pose_bone.name] = blender_pose_matrix(
                    values,
                    self.scale,
                    pose_bone.bone.matrix_local,
                )
            desired[pose_bone.name] = self.desired_pose[pose_bone.name]
        changed = set()
        for index, pose_bone in mapped:
            parent = pose_bone.parent
            if parent is None:
                needs_write = force or pose_bone.matrix != desired[pose_bone.name]
            else:
                needs_write = (
                    force
                    or parent.name in changed
                    or pose_bone.matrix != desired[pose_bone.name]
                )
            if not needs_write:
                continue
            if parent is None:
                basis = pose_bone.bone.convert_local_to_pose(
                    desired[pose_bone.name], pose_bone.bone.matrix_local, invert=True
                )
            else:
                basis = pose_bone.bone.convert_local_to_pose(
                    desired[pose_bone.name],
                    pose_bone.bone.matrix_local,
                    parent_matrix=desired.get(parent.name, parent.matrix),
                    parent_matrix_local=parent.bone.matrix_local,
                    invert=True,
                )
            if pose_bone.matrix_basis != basis:
                pose_bone.matrix_basis = basis
                if max(abs(value - 1.0) for value in pose_bone.scale) < 1.0e-5:
                    # The next frame's motion is read with the scale that stands here.
                    pose_bone.scale = (1.0, 1.0, 1.0)
                changed.add(pose_bone.name)
        return mapped

    def _apply_output(self, runtime, update=True):
        preserved = _transform_modal_pose_matrices(runtime)
        mapped = self._write_output(runtime)
        for name, matrix in sorted(
            preserved.items(),
            key=lambda item: len(runtime.pose.bones[item[0]].parent_recursive),
        ):
            pose_bone = runtime.pose.bones.get(name)
            if pose_bone is not None:
                pose_bone.matrix_basis = matrix
        runtime.update_tag(refresh={"OBJECT"})
        if update:
            bpy.context.view_layer.update()
        self.output_basis = {
            pose_bone.name: pose_bone.matrix_basis.copy()
            for _index, pose_bone in mapped
        }
        self.presented_basis = {
            pose_bone.name: pose_bone.matrix_basis.copy()
            for pose_bone in runtime.pose.bones
            if not self.input_bone_names or pose_bone.name in self.input_bone_names
        }
        self.input_signature = _live_input_signature(
            runtime,
            bpy.context.scene,
            self.input_bone_names,
        )

    def sync_output_pose(self, canonical, scene):
        output_names = self.output_bone_names()
        self.output_basis = {
            pose_bone.name: pose_bone.matrix_basis.copy()
            for pose_bone in canonical.pose.bones
            if pose_bone.name in output_names
        }
        self.presented_basis = {
            pose_bone.name: pose_bone.matrix_basis.copy()
            for pose_bone in canonical.pose.bones
            if not self.input_bone_names or pose_bone.name in self.input_bone_names
        }
        self.input_signature = _live_input_signature(
            canonical,
            scene,
            self.input_bone_names,
        )

    def repair_current_action_keys(self, canonical, frame):
        """Keys just made from the shown pose hold the IK result. Give them the pose the
        IK started from; keys with any other value are the user's."""
        changed = False
        curves = None
        for name, shown in self.output_basis.items():
            pose_bone = canonical.pose.bones.get(name)
            source = self.input_basis.get(name)
            if pose_bone is None or source is None or source == shown:
                continue
            if curves is None:
                curves = _pose_curves(canonical)
            path = pose_bone.path_from_id()
            for channel in ("location", rotation_channel(pose_bone), "scale"):
                shown_values = _basis_channel_values(pose_bone, shown, channel)
                keys = [
                    _key_at(curve, frame) if curve is not None else None
                    for curve in (
                        curves.get((f"{path}.{channel}", index))
                        for index in range(len(shown_values))
                    )
                ]
                held = [
                    (key, index) for index, key in enumerate(keys) if key is not None
                ]
                sign = next(
                    (
                        sign
                        for sign in (1.0, -1.0)[: 2 if channel == "rotation_quaternion" else 1]
                        if all(
                            abs(key.co.y - sign * shown_values[index]) < 1.0e-5
                            for key, index in held
                        )
                    ),
                    None,
                )
                if not held or sign is None:
                    continue
                values = _basis_channel_values(pose_bone, source, channel)
                for key, index in held:
                    if abs(key.co.y - sign * values[index]) > 1.0e-5:
                        key.co.y = sign * values[index]
                        changed = True
        if changed:
            _current_action(canonical).update_tag()
        return changed

    def restore_input(self, update=True, names=None):
        """Put the pose the IK started from back on the IK bones, or the named ones."""
        canonical = bpy.data.objects.get(self.canonical_name or self.runtime_name)
        if canonical is None:
            return
        output_names = self.output_bone_names() if names is None else names
        was_updating = self.updating
        self.updating = True
        try:
            for name, matrix in self.input_basis.items():
                if name not in output_names:
                    continue
                pose_bone = canonical.pose.bones.get(name)
                if pose_bone is not None:
                    pose_bone.matrix_basis = matrix
            canonical.update_tag(refresh={"OBJECT"})
            if update:
                bpy.context.view_layer.update()
        finally:
            self.updating = was_updating

    def close(self, update=True):
        runtime = bpy.data.objects.get(self.runtime_name)
        if runtime is not None:
            if self.live:
                self.restore_input(update=False)
            _restore_constraints(runtime, self.muted_constraints)
            # A live takeover leaves the action to the user.
            if not self.live and runtime.animation_data is not None:
                assign_action(runtime.animation_data, self.original_action)
            runtime.update_tag(refresh={"OBJECT"})
            if update:
                bpy.context.view_layer.update()
        self.solver.close()

    def target_frame(self, scene):
        return self.vmd_start + int(scene.frame_current) - self.blender_start

    def evaluate_to(self, scene):
        if self.live:
            return self.evaluate_live(scene)
        runtime = bpy.data.objects.get(self.runtime_name)
        if runtime is None:
            raise MMDIKRuntimeError("MMD IK Runtime Armature 已丢失")
        target = max(self.vmd_start, self.target_frame(scene))
        if self.last_vmd_frame is None or target < self.last_vmd_frame:
            self.solver.reset()
            self.external_transforms.clear()
            first = self.vmd_start
        elif target == self.last_vmd_frame:
            first = target + 1
        else:
            first = int(self.last_vmd_frame) + 1
        for frame in range(first, target + 1):
            self.solver.evaluate(frame)
        self.last_vmd_frame = target
        self._apply_output(runtime)

    def evaluate_live(self, scene, update=True, fresh=False, replaced=False):
        """Put the IK result of the scene's frame on the armature.

        fresh: Blender just evaluated the action on the pose the IK started from, so
        what stands there is the motion even if the frame is the same as before.
        replaced: it did so over the last IK result, which the bones without any
        animation still have.
        """
        if self.updating or self.suspended:
            return float(scene.frame_current)
        runtime = bpy.data.objects.get(self.runtime_name)
        canonical = bpy.data.objects.get(self.canonical_name)
        if runtime is None or canonical is None:
            raise MMDIKRuntimeError("MMD native 接管骨架已丢失")
        self.updating = True
        try:
            signature = _live_input_signature(
                canonical,
                scene,
                self.input_bone_names,
            )
            current_frame = (int(scene.frame_current), float(scene.frame_subframe))
            previous_frame = self.input_signature[:2] if self.input_signature else None
            fresh = fresh or previous_frame != current_frame
            if not self.input_basis or fresh:
                known = {
                    name: self.input_basis[name]
                    for name in (self.posed_bones if replaced else ())
                    if name in self.input_basis
                }
                self.input_basis = {
                    pose_bone.name: known.get(pose_bone.name) or pose_bone.matrix_basis.copy()
                    for pose_bone in canonical.pose.bones
                }
            if self.source_vmd and fresh:
                self.pose_override = False
            elif not fresh and signature != self.input_signature:
                self._capture_external_pose(canonical, scene)
            self.solve(canonical, scene.frame_current_final)
            self._apply_output(runtime, update=update)
        finally:
            self.updating = False
        return float(scene.frame_current)

    def _submit_exact_input(self):
        """Hand the solver the pose of the scene's frame for a direct evaluation."""
        if not self.live:
            return
        canonical = bpy.data.objects.get(self.canonical_name)
        if canonical is None:
            raise MMDIKRuntimeError("MMD native 控制骨架已丢失")
        scene = bpy.context.scene
        self._capture_external_pose(canonical, scene)
        if self.reads_vmd(canonical, scene.frame_current_final):
            self.solver.end_live_input()
        else:
            _submit_live_pose(self, canonical)

    def evaluate_exact(self, frame, apply_output=True):
        runtime = bpy.data.objects.get(self.runtime_name)
        if runtime is None:
            raise MMDIKRuntimeError("MMD IK Runtime Armature 已丢失")
        self._submit_exact_input()
        frame = max(float(self.vmd_start), float(frame))
        if self.last_vmd_frame is not None and frame < self.last_vmd_frame:
            self.solver.reset()
            self.external_transforms.clear()
        self.solver.evaluate(frame)
        self.last_vmd_frame = frame
        if apply_output:
            self._apply_output(runtime)
        return frame

    def evaluate_before_physics(self, frame, apply_output=True):
        runtime = bpy.data.objects.get(self.runtime_name)
        if runtime is None:
            raise MMDIKRuntimeError("MMD IK Runtime Armature 已丢失")
        self._submit_exact_input()
        frame = max(float(self.vmd_start), float(frame))
        if self.last_vmd_frame is not None and frame < self.last_vmd_frame:
            self.solver.reset()
            self.external_transforms.clear()
        self.solver.evaluate_before_physics(frame)
        self.last_vmd_frame = frame
        if apply_output:
            self._apply_output(runtime)
        return frame

    def has_blender_overrides(self):
        runtime = bpy.data.objects.get(self.runtime_name)
        if runtime is None:
            return False
        if runtime.animation_data is not None and runtime.animation_data.drivers:
            return True
        return any(
            not constraint.mute and not _is_generated_constraint(constraint, runtime)
            for pose_bone in runtime.pose.bones
            for constraint in pose_bone.constraints
        )


def start(root, pmx_path, vmd_path, blender_start=1, vmd_start=0):
    state = runtime_state(root)
    runtime = canonical_armature(root, state) if state and state.get("enabled") else None
    if runtime is None:
        raise MMDIKRuntimeError("请先启用 MMD IK 兼容")
    pmx = Path(bpy.path.abspath(str(pmx_path)))
    vmd = Path(bpy.path.abspath(str(vmd_path)))
    if not pmx.is_file():
        raise MMDIKRuntimeError(f"源 PMX 不存在：{pmx}")
    if not vmd.is_file():
        raise MMDIKRuntimeError(f"VMD 动作不存在：{vmd}")
    stop(root)
    solver = NativeBoneSolver(pmx, vmd)
    mapping = _bone_map(runtime, solver)
    matched = sum(item is not None for item in mapping)
    if not matched:
        solver.close()
        raise MMDIKRuntimeError("PMX 骨名与 Runtime Armature 完全不匹配")
    scale = _infer_scale(mapping, solver)
    original_action = runtime.animation_data.action if runtime.animation_data else None
    session = Session(
        root.name,
        runtime.name,
        str(pmx),
        str(vmd),
        int(blender_start),
        int(vmd_start),
        solver,
        mapping,
        scale,
        _mute_generated_constraints(runtime),
        original_action,
    )
    for index, pose_bone in enumerate(mapping):
        if pose_bone is None:
            continue
        session.bone_indices[pose_bone.name] = index
        for alias in _pose_bone_name(pose_bone):
            session.bone_indices.setdefault(alias, index)
    _SESSIONS[root.name] = session
    root["spx_mmd_ik_source_pmx"] = str(pmx)
    session.evaluate_to(bpy.context.scene)
    bpy.context.view_layer.update()
    return matched, solver.count, scale


def start_live(root, input_basis=None, update=True):
    state = runtime_state(root)
    canonical = canonical_armature(root, state) if state else None
    if not state or not state.get("enabled") or canonical is None:
        raise MMDIKRuntimeError("请先启用 MMD IK 兼容")
    stop(root)
    owned_bones = _ik_output_bone_names(canonical)
    input_bones = _ik_input_bone_names(canonical, owned_bones)
    vmd_path, blender_start = motion_key = _motion_key(canonical)
    motion = VmdMotion(vmd_path) if vmd_path else None
    solver, pmx_path = _build_solver(
        root, canonical, state, input_bones, motion_key, motion
    )
    muted = set_owned_bones(root, owned_bones)
    session = _live_session(
        root,
        canonical,
        solver,
        output_names=owned_bones,
        input_bone_names=input_bones,
        pmx_path=pmx_path,
        vmd_path=vmd_path,
        blender_start=blender_start,
        source_vmd=bool(vmd_path),
        motion=motion,
        motion_key=motion_key,
        muted_constraints=muted,
        bone_settings=bone_settings(canonical, input_bones),
        definition_signature=(
            _current_model_definition(root, canonical) if pmx_path == CURRENT_MODEL else ()
        ),
        runtime_session_id=state.get("session_id", ""),
        input_basis={
            name: matrix.copy()
            for name, matrix in (
                input_basis.items()
                if input_basis is not None
                else (
                    (pose_bone.name, pose_bone.matrix_basis)
                    for pose_bone in canonical.pose.bones
                )
            )
        },
    )
    _SESSIONS[root.name] = session
    session.evaluate_live(bpy.context.scene, update=update)
    return sum(item is not None for item in session.mapping), solver.count, session.scale


def _live_session(root, armature, solver, output_names, **values):
    mapping = _bone_map(armature, solver)
    if not any(item is not None for item in mapping):
        solver.close()
        raise MMDIKRuntimeError("当前模型与 native PMX 骨名完全不匹配")
    session = Session(
        root_name=root.name,
        runtime_name=armature.name,
        canonical_name=armature.name,
        vmd_start=0,
        solver=solver,
        mapping=mapping,
        scale=_infer_scale(mapping, solver),
        original_action=None,
        live=True,
        output_indices=tuple(
            index
            for index, pose_bone in enumerate(mapping)
            if pose_bone is not None and pose_bone.name in output_names
        ),
        **values,
    )
    for index, pose_bone in enumerate(mapping):
        if pose_bone is None:
            continue
        session.bone_indices[pose_bone.name] = index
        for alias in _pose_bone_name(pose_bone):
            session.bone_indices.setdefault(alias, index)
    session.read_action(armature)
    return session


def open_copy(root, armature):
    """The takeover of a model for a copy of its armature that is posed frame by frame
    without the scene (Session.solve_copy). The caller closes the solver. None while
    the model is not taken over."""
    live = _SESSIONS.get(root.name) if root is not None else None
    if live is None or not live.live:
        return None
    session = _live_session(
        root,
        armature,
        live.solver.duplicate(),
        output_names=live.output_bone_names(),
        input_bone_names=live.input_bone_names,
        pmx_path=live.pmx_path,
        vmd_path=live.vmd_path,
        blender_start=live.blender_start,
        source_vmd=live.source_vmd,
        motion=live.motion,
        motion_key=live.motion_key,
        muted_constraints=[],
        input_basis={name: matrix.copy() for name, matrix in live.input_basis.items()},
    )
    return session


def stop(root, update=True):
    if root is None:
        return
    session = _SESSIONS.pop(root.name, None)
    if session is not None:
        session.close(update=update)


def is_active(root):
    return root is not None and root.name in _SESSIONS


def is_live(root):
    session = _SESSIONS.get(root.name) if root is not None else None
    return session is not None and session.live


def refresh_action(root):
    """Look at the action again after an operator edited its keys."""
    session = _SESSIONS.get(root.name) if root is not None else None
    canonical = bpy.data.objects.get(session.canonical_name) if session else None
    if canonical is None or not session.live:
        return False
    session.follow_action(canonical, edited=True)
    return True


def owned_bone_names(root):
    """Bones whose pose is the result of the IK takeover. Whoever puts an earlier pose
    back on the armature leaves them out: written back they would count as posed by
    hand, and the takeover works them out from the rest of the pose anyway."""
    session = _SESSIONS.get(root.name) if root is not None else None
    if session is None or not session.live:
        return frozenset()
    return session.output_bone_names()


def replay_live(root, scene=None):
    session = _SESSIONS.get(root.name) if root is not None else None
    if session is None or not session.live:
        return False
    session.restore_input()
    session.last_vmd_frame = None
    session.pose_override = False
    session.input_signature = ()
    session.evaluate_live(scene or bpy.context.scene)
    return True


def capture_live_input(root):
    session = _SESSIONS.get(root.name) if root is not None else None
    if session is None or not session.live:
        return None
    return {name: matrix.copy() for name, matrix in session.input_basis.items()}


def restore_live_input(root, snapshot):
    session = _SESSIONS.get(root.name) if root is not None else None
    canonical = bpy.data.objects.get(session.canonical_name) if session and session.live else None
    if canonical is None or snapshot is None:
        return False
    session.input_basis = {name: matrix.copy() for name, matrix in snapshot.items()}
    for name, matrix in snapshot.items():
        pose_bone = canonical.pose.bones.get(name)
        if pose_bone is not None:
            pose_bone.matrix_basis = matrix
    canonical.update_tag(refresh={"OBJECT"})
    return True


def detach_all_sessions():
    for root_name, session in tuple(_SESSIONS.items()):
        if session.live:
            session.restore_input()
        session.solver.close()
        _SESSIONS.pop(root_name, None)


def suspend_sessions_for_undo_redo():
    for session in tuple(_SESSIONS.values()):
        if not session.live:
            continue
        canonical = bpy.data.objects.get(session.canonical_name)
        session.undo_redo_transaction = UndoRedoPoseTransaction(
            input_basis={
                name: matrix.copy()
                for name, matrix in session.input_basis.items()
            },
            presented_basis={
                name: matrix.copy()
                for name, matrix in session.presented_basis.items()
            },
            selected_names=tuple(
                pose_bone.name
                for pose_bone in canonical.pose.bones
                if bone_selected(pose_bone)
            ) if canonical is not None else (),
        )
        session.suspended = True
        session.restore_input(update=False)


def _undo_redo_presentation_restored(session, canonical, transaction):
    names = session.output_bone_names()
    if not names:
        return False
    return all(
        name in transaction.presented_basis
        and max(
            abs(
                canonical.pose.bones[name].matrix_basis[row][column]
                - transaction.presented_basis[name][row][column]
            )
            for row in range(4)
            for column in range(4)
        ) < 1.0e-6
        for name in names
    )


def resume_sessions_after_undo_redo(scene=None):
    scene = scene or bpy.context.scene
    rebuild_required = False
    for root_name, session in tuple(_SESSIONS.items()):
        root = bpy.data.objects.get(root_name)
        state = runtime_state(root) if root is not None else None
        canonical = canonical_armature(root, state) if state else None
        source_path = _resolve_live_source_path(root) if root else Path()
        same_source = (
            not source_path.is_file()
            and canonical is not None
            and session.definition_signature == _current_model_definition(root, canonical)
            if session.pmx_path == CURRENT_MODEL
            else source_path.is_file()
            and source_path.resolve() == Path(session.pmx_path).resolve()
            and session.bone_settings == bone_settings(canonical, session.input_bone_names)
        )
        if (
            not session.live
            or not state
            or not state.get("enabled")
            or canonical is None
            or state.get("session_id", "") != session.runtime_session_id
            or not same_source
        ):
            session.solver.close()
            _SESSIONS.pop(root_name, None)
            rebuild_required = True
            continue
        refresh_bindings(root)
        mapping = _bone_map(canonical, session.solver)
        if not any(item is not None for item in mapping):
            session.solver.close()
            _SESSIONS.pop(root_name, None)
            rebuild_required = True
            continue
        session.runtime_name = canonical.name
        session.canonical_name = canonical.name
        session.mapping = mapping
        session.scale = _infer_scale(mapping, session.solver)
        session.bone_indices.clear()
        for index, pose_bone in enumerate(mapping):
            if pose_bone is None:
                continue
            session.bone_indices[pose_bone.name] = index
            for alias in _pose_bone_name(pose_bone):
                session.bone_indices.setdefault(alias, index)
        transaction = session.undo_redo_transaction
        selected_names = (
            transaction.selected_names
            if transaction is not None
            else tuple(
                pose_bone.name
                for pose_bone in canonical.pose.bones
                if bone_selected(pose_bone)
            )
        )
        selected = tuple(
            canonical.pose.bones[name]
            for name in selected_names
            if name in canonical.pose.bones and name in session.input_basis
        )
        cleared_input = (
            transaction.input_basis
            if transaction is not None
            else session.input_basis
        )
        preserve_cleared_input = bool(selected) and all(
            _matrix_near_identity(matrix)
            for matrix in cleared_input.values()
        ) and (
            all(
                _matrix_near_identity(pose_bone.matrix_basis)
                for pose_bone in selected
            )
            or transaction is not None
            and _undo_redo_presentation_restored(
                session,
                canonical,
                transaction,
            )
        )
        if preserve_cleared_input:
            session.input_basis = {
                name: matrix.copy()
                for name, matrix in cleared_input.items()
            }
            for pose_bone in selected:
                pose_bone.matrix_basis = session.input_basis[pose_bone.name]
            canonical.update_tag(refresh={"OBJECT"})
        else:
            session.input_basis = {
                pose_bone.name: pose_bone.matrix_basis.copy()
                for pose_bone in canonical.pose.bones
            }
        session.undo_redo_transaction = None
        session.output_basis.clear()
        session.presented_basis.clear()
        session.input_signature = (
            _live_input_signature(canonical, scene, session.input_bone_names)
            if preserve_cleared_input
            else ()
        )
        session.solver_matrices.clear()
        session.desired_pose.clear()
        session.external_transforms.clear()
        session.last_vmd_frame = None
        session.pose_override = True
        session.solver.reset()
        session.solver.clear_external_transforms()
        session.suspended = False
        session.follow_action(canonical, edited=True)
        session.evaluate_live(scene, update=False)
    if rebuild_required:
        rebuild_enabled_sessions()


def rebuild_enabled_sessions():
    rebuilt = []
    for root in tuple(bpy.data.objects):
        if getattr(root, "mmd_type", "") != "ROOT":
            continue
        state = runtime_state(root)
        if not state or not state.get("enabled") or root.name in _SESSIONS:
            continue
        try:
            refresh_bindings(root)
            start_live(root)
        except Exception as error:
            print(f"MMD native live evaluator rebuild failed for {root.name}: {error}")
            continue
        rebuilt.append(root.name)
    return tuple(rebuilt)


def suspend_live(root):
    session = _SESSIONS.get(root.name) if root is not None else None
    if session is None or not session.live:
        return False
    session.suspended = True
    session.restore_input()
    return True


def resume_live(root):
    session = _SESSIONS.get(root.name) if root is not None else None
    if session is None or not session.live:
        return False
    session.suspended = False
    replay_live(root)
    return True


@persistent
def _frame_change_pre(scene, _depsgraph=None):
    if not scene_access_allowed():
        return
    stale = []
    for root_name, session in tuple(_SESSIONS.items()):
        root = bpy.data.objects.get(root_name)
        if root is None:
            stale.append(root_name)
            continue
        if session.live:
            session.make_way_for_motion()
            continue
        try:
            session.evaluate_to(scene)
        except Exception as error:
            print(f"MMD IK evaluator stopped for {root_name}: {error}")
            stale.append(root_name)
    for root_name in stale:
        session = _SESSIONS.pop(root_name, None)
        if session is not None:
            session.close()


def _action_edited(armature, depsgraph):
    """Whether the action was edited since the last look at it.

    Every frame change reports all actions as updated. An edit is what makes Blender
    copy the action for evaluation again, which drops the mark left on the copy."""
    action = _current_action(armature)
    if action is None or depsgraph is None:
        return depsgraph is None
    evaluated = action.evaluated_get(depsgraph)
    if not evaluated.is_evaluated:
        return depsgraph.id_type_updated("ACTION")
    if evaluated.get(ACTION_SEEN_KEY):
        return False
    evaluated[ACTION_SEEN_KEY] = True
    return True


@persistent
def _frame_change_post(scene, depsgraph=None):
    if not scene_access_allowed():
        return
    for root_name, session in tuple(_SESSIONS.items()):
        if not session.live or session.updating or session.suspended:
            continue
        try:
            canonical = bpy.data.objects.get(session.canonical_name)
            if canonical is not None:
                session.follow_action(canonical, _action_edited(canonical, depsgraph))
            session.evaluate_live(scene, fresh=True, replaced=True)
        except Exception as error:
            print(f"MMD native live evaluator stopped for {root_name}: {error}")
            _SESSIONS.pop(root_name, None)
            session.close()


@persistent
def _depsgraph_update_post(scene, depsgraph=None):
    if not scene_access_allowed():
        return
    stale = []
    for root_name, session in tuple(_SESSIONS.items()):
        if not session.live or session.updating or session.suspended:
            continue
        root = bpy.data.objects.get(root_name)
        canonical = bpy.data.objects.get(session.canonical_name)
        if root is None or canonical is None:
            stale.append(root_name)
            continue
        try:
            if session.bone_settings != bone_settings(canonical, session.input_bone_names):
                start_live(root, capture_live_input(root), update=False)
                continue
            edited = _action_edited(canonical, depsgraph)
            if edited:
                session.repair_current_action_keys(canonical, scene.frame_current)
            changed = session.follow_action(canonical, edited)
            signature = _live_input_signature(
                canonical,
                scene,
                session.input_bone_names,
            )
            if signature == session.input_signature and not changed:
                continue
            session.evaluate_live(scene, update=False)
        except Exception as error:
            print(f"MMD native live evaluator stopped for {root_name}: {error}")
            stale.append(root_name)
    for root_name in stale:
        session = _SESSIONS.pop(root_name, None)
        if session is not None:
            session.close()


def install_handler():
    if _frame_change_pre not in bpy.app.handlers.frame_change_pre:
        bpy.app.handlers.frame_change_pre.append(_frame_change_pre)
    if _depsgraph_update_post not in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.append(_depsgraph_update_post)
    if _frame_change_post not in bpy.app.handlers.frame_change_post:
        bpy.app.handlers.frame_change_post.append(_frame_change_post)


def uninstall_handler():
    if _frame_change_pre in bpy.app.handlers.frame_change_pre:
        bpy.app.handlers.frame_change_pre.remove(_frame_change_pre)
    if _depsgraph_update_post in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.remove(_depsgraph_update_post)
    if _frame_change_post in bpy.app.handlers.frame_change_post:
        bpy.app.handlers.frame_change_post.remove(_frame_change_post)
    for root_name in tuple(_SESSIONS):
        root = bpy.data.objects.get(root_name)
        if root is not None:
            stop(root)
        else:
            _SESSIONS.pop(root_name).close()
