"""The bone definition the solver works on: the source PMX, or the model as it is now.

The source PMX is exact, so it is used as long as the bones and IK settings in Blender
still are the ones it holds. Once they were changed the solver reads a PMX of the
current bones instead, written by mmd_tools without any mesh.
"""

import math
from pathlib import Path
import tempfile

import bpy

from .runtime import _import_mmd_module, mmd_model_api


_SOURCE_BONES = {}


def source_bones(path):
    path = Path(path)
    key = (str(path), path.stat().st_mtime_ns)
    bones = _SOURCE_BONES.get(key)
    if bones is None:
        bones = _SOURCE_BONES[key] = _read_bones(path)
    return bones


def _read_bones(path):
    from ..physics_preview.runtime import _read_pmx_physics

    bones = []
    _read_pmx_physics(path, bones)
    return bones


def export_bones(root, armature, scale, physics=True):
    """A PMX of the current bones, bone morphs and rigid bodies: its bytes and bones."""
    model = mmd_model_api()
    data = armature.data
    pose_position = data.pose_position
    with tempfile.TemporaryDirectory(prefix="mmd-native-live-") as directory:
        path = Path(directory) / "current_model.pmx"
        data.pose_position = "REST"
        try:
            _import_mmd_module("core.pmx.exporter").export(
                str(path),
                root=root,
                armature=armature,
                meshes=[],
                rigid_bodies=(
                    list(model.iterate_rigid_body_objects(root)) if physics else []
                ),
                joints=[],
                scale=scale,
                copy_textures_mode="NONE",
                fix_bone_order=False,
            )
        finally:
            data.pose_position = pose_position
            bpy.context.view_layer.update()
        return path.read_bytes(), _read_bones(path)


def _near(first, second, tolerance):
    return len(first) == len(second) and all(
        abs(a - b) <= tolerance for a, b in zip(first, second)
    )


def _same_bone(first, second, first_bones, second_bones):
    def name(bones, index):
        return bones[index]["name"] if 0 <= index < len(bones) else ""

    if (
        not _near(first["position"], second["position"], 2.0e-3)
        or name(first_bones, first["parent"]) != name(second_bones, second["parent"])
        or first["level"] != second["level"]
    ):
        return False
    append, other = first.get("append"), second.get("append")
    if (append is None) != (other is None):
        return False
    if append is not None and (
        append[2:] != other[2:]
        or name(first_bones, append[0]) != name(second_bones, other[0])
        or abs(append[1] - other[1]) > 1.0e-4
    ):
        return False
    if not _near(first.get("axis", ()), second.get("axis", ()), 2.0e-3):
        return False
    ik, other = first.get("ik"), second.get("ik")
    if (ik is None) != (other is None):
        return False
    if ik is None:
        return True
    return (
        name(first_bones, ik["target"]) == name(second_bones, other["target"])
        and ik["loops"] == other["loops"]
        and abs(ik["limit"] - other["limit"]) < 1.0e-4
        and len(ik["links"]) == len(other["links"])
        and all(
            name(first_bones, link) == name(second_bones, other_link)
            and _near(_limits(limits), _limits(other_limits), 2.0e-3)
            for (link, limits), (other_link, other_limits) in zip(ik["links"], other["links"])
        )
    )


def _limits(limits):
    """Six angles; a link without limits turns freely."""
    return (-math.pi,) * 3 + (math.pi,) * 3 if limits is None else limits


def is_source_definition(source, current, names):
    """Whether the bones named still are defined the way the source PMX has them."""
    by_name = {bone["name"]: bone for bone in reversed(source)}
    for bone in current:
        if bone["name"] not in names:
            continue
        original = by_name.get(bone["name"])
        if original is None or not _same_bone(original, bone, source, current):
            return False
    return True


def bone_settings(armature, names):
    """What defines the bones in Blender, cheap enough to look at on every update."""
    values = []
    for name in sorted(names):
        pose_bone = armature.pose.bones.get(name)
        if pose_bone is None:
            continue
        bone = pose_bone.bone
        values.append((
            name,
            bone.parent.name if bone.parent is not None else "",
            tuple(bone.head_local),
            tuple(bone.matrix_local.to_quaternion()),
            tuple(
                getattr(pose_bone, prefix + axis)
                for prefix in ("lock_ik_", "use_ik_limit_", "ik_min_", "ik_max_")
                for axis in "xyz"
            ),
            pose_bone.mmd_bone.ik_rotation_constraint,
            pose_bone.mmd_bone.transform_order,
            tuple(
                (constraint.name, constraint.subtarget, constraint.chain_count,
                 constraint.iterations, constraint.use_tail)
                if constraint.type == "IK"
                else (constraint.name, *(
                    getattr(constraint, prefix + axis)
                    for prefix in ("use_limit_", "min_", "max_")
                    for axis in "xyz"
                ))
                for constraint in pose_bone.constraints
                if constraint.type in {"IK", "LIMIT_ROTATION"}
            ),
        ))
    return tuple(values)
