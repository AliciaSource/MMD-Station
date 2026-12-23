"""Fast display never writes the model armature, and follows Blender's own playback.

Real asset: 鳴潮-達妮婭/Test/07.blend, opened by the test bootstrap.  Background
mode has no GPU context, so the presenter is skipped and the pipeline is checked.
"""

import sys
from pathlib import Path

import bpy
import numpy as np


REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

import mmd_station
from mmd_station.physics_preview import pose_math, runtime


ROOT_NAME = "鸣潮_达妮娅1.2（blue ver）"
DT = 1.0 / 60.0

if not hasattr(bpy.types.Scene, "surface_proxy_creator"):
    mmd_station.register()

scene = bpy.context.scene
root = bpy.data.objects[ROOT_NAME]
armature = runtime._model_armature(root)
pose_bones = armature.pose.bones
settings = scene.surface_proxy_creator
settings.mmd_root = root
settings.preview_scope = "MODEL"
settings.preview_solver_target = "MMD"
settings.preview_display_mode = "FAST"
for obj in scene.objects:
    if getattr(obj, "mmd_type", "") == "ROOT":
        obj.spx_physics_preview_selected = obj == root

# A short motion on the centre bone.
scene.frame_start, scene.frame_end = 1, 12
scene.use_preview_range = False
centre = pose_bones.get("センター") or pose_bones[0]
scene.frame_set(1)
centre.location = (0.0, 0.0, 0.0)
centre.keyframe_insert("location", frame=1)
centre.location = (0.3, 0.0, 0.0)
centre.keyframe_insert("location", frame=12)
scene.frame_set(1)
bpy.context.view_layer.update()


def unchanged(rows=None):
    current = pose_math.read_basis_raw(pose_bones)
    if rows is None:
        return float(np.abs(current - authored).max()) < 1.0e-6
    return float(np.abs(current[rows] - authored[rows]).max()) < 1.0e-6


authored = pose_math.read_basis_raw(pose_bones).copy()
session = next(item for item in runtime.start_preview(bpy.context) if item.root == root)
if bpy.app.timers.is_registered(runtime._timer_tick):
    bpy.app.timers.unregister(runtime._timer_tick)
assert session.fast_display and not session.canonical_output
assert session.fast_presenter is None and session.fast_scene is not None
assert session.presentation_proxy is None
assert len(session.driver_indices) > 0

wall = 100.0
captured = []
original_submit = session._submit_pose_targets


def recording_submit(pose=None, **options):
    if pose is not None:
        captured.append(pose.copy())
    return original_submit(pose, **options)


session._submit_pose_targets = recording_submit

# Live input: physics runs, the armature is never written.
for _index in range(20):
    wall += DT
    assert runtime._timer_tick(wall) is not None
assert unchanged()
assert session.auto_reset_count == 0
transforms = np.frombuffer(session.solver.transforms(), dtype=np.float32).reshape(-1, 7)
assert np.isfinite(transforms).all()

# Blender plays 30 frames a second, the preview ticks 60 times.
scene.render.fps, scene.render.fps_base = 30, 1.0
playing = True
runtime._scene_is_playing = lambda _scene: playing
index = [bone.name for bone in pose_bones].index(centre.name)
wall += DT
runtime._timer_tick(wall)
generation = session.world.generation
captured.clear()
for frame in range(2, 13):
    scene.frame_set(frame)
    for _index in range(2):
        wall += DT
        assert runtime._timer_tick(wall) is not None
assert session.world.generation == generation, "playback must not reset the solver"
assert len(captured) == 22, len(captured)
places = np.array([pose[index, :3, 3] for pose in captured])
steps = np.linalg.norm(np.diff(places, axis=0), axis=1)
assert (steps > 1.0e-6).all(), steps
evaluated = pose_math.read_pose_matrices(pose_bones)
assert float(np.abs(captured[-1] - evaluated).max()) < 1.0e-5
assert unchanged(session.driver_indices)

# Around the end the physics starts again on the pose of the first frame.
scene.frame_set(1)
wall += DT
runtime._timer_tick(wall)
assert session.world.generation == generation + 1
assert float(np.abs(captured[-1] - pose_math.read_pose_matrices(pose_bones)).max()) < 1.0e-5
assert unchanged()
playing = False
for _index in range(5):
    wall += DT
    runtime._timer_tick(wall)
assert session.world.generation == generation + 1, "stopping must not be taken for a seek"
transforms = np.frombuffer(session.solver.transforms(), dtype=np.float32).reshape(-1, 7)
assert np.isfinite(transforms).all()

runtime.stop_preview(root)
assert not any(obj.hide_viewport for obj in runtime._model_api().iterate_mesh_objects(root))
print("MMD_07_FAST_DISPLAY_REGRESSION_OK", f"drivers={len(session.driver_indices)}")
