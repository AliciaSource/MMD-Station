"""The numpy pose math matches Blender's own bone evaluation and the legacy resolver."""

import math
import pathlib
import random
import sys

import bpy
import numpy as np
from mathutils import Euler, Matrix, Quaternion, Vector


PROJECT_ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from mmd_station.physics_preview import pose_math
from mmd_station.physics_preview.runtime import _bone_depth, _resolve_hierarchical_bone_targets


random.seed(20261203)
scene = bpy.context.scene
view_layer = bpy.context.view_layer
data = bpy.data.armatures.new("PoseMath")
armature = bpy.data.objects.new("PoseMath", data)
scene.collection.objects.link(armature)
armature.matrix_world = Matrix.LocRotScale((0.3, -0.2, 0.1), Euler((0.2, 0.1, -0.4)), (1.0, 1.0, 1.0))
view_layer.objects.active = armature
bpy.ops.object.mode_set(mode="EDIT")
names = []
for chain in range(6):
    parent = None
    for link in range(10):
        bone = data.edit_bones.new(f"c{chain}_{link}")
        head = Vector((chain * 0.4, random.uniform(-0.1, 0.1), link * 0.2))
        bone.head = head
        bone.tail = head + Vector((random.uniform(-0.1, 0.1), random.uniform(-0.1, 0.1), 0.18))
        bone.roll = random.uniform(-1.0, 1.0)
        bone.parent = parent
        parent = bone
        names.append(bone.name)
bpy.ops.object.mode_set(mode="OBJECT")
data.bones["c1_4"].use_inherit_rotation = False
data.bones["c2_5"].inherit_scale = "NONE"
data.bones["c3_3"].use_local_location = False
pose_bones = armature.pose.bones
for pose_bone in pose_bones:
    pose_bone.rotation_mode = "QUATERNION"
pose_bones["c4_2"].rotation_mode = "XYZ"


def randomise():
    for pose_bone in pose_bones:
        pose_bone.location = (random.uniform(-0.05, 0.05),) * 3
        rotation = Euler([random.uniform(-0.8, 0.8) for _ in range(3)])
        if pose_bone.rotation_mode == "QUATERNION":
            pose_bone.rotation_quaternion = rotation.to_quaternion()
        else:
            pose_bone.rotation_euler = rotation
        pose_bone.scale = [random.uniform(0.8, 1.2)] * 3
    view_layer.update()


def close(first, second, tolerance):
    return float(np.abs(np.asarray(first, dtype=np.float64) - np.asarray(second, dtype=np.float64)).max()) <= tolerance


randomise()
layout = pose_math.PoseLayout(armature)
assert layout.names == tuple(pose_bone.name for pose_bone in pose_bones)
assert [int(value) for value in layout.depth] == [_bone_depth(pose_bone) for pose_bone in pose_bones]
assert not layout.plain[layout.index["c1_4"]] and not layout.plain[layout.index["c2_5"]]
assert not layout.plain[layout.index["c3_3"]] and not layout.quaternion[layout.index["c4_2"]]

# Bulk reads equal the per-bone properties.
pose = pose_math.read_pose_matrices(pose_bones)
basis = pose_math.read_basis_matrices(pose_bones)
assert close(pose, [np.array(pose_bone.matrix) for pose_bone in pose_bones], 1.0e-6)
assert close(basis, [np.array(pose_bone.matrix_basis) for pose_bone in pose_bones], 1.0e-6)

# Authored FK without constraints equals Blender's evaluation.
members = np.ones(layout.count, dtype=bool)
rebuilt = pose_math.reconstruct_authored(
    layout, np.zeros_like(pose), basis, layout.levels(members), pose_bones
)
assert close(rebuilt, pose, 2.0e-5), float(np.abs(rebuilt - pose).max())

# Quaternion helpers round-trip.
quaternions = np.array([Quaternion((1, 0, 0), 0.0), Euler((0.3, -2.9, 1.2)).to_quaternion(),
                        Euler((3.1, 0.0, 0.0)).to_quaternion(), Euler((0.0, 3.1, 0.1)).to_quaternion()])
rotations = pose_math.quaternions_to_matrices(quaternions[:, [1, 2, 3, 0]])
assert close(rotations, [np.array(Quaternion(q).to_matrix()) for q in quaternions], 1.0e-6)
recovered = pose_math.matrices_to_quaternions(rotations)
assert close(pose_math.quaternions_to_matrices(recovered[:, [1, 2, 3, 0]]), rotations, 1.0e-6)

