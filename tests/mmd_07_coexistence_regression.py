"""MMD physics shares a model with other physics without errors or touching what it does not own.

Real asset: 鳴潮-達妮婭/Test/07.blend, opened by the test bootstrap.
"""

import sys
from pathlib import Path

import bpy
import numpy as np


REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

import mmd_station
from mmd_station.physics_preview import fast_presenter, pose_math, runtime


ROOT_NAME = "鸣潮_达妮娅1.2（blue ver）"
DT = 1.0 / 60.0

if not hasattr(bpy.types.Scene, "surface_proxy_creator"):
    mmd_station.register()

scene = bpy.context.scene
view_layer = bpy.context.view_layer
root = bpy.data.objects[ROOT_NAME]
armature = runtime._model_armature(root)
pose_bones = armature.pose.bones
settings = scene.surface_proxy_creator
settings.mmd_root = root
settings.preview_scope = "MODEL"
settings.preview_solver_target = "MMD"
settings.preview_display_mode = "BLENDER"
for obj in scene.objects:
    if getattr(obj, "mmd_type", "") == "ROOT":
        obj.spx_physics_preview_selected = obj == root
wall = [100.0]


def start():
    session = next(item for item in runtime.start_preview(bpy.context) if item.root == root)
    if bpy.app.timers.is_registered(runtime._timer_tick):
        bpy.app.timers.unregister(runtime._timer_tick)
    return session


def tick(count=1):
    for _index in range(count):
        wall[0] += DT
        assert runtime._timer_tick(wall[0]) is not None


def healthy(session):
    assert session.consecutive_tick_failures == 0, settings.preview_status
    assert session.auto_reset_count == 0, settings.preview_status
    assert np.isfinite(
        np.frombuffer(session.solver.transforms(), dtype=np.float32)
    ).all()


rigids = runtime._rigid_objects(root)
joints = runtime._joint_objects(root)
chest = [rigid for rigid in rigids if "胸" in rigid.name or "胸" in rigid.mmd_rigid.bone]
assert chest, "the asset has no chest rigid bodies"
chest_names = {rigid.name for rigid in chest}
chest_bones = sorted({rigid.mmd_rigid.bone for rigid in chest if rigid.mmd_rigid.bone in pose_bones})
dangling = [
    joint
    for joint in joints
    if any(
        target is not None and target.name in chest_names
        for target in (joint.rigid_body_constraint.object1, joint.rigid_body_constraint.object2)
    )
]
assert dangling

session = start()
tick(10)
healthy(session)
baseline_drivers = set(session.driver_names)
assert baseline_drivers & set(chest_bones)
runtime.stop_preview(root)

# The chest physics is removed; its joints are left pointing at nothing.
for rigid in chest:
    bpy.data.objects.remove(rigid, do_unlink=True)
view_layer.update()
session = start()
tick(10)
healthy(session)
assert len(session.rigids) == len(rigids) - len(chest)
assert len(session.joints) == len(joints) - len(dangling)
assert not set(session.driver_names) & set(chest_bones), "freed bones must not stay owned"
runtime.stop_preview(root)

for joint in dangling:
    bpy.data.objects.remove(joint, do_unlink=True)
view_layer.update()

# Another system drives the freed bones on every tick.
others = [pose_bones[name] for name in chest_bones]
for pose_bone in others:
    pose_bone.rotation_mode = "QUATERNION"
session = start()
owned_rows = session.driver_indices
other_rows = session.pose_layout.indices([pose_bone.name for pose_bone in others])
assert not set(other_rows.tolist()) & set(owned_rows.tolist())
for index in range(30):
    for pose_bone in others:
        pose_bone.rotation_quaternion = (1.0, 0.03 * np.sin(index * 0.4), 0.0, 0.0)
    view_layer.update()
    expected = pose_math.read_basis_raw(pose_bones)[other_rows].copy()
    tick()
    view_layer.update()
    assert (pose_math.read_basis_raw(pose_bones)[other_rows] == expected).all(), index
healthy(session)
runtime.stop_preview(root)

# Meshes simulated by Blender stay ordinary objects in both display modes.
meshes = [
    obj for obj in runtime._model_api().iterate_mesh_objects(root) if obj.visible_get()
]
simulated = sorted(meshes, key=lambda obj: len(obj.data.vertices))[:2]
simulated[0].modifiers.new("coexistence_cloth", "CLOTH")
simulated[1].modifiers.new("coexistence_soft_body", "SOFT_BODY")
view_layer.update()
session = start()
tick(10)
healthy(session)
proxy = session.presentation_proxy
proxied = {state.name for state in proxy.source_states} if proxy is not None else set()
for obj in simulated:
    assert obj.name not in proxied
    assert obj.name in view_layer.objects and obj.visible_get()
    assert len(obj.modifiers) == 2
runtime.stop_preview(root)
drawn = {obj.name for obj in fast_presenter.presentable_meshes(root, armature, view_layer)}
assert drawn and not drawn & {obj.name for obj in simulated}
print(
    "MMD_07_COEXISTENCE_REGRESSION_OK",
    f"freed_bones={len(chest_bones)}",
    f"dangling_joints={len(dangling)}",
    f"proxied={len(proxied)}",
)
