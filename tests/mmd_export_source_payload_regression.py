"""Source IK and Bone Morph payload on export: self-contained regression.

A generated PMX with a leg IK chain and two Bone Morphs is imported, marked with
its source PMX and exported through the mmd_tools operator, so MMD Station's
export hook runs. Untouched, the IK and Bone Morph values come back bit for bit
the source's. After edits in Blender (a turned wrist, an added offset, a halved
IK loop count) the edited values are exported as Blender has them, and every
value that was not edited is still the source's, bit for bit.
The runtime shadow, which serves later exports in a session from the first full
export, falls back to a full export after an IK constraint edit, so the next
export carries the new loop count and angle limit.
"""

import math
import os
import struct
import sys
from pathlib import Path

import bpy
from mathutils import Quaternion


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

import mmd_station
from mmd_station import mmd_shadow
from mmd_station.mmd_export_profile import last_export_profile
from mmd_tools.core import pmx


if not hasattr(bpy.types.Scene, "surface_proxy_creator"):
    mmd_station.register()

SOURCE_KEY = "spx_mmd_ik_source_pmx"
folder = Path(os.environ["TEMP"]) / "export-source-payload"
folder.mkdir(parents=True, exist_ok=True)
source_path = folder / "source.pmx"


def about(axis, degrees):
    length = math.sqrt(sum(value * value for value in axis))
    s = math.sin(math.radians(degrees) / 2.0)
    return [axis[0] / length * s, axis[1] / length * s, axis[2] / length * s, math.cos(math.radians(degrees) / 2.0)]


def write_source():
    model = pmx.Model()
    model.name = model.name_e = "payload"
    bones = [
        ("センター", (0.0, 8.0, 0.0), -1),
        ("左足", (1.0, 10.0, 0.0), 0),
        ("左ひざ", (1.0, 5.5, 0.2), 1),
        ("左足首", (1.0, 1.0, 0.0), 2),
        ("左足ＩＫ", (1.0, 1.0, 0.0), 0),
        ("左腕", (2.0, 14.0, 0.0), 0),
        ("左手首", (5.0, 13.0, 0.3), 5),
    ]
    for name, location, parent in bones:
        bone = pmx.Bone()
        bone.name = bone.name_e = name
        bone.location = list(location)
        bone.parent = parent
        bone.isMovable = name in {"センター", "左足ＩＫ"}
        model.bones.append(bone)
    ik = model.bones[4]
    ik.isIK = True
    ik.target = 3
    ik.loopCount = 40
    ik.rotationConstraint = 2.0
    knee = pmx.IKLink()
    knee.target = 2
    knee.minimumAngle = [-3.1415927, 0.0, 0.0]
    knee.maximumAngle = [-0.0087266, 0.0, 0.0]
    thigh = pmx.IKLink()
    thigh.target = 1
    ik.ik_links = [knee, thigh]

    for co in ((0.0, 8.0, 0.0), (1.0, 8.0, 0.0), (0.0, 9.0, 0.0)):
        vertex = pmx.Vertex()
        vertex.co = list(co)
        vertex.normal = [0.0, 0.0, -1.0]
        vertex.weight = pmx.BoneWeight()
        vertex.weight.bones = [0]
        vertex.weight.weights = [1.0]
        model.vertices.append(vertex)
    model.faces.append((0, 1, 2))
    material = pmx.Material()
    material.name = material.name_e = "mat"
    material.diffuse = [1.0, 1.0, 1.0, 1.0]
    material.specular = [0.0, 0.0, 0.0]
    material.shininess = 5.0
    material.ambient = [0.5, 0.5, 0.5]
    material.edge_color = [0.0, 0.0, 0.0, 1.0]
    material.vertex_count = 3
    model.materials.append(material)

    def offset(index, location, rotation):
        result = pmx.BoneMorphOffset()
        result.index = index
        result.location_offset = list(location)
        result.rotation_offset = list(rotation)
        return result

    bend = pmx.BoneMorph(name="曲げ", name_e="bend", category=pmx.Morph.CATEGORY_OHTER)
    bend.offsets = [
        offset(5, (0.0, 0.0, 0.0), about((0.3, 0.5, 0.8), 37.0)),
        offset(6, (0.123, -0.456, 0.789), about((1.0, 0.2, 0.0), 23.0)),
    ]
    shift = pmx.BoneMorph(name="移動", name_e="shift", category=pmx.Morph.CATEGORY_OHTER)
    shift.offsets = [offset(0, (0.37, 1.13, -0.71), (0.0, 0.0, 0.0, 1.0))]
    model.morphs = [bend, shift]
    pmx.save(str(source_path), model, add_uv_count=0)


def bits(values):
    return struct.pack(f"<{len(values)}f", *values).hex()


def snapshot(path):
    model = pmx.load(str(path))
    bones = model.bones
    ik = {}
    for bone in bones:
        if bone.isIK:
            ik[bone.name] = {
                "target": bones[bone.target].name,
                "loop_count": bone.loopCount,
                "rotation_constraint": bits([bone.rotationConstraint]),
                "links": [
                    (
                        bones[link.target].name,
                        None if link.minimumAngle is None else bits(link.minimumAngle),
                        None if link.maximumAngle is None else bits(link.maximumAngle),
                    )
                    for link in bone.ik_links
                ],
            }
    morphs = {}
    for morph in model.morphs:
        if isinstance(morph, pmx.BoneMorph):
            morphs[morph.name] = [
                (bones[o.index].name, bits(o.location_offset), bits(o.rotation_offset)) for o in morph.offsets
            ]
    return {"ik": ik, "morphs": morphs}


