"""Playback with the preview running: every frame shows the physics of that frame.

A playback in Blender's main loop, repeated by hand: the frame changes, the handlers
run, the preview's timer ticks, Blender evaluates what was written and draws. The ticks
are the interactive ones, which a background process otherwise never takes.

* Default display, both DLLs: the frames shown while playing are those a bake writes,
  also when the motion has keys on the physics bones. (v1.0.4 waited for an update
  Blender does not report for a frame change, and never stepped.)
* A jump of the timeline, forwards or backwards, while playing or stopped, starts the
  physics again on the pose of the frame gone to; stutter does not.
* The manual reset gives back the pose of the start only on the frame of the start.
* The fast display steps the solver by whole 1/60 s, however uneven the ticks are.
* Bones that follow a physics bone by an append transform stand in the fast display
  where Blender's constraints put them.
* A playback bake does not start from what the last bake left on the physics bones.

On a generated chain; no GPU and no window needed.
"""

import math
import os
import random
import sys
from pathlib import Path

import bpy
import numpy as np
from mathutils import Euler


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "tests"))

import mmd_station
from mmd_station.blender_compat import assign_action
from mmd_station.physics_preview import bake, ffi, pose_math, runtime
from mmd_station.physics_preview.fast_playback import STEP_SECONDS, PlaybackClock
from tools.mmd_fixture import write_chain_pmx, write_vmd


if not hasattr(bpy.types.Scene, "surface_proxy_creator"):
    mmd_station.register()

folder = Path(os.environ["TEMP"]) / "playback-model"
folder.mkdir(parents=True, exist_ok=True)
CHAIN = ("鎖1", "鎖2")
LAST = 40
write_chain_pmx(
    folder / "chain.pmx",
    bones=[
        {"name": "センター", "position": (0.0, 10.0, 0.0)},
        {"name": "腕", "position": (0.0, 12.0, 0.0), "parent": 0},
        {"name": "鎖1", "position": (0.0, 11.0, 0.0), "parent": 1},
        {"name": "鎖2", "position": (0.0, 10.0, 0.0), "parent": 2},
        {"name": "先", "position": (0.0, 9.0, 0.0), "parent": 3},
        # Same axes as the source, other axes, an inverted chain, and movement.
        {"name": "肉1", "position": (1.0, 11.0, 0.0), "parent": 1,
         "append": {"bone": 2, "influence": 0.5}},
        {"name": "肉2", "position": (2.0, 11.0, 0.0), "parent": 1, "tail": (1.0, 0.0, 0.5),
         "append": {"bone": 2, "influence": 1.0}},
        {"name": "肉2先", "position": (3.0, 11.0, 0.0), "parent": 6},
        {"name": "肉3", "position": (4.0, 11.0, 0.0), "parent": 7,
         "append": {"bone": 6, "influence": -1.0}},
        {"name": "肉4", "position": (5.0, 11.0, 0.0), "parent": 8, "tail": (0.3, 0.0, 1.0),
         "append": {"bone": 3, "influence": 1.0, "flags": 0x0300}},
    ],
    rigids=[
        {"name": "腕", "bone": 1, "position": (0.0, 12.0, 0.0), "mode": 0, "mask": 0},
        {"name": "鎖1", "bone": 2, "position": (0.0, 10.5, 0.0), "mode": 1, "mask": 0, "shape": 1},
        {"name": "鎖2", "bone": 3, "position": (0.0, 9.5, 0.0), "mode": 1, "mask": 0, "shape": 1},
    ],
    joints=[
        {"name": "腕-鎖1", "rigid_a": 0, "rigid_b": 1, "position": (0.0, 11.0, 0.0)},
        {"name": "鎖1-鎖2", "rigid_a": 1, "rigid_b": 2, "position": (0.0, 10.0, 0.0)},
    ],
)
sway = []
for index, frame in enumerate(range(0, 301, 10)):
    turn = math.radians((0.0, 35.0, -20.0, 50.0)[index % 4]) / 2.0
    sway.append({
        "name": "センター", "frame": frame,
        "position": ((0.0, 2.0, -2.0, 1.0)[index % 4] + frame / 100.0, 0.0, 0.0),
        "rotation": (0.0, math.sin(turn), 0.0, math.cos(turn)),
    })
write_vmd(folder / "sway.vmd", sway)
write_vmd(folder / "keyed.vmd", sway + [
    {"name": name, "frame": frame, "position": (0.0, 0.0, 0.0), "rotation": (0.0, 0.0, 0.0, 1.0)}
    for name in CHAIN for frame in (0, 300)
])

scene = bpy.context.scene
settings = scene.surface_proxy_creator
settings.preview_scope = "MODEL"
settings.preview_gravity = (0.0, 0.0, -9.8)
settings.preview_substeps = 10
settings.preview_frequency = 60
settings.preview_update_rigids = False
playing = False
runtime._scene_is_playing = lambda _scene: playing
wall = 100.0


