"""Source IK and Bone Morph values kept bit for bit through a PMX export.

mmd_tools writes IK settings and Bone Morph offsets through Blender's float
conversion, so an untouched model comes back a rounding step away from its
source PMX. After the export those values are put back from the source file,
field by field, but only where the exported value still equals the source within
that rounding. Whatever was changed in Blender (a bone turned or moved in a Bone
Morph, an offset added or removed, an IK limit, loop count or unit angle) is
written as Blender has it.
"""

import copy
import math
from pathlib import Path

from .runtime import _import_mmd_module

# Rounding left by mmd_tools' conversion (float32 storage, the 0.08 / 12.5 scale
# round trip, the axis swap); far below any deliberate edit.
LOCATION_TOLERANCE = 1e-4  # PMX units
ANGLE_TOLERANCE = 1e-4  # radians


def _bone_name(bones, index):
    if index is None or not 0 <= index < len(bones):
        return None
    return bones[index].name


def _same_location(a, b):
    return all(abs(x - y) <= LOCATION_TOLERANCE for x, y in zip(a, b))


def _same_rotation(a, b):
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(x * x for x in b))
    if na == 0.0 or nb == 0.0:
        return na == nb
    a = [x / na for x in a]
    b = [x / nb for x in b]
    # q and -q are the same rotation; for small angles |qa - qb| is half the angle.
    difference = min(
        math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b))),
        math.sqrt(sum((x + y) ** 2 for x, y in zip(a, b))),
    )
    return 2.0 * difference <= ANGLE_TOLERANCE


def _same_limit(a, b):
    if a is None or b is None:
        return a is None and b is None
    return all(abs(x - y) <= ANGLE_TOLERANCE for x, y in zip(a, b))


def restore_source_ik_and_bone_morphs(exported_path, source_path):
    exported_path = Path(exported_path)
    source_path = Path(source_path)
    if not exported_path.is_file() or not source_path.is_file():
        return False
    pmx = _import_mmd_module("core.pmx")
    exported = pmx.load(str(exported_path))
    source = pmx.load(str(source_path))
    exported_bones = exported.bones
    source_bones = source.bones
    source_ik = {bone.name: bone for bone in source_bones if bone.isIK}
    for bone in exported_bones:
        source_bone = source_ik.get(bone.name)
        if source_bone is None or not bone.isIK:
            continue
        if abs(bone.rotationConstraint - source_bone.rotationConstraint) <= ANGLE_TOLERANCE:
            bone.rotationConstraint = source_bone.rotationConstraint
        same_chain = _bone_name(exported_bones, bone.target) == _bone_name(source_bones, source_bone.target)
        same_chain = same_chain and [_bone_name(exported_bones, link.target) for link in bone.ik_links] == [
            _bone_name(source_bones, link.target) for link in source_bone.ik_links
        ]
        if not same_chain:
            continue
        for link, source_link in zip(bone.ik_links, source_bone.ik_links):
            if _same_limit(link.minimumAngle, source_link.minimumAngle):
                link.minimumAngle = copy.copy(source_link.minimumAngle)
            if _same_limit(link.maximumAngle, source_link.maximumAngle):
                link.maximumAngle = copy.copy(source_link.maximumAngle)

    source_morphs = {
        morph.name: morph for morph in source.morphs if isinstance(morph, pmx.BoneMorph)
    }
    for morph in exported.morphs:
        source_morph = source_morphs.get(morph.name)
        if not isinstance(morph, pmx.BoneMorph) or source_morph is None:
            continue
        # Offsets pair up by bone name, in order; the exported offsets decide
        # which bones the morph has and in what order.
        source_offsets = {}
        for source_offset in source_morph.offsets:
            name = _bone_name(source_bones, source_offset.index)
            source_offsets.setdefault(name, []).append(source_offset)
        for offset in morph.offsets:
            candidates = source_offsets.get(_bone_name(exported_bones, offset.index))
            if not candidates:
                continue
            source_offset = candidates.pop(0)
            if _same_location(offset.location_offset, source_offset.location_offset):
                offset.location_offset = source_offset.location_offset
            if _same_rotation(offset.rotation_offset, source_offset.rotation_offset):
                offset.rotation_offset = source_offset.rotation_offset

    add_uv_count = max((len(vertex.additional_uvs) for vertex in exported.vertices), default=0)
    pmx.save(str(exported_path), exported, add_uv_count=add_uv_count)
    return True