def export(root, path, hook=True, keep_shadow=False):
    # The payload checks run on full mmd_tools exports; the shadow section at the
    # end keeps the shadow between its exports.
    if not keep_shadow:
        mmd_shadow.clear_runtime_shadows()
    source = root.get(SOURCE_KEY)
    if not hook:
        del root[SOURCE_KEY]
    for obj in bpy.context.selected_objects:
        obj.select_set(False)
    root.select_set(True)
    bpy.context.view_layer.objects.active = root
    result = bpy.ops.mmd_tools.export_pmx(
        filepath=str(path),
        scale=12.5,
        copy_textures_mode="NONE",
        fix_bone_order=False,
        sort_materials=False,
        sort_vertices="NONE",
    )
    if not hook:
        root[SOURCE_KEY] = source
    assert result == {"FINISHED"} and path.exists(), result
    return snapshot(path)


write_source()
bpy.ops.mmd_tools.import_model(
    filepath=str(source_path),
    types={"MESH", "ARMATURE", "MORPHS"},
    scale=0.08,
    clean_model=False,
    remove_doubles=False,
    fix_bone_order=False,
    rename_bones=False,
)
root = next(obj for obj in bpy.context.scene.objects if getattr(obj, "mmd_type", "") == "ROOT")
root[SOURCE_KEY] = str(source_path)
source = snapshot(source_path)

# Untouched: the hook gives back the source's bits, which the plain export does not.
untouched = export(root, folder / "untouched.pmx")
assert root.get("spx_mmd_ik_payload_restored") is True
assert untouched == source, (untouched, source)
plain = export(root, folder / "untouched_plain.pmx", hook=False)
assert plain != source, "the plain export matched the source bit for bit; the case proves nothing"

# Edits in Blender: the wrist turns 20 degrees more, the shift morph gets an arm
# offset, the leg IK runs half the loops.
mmd_root = root.mmd_root
wrist = next(data for data in mmd_root.bone_morphs["曲げ"].data if data.bone == "左手首")
wrist.rotation = Quaternion((0.0, 0.0, 1.0), math.radians(20.0)) @ Quaternion(wrist.rotation)
added = mmd_root.bone_morphs["移動"].data.add()
added.bone = "左腕"
added.location = (0.01, 0.02, 0.0)
armature = next(obj for obj in root.children_recursive if obj.type == "ARMATURE")
ik_constraints = [
    constraint
    for pose_bone in armature.pose.bones
    for constraint in pose_bone.constraints
    if constraint.type == "IK" and constraint.subtarget == "左足ＩＫ"
]
assert len(ik_constraints) == 1, ik_constraints
ik_constraints[0].iterations //= 2

edited = export(root, folder / "edited.pmx")
edited_plain = export(root, folder / "edited_plain.pmx", hook=False)

bend, bend_source = edited["morphs"]["曲げ"], source["morphs"]["曲げ"]
assert bend[0] == bend_source[0], "the untouched arm offset is not the source's"
assert bend[1][0] == "左手首"
assert bend[1][1] == bend_source[1][1], "the wrist's untouched location is not the source's"
assert bend[1][2] != bend_source[1][2], "the turned wrist was overwritten by the source"
assert bend[1][2] == edited_plain["morphs"]["曲げ"][1][2], "the turned wrist is not Blender's value"
shift = edited["morphs"]["移動"]
assert shift[0] == source["morphs"]["移動"][0], "the untouched centre offset is not the source's"
assert len(shift) == 2 and shift[1] == edited_plain["morphs"]["移動"][1], "the added offset was dropped"

leg, leg_source = edited["ik"]["左足ＩＫ"], source["ik"]["左足ＩＫ"]
assert leg["loop_count"] == leg_source["loop_count"] // 2, (leg["loop_count"], leg_source["loop_count"])
assert leg["target"] == leg_source["target"]
assert leg["rotation_constraint"] == leg_source["rotation_constraint"]
assert leg["links"] == leg_source["links"], "untouched IK limits are not the source's"

# Runtime shadow: the first export in a session captures the model and an
# unchanged model is served from it; after an IK constraint edit (a halved loop
# count, a moved knee limit) the next export is a full one with the new values.
mmd_shadow.clear_runtime_shadows()
captured = export(root, folder / "shadow_full.pmx", keep_shadow=True)
assert not last_export_profile().get("fast", False)
served = export(root, folder / "shadow_fast.pmx", keep_shadow=True)
assert last_export_profile().get("fast") is True, "an unchanged model was not served from the shadow"
assert served == captured
ik_constraints[0].iterations //= 2
knee = armature.pose.bones["左ひざ"]
limit = next(c for c in knee.constraints if c.type == "LIMIT_ROTATION" and not c.mute)
axis = next(a for a in "xyz" if getattr(limit, "use_limit_" + a))
setattr(limit, "min_" + axis, getattr(limit, "min_" + axis) + 0.1)
bpy.context.view_layer.update()
changed = export(root, folder / "shadow_changed.pmx", keep_shadow=True)
assert not last_export_profile().get("fast", False), "the shadow served an export after an IK constraint edit"
leg_before, leg_after = captured["ik"]["左足ＩＫ"], changed["ik"]["左足ＩＫ"]
assert leg_after["loop_count"] == leg_before["loop_count"] // 2, (leg_after["loop_count"], leg_before["loop_count"])
assert leg_after["links"][0] != leg_before["links"][0], "the moved knee limit did not reach the export"
assert leg_after["links"][1] == leg_before["links"][1]
mmd_shadow.clear_runtime_shadows()

print("MMD_EXPORT_SOURCE_PAYLOAD_OK", "plain_rounding", sum(
    1 for name in source["morphs"] for a, b in zip(plain["morphs"][name], source["morphs"][name]) if a != b
))
