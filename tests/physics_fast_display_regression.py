"""The fast display: what it changes in the scene, and how it moves while Blender plays.
Also what a file saved while a preview runs holds with either display.

* While it runs, the meshes it draws are hidden and the Bone Morph drivers of mmd_tools
  are muted; a morph that moves gets its drivers back. Stopping, saving, undoing to a
  step made in between and opening another file leave none of it behind.
* Blender plays at the frame rate of the scene; the pose handed to the solver goes the
  way between two frames in even steps, at most one frame behind, and ends on the frame.
* Back at the start of the range the physics starts again there, on the pose of that
  frame and not on the one the preview was started on.
* Shape keys: value, F-curve and driver give the positions Blender evaluates.

On a generated chain; no GPU and no window needed.
"""

import os
import sys
from pathlib import Path

import bpy
import numpy as np


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "tests"))

import mmd_station
from mmd_station.blender_compat import action_fcurves
from mmd_station.physics_preview import fast_playback, fast_presenter, fast_scene, pose_math, runtime
from tools.mmd_fixture import write_chain_pmx


if not hasattr(bpy.types.Scene, "surface_proxy_creator"):
    mmd_station.register()

folder = Path(os.environ["TEMP"]) / "fast-display-model"
folder.mkdir(parents=True, exist_ok=True)
pmx_path = folder / "chain.pmx"
write_chain_pmx(
    pmx_path,
    bones=[
        {"name": "センター", "position": (0.0, 10.0, 0.0)},
        {"name": "腕", "position": (0.0, 12.0, 0.0), "parent": 0},
        {"name": "鎖1", "position": (0.0, 11.0, 0.0), "parent": 1},
        {"name": "先", "position": (0.0, 10.0, 0.0), "parent": 2},
    ],
    rigids=[
        {"name": "腕", "bone": 1, "position": (0.0, 12.0, 0.0), "mode": 0, "mask": 0},
        {"name": "鎖1", "bone": 2, "position": (0.0, 10.5, 0.0), "mode": 1, "mask": 0, "shape": 1},
    ],
    joints=[{"name": "腕-鎖1", "rigid_a": 0, "rigid_b": 1, "position": (0.0, 11.0, 0.0)}],
)
bpy.ops.mmd_tools.import_model(
    filepath=str(pmx_path), types={"MESH", "ARMATURE", "PHYSICS"}, scale=0.08,
    clean_model=False, remove_doubles=False, fix_bone_order=False, rename_bones=False,
)
scene = bpy.context.scene
root = next(obj for obj in scene.objects if getattr(obj, "mmd_type", "") == "ROOT")
armature = next(obj for obj in root.children_recursive if obj.type == "ARMATURE")
mesh = next(
    obj for obj in root.children_recursive
    if obj.type == "MESH" and any(modifier.type == "ARMATURE" for modifier in obj.modifiers)
)
ROOT, ARMATURE, MESH = root.name, armature.name, mesh.name

# Shape keys: one with a curve, one driven by the value of another object's key.
mesh.shape_key_add(name="Basis", from_mix=False)
for index, name in enumerate(("静止", "動く", '合成"1"')):
    key = mesh.shape_key_add(name=name, from_mix=False)
    key.data[index].co.z += 0.5 + index
mesh.data.shape_keys.key_blocks["静止"].value = 0.25
moving = mesh.data.shape_keys.key_blocks["動く"]
moving.value = 0.0
moving.keyframe_insert("value", frame=1)
moving.value = 0.9
moving.keyframe_insert("value", frame=11)
curve = mesh.data.shape_keys.key_blocks['合成"1"'].driver_add("value")
curve.driver.type = "SCRIPTED"
variable = curve.driver.variables.new()
variable.name = "a"
variable.targets[0].id = mesh
variable.targets[0].data_path = 'data.shape_keys.key_blocks["静止"].value'
curve.driver.expression = "a * 2 - 0.1"

# The binding of a Bone Morph, as mmd_tools makes it.
constraint = armature.pose.bones["腕"].constraints.new("TRANSFORM")
constraint.name = "mmd_bind_test"
constraint.target = root
constraint.use_motion_extrapolate = False
constraint.map_from = constraint.map_to = "LOCATION"
constraint.target_space = constraint.owner_space = "LOCAL"
constraint.mix_mode = "ADD"
for axis in "xyz":
    binding = armature.driver_add(f'pose.bones["腕"].constraints["mmd_bind_test"].to_min_{axis}')
    binding.driver.type = "SCRIPTED"
    variable = binding.driver.variables.new()
    variable.name = "v"
    variable.targets[0].id = mesh
    variable.targets[0].data_path = 'data.shape_keys.key_blocks["静止"].value'
    binding.driver.expression = "v * 0.4" if axis == "x" else "v * 0"

center = armature.pose.bones["センター"]
for frame, value in ((1, 0.0), (11, 1.0)):
    center.location = (value, 0.0, 0.0)
    center.keyframe_insert("location", frame=frame)