def load(motion):
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj)
    for action in list(bpy.data.actions):
        bpy.data.actions.remove(action)
    bpy.ops.mmd_tools.import_model(
        filepath=str(folder / "chain.pmx"), types={"MESH", "ARMATURE", "PHYSICS"}, scale=0.08,
        clean_model=False, remove_doubles=False, fix_bone_order=False, rename_bones=False,
    )
    root = next(obj for obj in scene.objects if getattr(obj, "mmd_type", "") == "ROOT")
    armature = next(obj for obj in root.children_recursive if obj.type == "ARMATURE")
    bpy.ops.object.select_all(action="DESELECT")
    armature.select_set(True)
    bpy.context.view_layer.objects.active = armature
    bpy.ops.mmd_tools.import_vmd(filepath=str(folder / motion), scale=0.08, margin=0)
    scene.render.fps = 30
    scene.render.fps_base = 1.0
    scene.frame_start, scene.frame_end = 0, 300
    settings.mmd_root = root
    for obj in runtime.preview_roots(scene):
        obj.spx_physics_preview_selected = obj == root
    scene.frame_set(0)
    return root, armature


def pose(armature):
    return pose_math.read_pose_matrices(armature.pose.bones)


def run_bake(mode, start, end, preroll=0):
    settings.physics_bake_start, settings.physics_bake_end = start, end
    settings.physics_bake_preroll = preroll
    settings.physics_bake_continuity = "INDEPENDENT"
    job = bake.BakeJob(bpy.context, mode)
    while job.step():
        pass
    job.finish()


def baked_poses(armature, start, end):
    poses = {}
    for frame in range(start, end + 1):
        scene.frame_set(frame)
        poses[frame] = pose(armature)
    return poses


def start(target, display):
    settings.preview_solver_target = target
    settings.preview_display_mode = display
    runtime.start_preview(bpy.context)
    return next(iter(runtime._ACTIVE_SESSIONS.values()))


def tick(seconds):
    global wall
    wall += seconds
    for session in tuple(runtime._ACTIVE_SESSIONS.values()):
        runtime._timer_tick_session(session, wall, interactive=True)


def show(frame, seconds=1.0 / 30.0):
    """One round of the main loop during a playback; the pose that is drawn."""
    scene.frame_set(frame)
    tick(seconds)
    bpy.context.view_layer.update()


# --- the default display shows what the bake writes ---
for target in ("MMD", "PMX"):
    for motion in ("sway.vmd", "keyed.vmd"):
        case = (target, motion)
        root, armature = load(motion)
        index = {bone.name: slot for slot, bone in enumerate(armature.pose.bones)}
        chain = [index[name] for name in CHAIN]
        settings.preview_solver_target = target
        source = armature.animation_data.action
        run_bake("FAST", 0, LAST)
        expected = baked_poses(armature, 0, LAST)
        assign_action(armature.animation_data, source)
        for name in CHAIN:
            armature.pose.bones[name].matrix_basis.identity()
        authored = baked_poses(armature, 0, LAST)
        assert max(
            np.abs(expected[frame][chain, :3, :3] - authored[frame][chain, :3, :3]).max()
            for frame in expected
        ) > 0.3, case

        scene.frame_set(0)
        playing = False
        session = start(target, "BLENDER")
        generation = session.world.generation
        # The bake steps on its first frame as well; the first tick is one step.
        tick(1.0 / 60.0)
        tick(1.0 / 60.0)
        playing = True
        tick(1.0 / 60.0)
        for frame in range(1, LAST + 1):
            show(frame)
            assert np.abs(pose(armature) - expected[frame]).max() < 2.0e-3, (
                case, frame, np.abs(pose(armature) - expected[frame]).max())
            # Ticks between two frames keep what is shown.
            tick(1.0 / 120.0)
            bpy.context.view_layer.update()
            assert np.abs(pose(armature) - expected[frame]).max() < 2.0e-3, (case, frame)
        assert session.world.generation == generation, case

        # A stutter is made up for, a jump is not.
        show(LAST + 5, 5.0 / 30.0)
        assert session.world.generation == generation, case
        for count, (frame, plays) in enumerate(
            ((200, True), (90, True), (150, False), (20, False), (120, True)), start=1
        ):
            playing = plays
            tick(1.0 / 60.0)
            show(frame, 1.0 / 60.0)
            assert session.world.generation == generation + count, (case, frame, plays)
            shown = pose(armature)
            # Going to the frame it is on is no jump and clears no pose.
            show(frame, 1.0 / 60.0)
            assert session.world.generation == generation + count, (case, frame, plays)
            scene.frame_set(frame)
            center = index["センター"]
            place = shown[center]
            assert np.abs(place - pose(armature)[center]).max() < 1.0e-5, (case, frame)
            # The chain hangs where its parent is and was not dragged there.
            gap = np.linalg.norm(
                (shown[index["腕"]] @ session.pose_layout.rest_local[index["鎖1"]])[:3, 3]
                - shown[index["鎖1"]][:3, 3]
            )
            assert gap < 0.01, (case, frame, gap)

        # The reset by hand.
        playing = False
        tick(1.0 / 60.0)
        scene.frame_set(120)
        center = pose(armature)[index["センター"]]
        session.world.reset()
        bpy.context.view_layer.update()
        assert np.abs(pose(armature)[index["センター"]] - center).max() < 1.0e-5, case
        scene.frame_set(0)
        center = pose(armature)[index["センター"]]
        armature.pose.bones["センター"].location.x += 1.0
        session.world.reset()
        bpy.context.view_layer.update()
        assert np.abs(pose(armature)[index["センター"]] - center).max() < 1.0e-5, case
        runtime.stop_preview()
