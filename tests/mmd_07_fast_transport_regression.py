"""Fast display never writes the model armature, and its own playback reads each frame once.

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
assert session.fast_presenter is None and session.fast_transport is not None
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

# Own playback: every frame is evaluated by Blender once, then served from the cache.
transport = runtime.fast_transport_play(bpy.context)
assert transport.playing and transport.start == 1 and transport.end == 12
assert scene.frame_current == 1 and transport.cached_count == 1
generation = session.world.generation
frame_sets = []


def count_frame_change(_scene, _depsgraph=None):
    frame_sets.append(_scene.frame_current)


bpy.app.handlers.frame_change_post.append(count_frame_change)
captured.clear()
ticks = 0
while transport.playing:
    wall += DT
    assert runtime._timer_tick(wall) is not None
    ticks += 1
    assert ticks < 2000
assert transport.finished and round(transport.frame) == 12
assert scene.frame_current == 12
assert session.world.generation == generation, "playback must not reset the solver"
assert transport.cached_count == 12
first_pass = [frame for frame in frame_sets]
assert sorted(set(first_pass[:-1])) == list(range(2, 13)), first_pass
assert len(first_pass) == 12, first_pass  # frames 2..12 once, plus settling on the end frame

# The pose fed to the solver follows the motion, and whole frames equal Blender's evaluation.
index = [bone.name for bone in pose_bones].index(centre.name)
travelled = captured[-1][index, :3, 3] - captured[0][index, :3, 3]
assert float(np.linalg.norm(travelled)) > 0.05, travelled
scene.frame_set(7)
evaluated = pose_math.read_pose_matrices(pose_bones)
assert float(np.abs(transport.cache[7] - evaluated).max()) < 1.0e-6
assert unchanged(session.driver_indices)

# Second pass: no frame is evaluated again until the end is reached.
frame_sets.clear()
runtime.fast_transport_play(bpy.context)
assert scene.frame_current == 1
frame_sets.clear()
ticks = 0
while transport.playing:
    wall += DT
    assert runtime._timer_tick(wall) is not None
    ticks += 1
    assert ticks < 2000
assert frame_sets == [12], frame_sets

# Pause keeps the timeline on the shown frame without a solver reset.
runtime.fast_transport_play(bpy.context)
generation = session.world.generation
for _index in range(8):
    wall += DT
    runtime._timer_tick(wall)
runtime.fast_transport_pause()
assert not transport.playing
assert scene.frame_current == int(round(transport.frame))
for _index in range(5):
    wall += DT
    runtime._timer_tick(wall)
assert session.world.generation == generation, "pausing must not be taken for a timeline seek"

# Editing keys drops the cache.
centre.location = (0.5, 0.0, 0.0)
centre.keyframe_insert("location", frame=12)
bpy.context.view_layer.update()
assert transport.cached_count == 0

# Precaching fills the range without stepping physics.
runtime.set_runtime_suspended(True)
remaining = 1
while remaining:
    remaining = runtime.fast_transport_precache(bpy.context, budget_seconds=0.02)
runtime.set_runtime_suspended(False)
assert transport.cached_count == 12

bpy.app.handlers.frame_change_post.remove(count_frame_change)
runtime.stop_preview(root)
assert not any(obj.hide_viewport for obj in runtime._model_api().iterate_mesh_objects(root))
print("MMD_07_FAST_TRANSPORT_REGRESSION_OK", f"ticks={ticks}", f"drivers={len(session.driver_indices)}")