for curve in action_fcurves(armature.animation_data.action, armature.animation_data):
    for key in curve.keyframe_points:
        key.interpolation = "LINEAR"
scene.frame_start, scene.frame_end = 1, 11
scene.render.fps, scene.render.fps_base = 30, 1.0
scene.frame_set(1)

settings = scene.surface_proxy_creator
settings.mmd_root = root
settings.preview_scope = "MODEL"
settings.preview_display_mode = "FAST"
settings.preview_solver_target = "MMD"
settings.preview_frequency = 60
root.spx_physics_preview_selected = True


def muted(obj=None):
    return [driver.mute for driver in (obj or bpy.data.objects[ARMATURE]).animation_data.drivers]


def assert_clean():
    model = bpy.data.objects[ARMATURE]
    assert not any(muted()) and fast_scene.MUTED_KEY not in model, muted()
    drawn = bpy.data.objects[MESH]
    assert not drawn.hide_viewport and fast_scene.HIDDEN_KEY not in drawn


def assert_applied():
    model = bpy.data.objects[ARMATURE]
    assert fast_scene.MUTED_KEY in model
    assert bpy.data.objects[MESH].hide_viewport


def start():
    session = runtime.start_preview(bpy.context)[0]
    if bpy.app.timers.is_registered(runtime._timer_tick):
        bpy.app.timers.unregister(runtime._timer_tick)
    return session


def arm_x():
    evaluated = bpy.data.objects[ARMATURE].evaluated_get(bpy.context.evaluated_depsgraph_get())
    return evaluated.pose.bones["腕"].head.copy()


# --- shape keys ---
keys = fast_presenter._ShapeKeys(mesh)
for frame in (1, 4, 11):
    scene.frame_set(frame)
    evaluated = mesh.evaluated_get(bpy.context.evaluated_depsgraph_get()).data.shape_keys
    assert keys.read(scene.frame_current_final) and not keys.read(scene.frame_current_final)
    shown = {block.name: block.value for block in evaluated.key_blocks}
    for index, block in enumerate(evaluated.key_blocks):
        if index:
            assert abs(keys.values[index] - block.value) < 1.0e-6, (frame, block.name, shown, keys.values)
    expected = np.array([point.co for point in mesh.data.shape_keys.key_blocks["Basis"].data])
    for index, name in enumerate(("静止", "動く", '合成"1"')):
        expected[index, 2] += (0.5 + index) * shown[name]
    assert np.abs(keys.positions() - expected).max() < 1.0e-6
scene.frame_set(1)

# --- scene changes, the morph in the middle of a run ---
authored = {bone.name: bone.matrix_basis.copy() for bone in armature.pose.bones}
start()
assert_applied()
assert all(muted())
assert not fast_scene._ACTIVE[0].follow_morphs()
before = arm_x()
mesh.data.shape_keys.key_blocks["静止"].value = 0.75
bpy.context.view_layer.update()
moved = arm_x()
assert (moved - before).length > 0.1, (before, moved)
assert not all(muted())
runtime.stop_preview()
assert_clean()
bpy.context.view_layer.update()
assert (arm_x() - moved).length < 1.0e-6
assert all(
    (armature.pose.bones[name].matrix_basis - matrix).row[0].length < 1.0e-6
    for name, matrix in authored.items()
)
mesh.data.shape_keys.key_blocks["静止"].value = 0.25
bpy.context.view_layer.update()

# --- playback ---
clock = fast_playback.PlaybackClock()
steps = [clock.advance(1.0 / 30.0 if tick % 2 == 0 else 0.0, 1.0 / 60.0, 1.0 / 30.0) for tick in range(8)]
assert np.allclose(steps, 1.0 / 60.0) and clock.behind < 1.0e-9
# A tick that comes late never leaves the display more than a frame behind.
assert abs(clock.advance(0.1, 0.01, 1.0 / 30.0) - (0.1 - 1.0 / 30.0)) < 1.0e-9
assert abs(clock.stop() - 1.0 / 30.0) < 1.0e-9 and not clock.active

session = start()
index = [bone.name for bone in armature.pose.bones].index("センター")
along = armature.data.bones["センター"].matrix_local.to_3x3().col[0]
submitted = []
original_submit = session._submit_pose_targets


def recording_submit(pose=None, **options):
    if pose is not None:
        submitted.append(float(pose[index, :3, 3] @ np.array(along)))
    return original_submit(pose, **options)


session._submit_pose_targets = recording_submit
wall = 100.0


def tick():
    global wall
    wall += 1.0 / 60.0
    runtime._timer_tick(wall)


def shown_on(frame):
    scene.frame_set(frame)
    return float(pose_math.read_pose_matrices(armature.pose.bones)[index, :3, 3] @ np.array(along))


places = {frame: shown_on(frame) for frame in (1, 11)}
scene.frame_set(1)
for _index in range(4):
    tick()