print("PLAYBACK_DEFAULT_DISPLAY_OK")

# --- the fast display walks in whole steps ---
spread = random.Random(3)
clock = PlaybackClock()
scene_time = walked = passed = 0.0
for _tick in range(600):
    seconds = spread.uniform(1.0 / 144.0, 1.0 / 12.0)
    passed += seconds
    frame_time = math.floor(passed * 30.0) / 30.0
    step = clock.advance(frame_time - scene_time, seconds, 1.0 / 30.0)
    scene_time = frame_time
    walked += step
    assert abs(step / STEP_SECONDS - round(step / STEP_SECONDS)) < 1.0e-6, step
    assert clock.behind < 1.0 / 30.0 + 1.0e-6, clock.behind
    assert abs(walked + clock.behind - scene_time) < 1.0e-6

root, armature = load("sway.vmd")
steps = []
native_step = ffi.Solver.step
ffi.Solver.step = lambda solver, seconds, substeps: (
    steps.append((float(seconds), int(substeps))), native_step(solver, seconds, substeps)
)[1]
playing = False
session = start("MMD", "FAST")
tick(1.0 / 60.0)
playing = True
tick(1.0 / 60.0)
session.world.drain()
steps.clear()
passed = 0.0
generation = session.world.generation
while passed < 2.0:
    seconds = spread.uniform(1.0 / 144.0, 1.0 / 20.0)
    passed += seconds
    show(int(passed * 30.0), seconds)
session.world.drain()
ffi.Solver.step = native_step
assert session.world.generation == generation
assert 100 <= len(steps) <= 121, len(steps)
assert all(abs(seconds - STEP_SECONDS) < 1.0e-6 and substeps == 1 for seconds, substeps in steps), steps
runtime.stop_preview()
playing = False
print("PLAYBACK_FAST_DISPLAY_OK")

# --- bones that follow physics bones ---
scene.frame_set(15)
layout = pose_math.PoseLayout(armature)
bones = armature.pose.bones
assert "_shadow_肉2" in layout.index and "_shadow_肉1" not in layout.index
drivers = layout.indices(CHAIN)
for bone_name in ("肉1", "肉2", "肉2先"):
    bones[bone_name].rotation_mode = "XYZ"
    bones[bone_name].rotation_euler = (0.2, -0.1, 0.3)
bpy.context.view_layer.update()
animation = pose(armature)
resolver = pose_math.PhysicsResolve(
    layout, drivers, [1, 1], members=layout.descendants(drivers),
    followers=pose_math.AppendFollowers(layout, bones, drivers),
)
bases = {
    "鎖1": Euler((0.5, -0.7, 0.3)).to_matrix().to_4x4(),
    "鎖2": Euler((-0.4, 0.2, 0.9)).to_matrix().to_4x4(),
}
bases["鎖2"].translation = (0.02, -0.01, 0.03)
local = np.array([
    layout.rest_local[index] @ np.array(bases[name]) for name, index in zip(CHAIN, drivers)
])
relative = resolver.resolve_relative(animation, local)
for name, basis in bases.items():
    bones[name].matrix_basis = basis
bpy.context.view_layer.update()
expected = pose(armature)
shown = [index for index, name in enumerate(layout.names) if not name.startswith("_")]
assert np.abs(expected[layout.index["肉4"]] - animation[layout.index["肉4"]]).max() > 0.1
assert np.abs(relative - expected)[shown].max() < 1.0e-4, [
    (layout.names[index], float(np.abs(relative - expected)[index].max())) for index in shown
]
physics = resolver.resolve(animation, expected[drivers])
assert np.abs(physics - expected)[shown].max() < 1.0e-4
print("PLAYBACK_APPEND_FOLLOWERS_OK")

# --- baking twice ---
root, armature = load("sway.vmd")
source = armature.animation_data.action
settings.preview_solver_target = "MMD"
run_bake("FAST", 0, LAST, preroll=5)
expected = baked_poses(armature, 0, LAST)
for mode in ("PLAYBACK", "FAST"):
    assign_action(armature.animation_data, source)
    scene.frame_set(27)
    for name in CHAIN:
        armature.pose.bones[name].rotation_mode = "QUATERNION"
        armature.pose.bones[name].rotation_quaternion = (0.7, 0.7, 0.1, 0.0)
        armature.pose.bones[name].location = (0.05, 0.1, 0.0)
    run_bake(mode, 0, LAST, preroll=5)
    again = baked_poses(armature, 0, LAST)
    assert max(np.abs(again[frame] - expected[frame]).max() for frame in expected) < 1.0e-5, mode
print("PHYSICS_PLAYBACK_REGRESSION_OK")