# Physics resolve equals the legacy per-bone resolver, including rotation-only drivers.
drivers = ["c0_3", "c0_4", "c0_7", "c1_4", "c1_5", "c2_5", "c2_6", "c3_3", "c4_2", "c4_3", "c5_0", "c5_9"]
modes = [1, 2, 2, 1, 2, 2, 1, 2, 1, 2, 1, 2]
driver_indices = layout.indices(drivers)
physics = np.empty((len(drivers), 4, 4), dtype=np.float64)
for slot, name in enumerate(drivers):
    matrix = pose_bones[name].matrix @ Matrix.LocRotScale(
        (random.uniform(-0.1, 0.1),) * 3, Euler([random.uniform(-1, 1) for _ in range(3)]), (1, 1, 1)
    )
    physics[slot] = np.array(Matrix.LocRotScale(matrix.translation, matrix.to_quaternion(), (1, 1, 1)))
resolver = pose_math.PhysicsResolve(layout, driver_indices, modes)
resolved = resolver.resolve(pose, physics)
ordered = sorted((pose_bones[layout.names[i]] for i in np.flatnonzero(resolver.members)), key=_bone_depth)
legacy = _resolve_hierarchical_bone_targets(
    armature,
    {pose_bone.name: pose_bone.matrix.copy() for pose_bone in ordered},
    {name: (mode, Matrix(physics[slot].tolist())) for slot, (name, mode) in enumerate(zip(drivers, modes))},
    ordered_bones=ordered,
)
for name, matrix in legacy.items():
    assert close(resolved[layout.index[name]], np.array(matrix), 2.0e-5), name
untouched = np.flatnonzero(~resolver.members)
assert (resolved[untouched] == pose[untouched]).all()

# Bulk write: owned bones reach the resolved pose, everything else keeps its exact values.
before = {
    pose_bone.name: (tuple(pose_bone.location), tuple(pose_bone.rotation_quaternion),
                     tuple(pose_bone.rotation_euler), tuple(pose_bone.scale))
    for pose_bone in pose_bones if pose_bone.name not in drivers
}
writer = pose_math.BulkPoseWriter(layout, driver_indices)
assert int(writer.bulk.sum()) == len(drivers) - 1  # one Euler bone takes the per-bone path
channels = writer.capture_channels(pose_bones)
start_basis = {index: pose_bones[index].matrix_basis.copy() for index in map(int, driver_indices)}
writer.write_basis(armature, resolver.driver_basis(resolved, pose_bones))
view_layer.update()
after = pose_math.read_pose_matrices(pose_bones)
assert close(after[resolver.members], resolved[resolver.members], 5.0e-5), float(
    np.abs(after[resolver.members] - resolved[resolver.members]).max()
)
for pose_bone in pose_bones:
    if pose_bone.name not in drivers:
        assert before[pose_bone.name] == (
            tuple(pose_bone.location), tuple(pose_bone.rotation_quaternion),
            tuple(pose_bone.rotation_euler), tuple(pose_bone.scale),
        ), pose_bone.name

# The fast presenter's whole-skeleton resolve equals what Blender evaluates after the write.
fast = pose_math.PhysicsResolve(
    layout, driver_indices, modes, members=layout.descendants(driver_indices)
).resolve(pose, physics)
inheriting = np.ones(layout.count, dtype=bool)
for name in ("c1_4", "c2_5", "c3_3"):
    # Bones that do not fully inherit their parent are not MMD semantics.
    inheriting &= ~layout.descendants(layout.indices([name]))
inheriting[driver_indices] = True
assert close(fast[inheriting], after[inheriting], 5.0e-5), float(
    np.abs(fast[inheriting] - after[inheriting]).max()
)

# Captured channels come back exactly.
writer.restore_channels(armature, channels, lambda index: start_basis[index])
view_layer.update()
assert close(pose_math.read_pose_matrices(pose_bones), pose, 1.0e-6)
restored = writer.capture_channels(pose_bones)
quaternion_rows = layout.quaternion
for kept, original, width in zip(restored, channels, (3, 4, 3)):
    assert (kept.reshape(-1, width)[quaternion_rows] == original.reshape(-1, width)[quaternion_rows]).all()

# Descendant closure used by the fast presenter.
below = layout.descendants(layout.indices(["c0_7"]))
assert sorted(layout.names[i] for i in np.flatnonzero(below)) == ["c0_7", "c0_8", "c0_9"]
print("POSE_MATH_REGRESSION_OK", layout.count, len(drivers))