playing = True
original_playing = runtime._scene_is_playing
runtime._scene_is_playing = lambda _scene: playing
generation = session.world.generation
tick()
submitted.clear()
for frame in range(2, 12):
    scene.frame_set(frame)
    tick()
    tick()
assert session.world.generation == generation
steps = np.diff(submitted)
assert len(submitted) == 20, len(submitted)
assert (steps > 0.0).all(), steps
assert np.abs(steps[1::2] - steps[:-1:2]).max() < np.abs(steps).max() * 0.35, steps
assert abs(submitted[-1] - places[11]) < 1.0e-5, (submitted[-1], places)

# Around the end: physics starts again, on the first frame of the motion.
center = armature.pose.bones["センター"]
submitted.clear()
scene.frame_set(1)
tick()
assert session.world.generation == generation + 1
assert session.world.playback.behind < 1.0e-9
assert abs(submitted[-1] - places[1]) < 1.0e-5
for frame in (2, 3):
    scene.frame_set(frame)
    tick()
playing = False
tick()
tick()
assert session.world.generation == generation + 1, "stopping is no seek"
assert not session.world.playback.active and session.playback_poses is None
# Scrubbing while stopped shows the frame gone to.
scene.frame_set(8)
expected = armature.pose.bones["センター"].matrix_basis.copy()
tick()
assert session.world.generation == generation + 2
assert (armature.pose.bones["センター"].matrix_basis - expected).row[0].length < 1.0e-6
runtime._scene_is_playing = original_playing
transforms = np.frombuffer(session.solver.transforms(), dtype=np.float32)
assert np.isfinite(transforms).all()

# --- saving while it runs ---
assert_applied()
blend = folder / "running.blend"
bpy.ops.wm.save_as_mainfile(filepath=str(blend), copy=True, check_existing=False)
assert_applied()
with bpy.data.libraries.load(str(blend)) as (_source, target):
    target.objects = [ARMATURE, MESH]
saved_armature, saved_mesh = target.objects
assert not any(muted(saved_armature)) and fast_scene.MUTED_KEY not in saved_armature
assert not saved_mesh.hide_viewport and fast_scene.HIDDEN_KEY not in saved_mesh
bpy.data.objects.remove(saved_mesh)
bpy.data.objects.remove(saved_armature)

# --- undo steps made while it ran ---
bpy.ops.ed.undo_push(message="while running")
runtime.stop_preview()
assert_clean()
bpy.ops.ed.undo_push(message="stopped")
assert bpy.ops.ed.undo() == {"FINISHED"}
assert_clean()

# --- saving with the default display, which writes its results into the armature ---
armature, root = bpy.data.objects[ARMATURE], bpy.data.objects[ROOT]
default_blend = folder / "running-default.blend"
settings = bpy.context.scene.surface_proxy_creator
settings.mmd_root = root
settings.preview_display_mode = "BLENDER"
session = start()
chain = armature.pose.bones["鎖1"]
armature.pose.bones["腕"].rotation_mode = "QUATERNION"
armature.pose.bones["腕"].rotation_quaternion = (0.9, 0.0, 0.0, 0.4359)
bpy.context.view_layer.update()
for _index in range(20):
    tick()
solved = chain.matrix_basis.copy()
posed = armature.pose.bones["腕"].matrix_basis.copy()
assert not np.allclose(solved, np.eye(4), atol=1.0e-3), solved
generation = session.world.generation
bpy.ops.wm.save_as_mainfile(filepath=str(default_blend), copy=True, check_existing=False)
assert np.allclose(armature.pose.bones["鎖1"].matrix_basis, solved, atol=1.0e-6)
tick()
assert session.world.generation == generation and not session.auto_reset_count
with bpy.data.libraries.load(str(default_blend)) as (_source, target):
    target.objects = [ARMATURE]
saved_armature = target.objects[0]
assert np.allclose(saved_armature.pose.bones["鎖1"].matrix_basis, np.eye(4), atol=1.0e-6)
assert np.allclose(saved_armature.pose.bones["腕"].matrix_basis, posed, atol=1.0e-6)
bpy.data.objects.remove(saved_armature)
runtime.stop_preview()
settings.preview_display_mode = "FAST"

# --- opening a file while it runs ---
armature, root = bpy.data.objects[ARMATURE], bpy.data.objects[ROOT]
bpy.context.scene.surface_proxy_creator.mmd_root = root
start()
assert_applied()
bpy.ops.wm.open_mainfile(filepath=str(blend))
assert not runtime._ACTIVE_SESSIONS and not runtime._ACTIVE_WORLDS and not fast_scene._ACTIVE
assert_clean()
settings = bpy.context.scene.surface_proxy_creator
assert not settings.preview_running and not settings.is_property_set("preview_status")
print("PHYSICS_FAST_DISPLAY_REGRESSION_OK")
