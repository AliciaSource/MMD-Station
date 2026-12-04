"""Dragging a bone while the preview runs: the bone-following bodies follow evenly.

Blender's main loop while a bone is dragged, repeated by hand: the bone's own values
change, the preview's timer ticks, Blender redraws and only then evaluates the pose.
The preview does not force an evaluation of its own, so each tick works with the
pose of the redraw before it.

* Every tick, the bone-following bodies stand where the bone was one round earlier:
  no tick on which they stay behind and none on which they make up for it. (Each
  second evaluated pose used to be lost, so they stood still on one tick and
  jumped on the next, and the chains hanging from them were jerked.)
* A tick that has to cover several 1/60 s steps walks them there in equal parts,
  so the velocity the solver derives for them is the velocity of the drag.
* A tick too short for a whole 1/60 s step leaves the physics bones on the last
  results, also when it had to put them back on the motion to read the pose.
* A playback keeps its own rhythm: the PMX Editor DLL still moves them once a frame.
* Physics results solved on an older pose are carried onto a newer one without
  tearing the driven bones off their parents (what the fast display draws).

Both DLLs, on a generated chain; no GPU and no window needed.
"""

import os
import sys
from pathlib import Path

import bpy
import numpy as np
from mathutils import Vector


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "tests"))

import mmd_station
from mmd_station.physics_preview import ffi, pose_math, runtime
from tools.mmd_fixture import write_chain_pmx


if not hasattr(bpy.types.Scene, "surface_proxy_creator"):
    mmd_station.register()

folder = Path(os.environ["TEMP"]) / "interactive-drag-model"
folder.mkdir(parents=True, exist_ok=True)
pmx_path = folder / "chain.pmx"
write_chain_pmx(
    pmx_path,
    bones=[
        {"name": "センター", "position": (0.0, 10.0, 0.0)},
        {"name": "腕", "position": (0.0, 12.0, 0.0), "parent": 0},
        {"name": "鎖1", "position": (0.0, 11.0, 0.0), "parent": 1},
        {"name": "鎖2", "position": (0.0, 10.0, 0.0), "parent": 2},
        {"name": "先", "position": (0.0, 9.0, 0.0), "parent": 3},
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

IMPORT_SCALE = 0.08
bpy.ops.mmd_tools.import_model(
    filepath=str(pmx_path),
    types={"MESH", "ARMATURE", "PHYSICS"},
    scale=IMPORT_SCALE,
    clean_model=False,
    remove_doubles=False,
    fix_bone_order=False,
    rename_bones=False,
)
scene = bpy.context.scene
root = next(obj for obj in scene.objects if getattr(obj, "mmd_type", "") == "ROOT")
armature = next(obj for obj in root.children_recursive if obj.type == "ARMATURE")
center = armature.pose.bones["センター"]
settings = scene.surface_proxy_creator
settings.mmd_root = root
settings.preview_scope = "MODEL"
settings.preview_gravity = (0.0, 0.0, -9.8)
settings.preview_substeps = 10
settings.preview_frequency = 60
settings.preview_update_rigids = False
for obj in scene.objects:
    if getattr(obj, "mmd_type", "") == "ROOT":
        obj.spx_physics_preview_selected = obj == root

STEP = 1.0 / 60.0
# Blender units the dragged bone moves per round, along a bone axis that is world X.
DRAG = 0.01
axis = (armature.matrix_world @ center.bone.matrix_local).to_3x3().inverted() @ Vector((1.0, 0.0, 0.0))
base_location = center.location.copy()
inner = []
original_step = ffi.Solver.step
original_step_raw = ffi.Solver.step_raw


def followed_x(solver):
    """World X, in file units, of the body that follows 腕."""
    return float(np.frombuffer(solver.transforms(), dtype=np.float32).reshape(-1, 7)[0, 0])


def recording_step(self, dt, substeps):
    result = original_step(self, dt, substeps)
    inner.append(("step", float(np.float32(dt)), int(substeps), followed_x(self)))
    return result


def recording_step_raw(self, dt, max_substeps):
    result = original_step_raw(self, dt, max_substeps)
    inner.append(("step_raw", float(np.float32(dt)), int(max_substeps), followed_x(self)))
    return result


ffi.Solver.step = recording_step
ffi.Solver.step_raw = recording_step_raw


def start(target):
    settings.preview_solver_target = target
    center.location = base_location
    scene.frame_set(1)
    session = runtime.start_preview(bpy.context)[0]
    if bpy.app.timers.is_registered(runtime._timer_tick):
        bpy.app.timers.unregister(runtime._timer_tick)
    assert [rigid.mmd_rigid.name_j for rigid in session.rigids][0] == "腕"
    assert session.rigid_modes[0] == 0
    return session


for target in ("MMD", "PMX"):
    session = start(target)
    rest_x = followed_x(session.world.solver)
    wall = 100.0

    def one_round(offset, seconds):
        """Edit, tick, redraw. Returns the followed body's X after the tick, relative
        to rest and in Blender units, and the solver steps the tick took."""
        global wall
        center.location = base_location + axis * offset
        wall += seconds
        del inner[:]
        runtime._timer_tick_session(session, wall, interactive=True)
        steps = list(inner)
        # Blender's redraw: the pose is evaluated now.
        bpy.context.view_layer.update()
        return (followed_x(session.world.solver) - rest_x) * IMPORT_SCALE, steps

    # Idle rounds: the MMD DLL takes the quick input path after its first steps.
    for _round in range(8):
        one_round(0.0, STEP)
    assert session._optimized_input_enabled()

    # --- a steady drag, one 1/60 s step a round ---
    followed = []
    for index in range(1, 25):
        position, steps = one_round(DRAG * index, STEP)
        followed.append(position)
    for index in range(3, len(followed)):
        # The body is where the bone was one round earlier: round index + 1 has the
        # pose of round index.
        assert abs(followed[index] - DRAG * index) < 1.0e-5, (target, index, followed[index], DRAG * index)
    moved = np.diff(followed[3:])
    assert (np.abs(moved - DRAG) < 1.0e-5).all(), (target, moved)

    # --- a slow host: four steps a round, walked in equal parts ---
    last = DRAG * 24
    previous_followed = followed[-1]
    for index in range(1, 7):
        position, steps = one_round(last + 4 * DRAG * index, 4 * STEP)
        name = "step" if target == "MMD" else "step_raw"
        assert [(kind, substeps_dt) for kind, substeps_dt, _limit, _x in steps] == [(name, float(np.float32(STEP)))] * 4, (target, steps)
        positions = [(x - rest_x) * IMPORT_SCALE for _kind, _dt, _limit, x in steps]
        parts = np.diff([previous_followed, *positions])
        if index > 1:
            # Four equal parts of the round's movement, the last one on the pose.
            assert (np.abs(parts - DRAG) < 2.0e-5).all(), (target, index, parts)
        previous_followed = position
    # The drag stops: the body arrives and stays.
    final = last + 4 * DRAG * 6
    for _round in range(3):
        position, steps = one_round(final, STEP)
    assert abs(position - final) < 1.0e-5, (target, position, final)
    assert np.isfinite(np.frombuffer(session.world.solver.transforms(), dtype=np.float32)).all()

    # --- a tick too short for a whole step ---
    # A tick that is not Blender's own timer round (an operator calling in) reads
    # the pose by force, and for that the physics bones go back onto the motion.
    # With no step to follow, the last results still return onto them: left bare,
    # the next tick would take them for a cleared pose and reset the physics.
    for name in ("鎖1", "鎖2"):
        hanging = np.array(armature.pose.bones[name].matrix_basis)
        assert np.abs(hanging - np.array(session.saved_basis[name])).max() > 1.0e-3, (target, name)
    resets = session.auto_reset_count
    center.location = base_location + axis * (final + DRAG)
    wall += 0.25 * STEP
    del inner[:]
    runtime._timer_tick_session(session, wall, interactive=False)
    assert not inner, (target, inner)
    assert not session.output_displaced, target
    for name in ("鎖1", "鎖2"):
        hanging = np.array(armature.pose.bones[name].matrix_basis)
        assert np.abs(hanging - np.array(session.saved_basis[name])).max() > 1.0e-3, (target, name)
    position, steps = one_round(final + DRAG, STEP)
    assert len(steps) == 1, (target, steps)
    assert session.auto_reset_count == resets, (target, session.settings.preview_status)

    # --- a playback keeps its rhythm ---
    session.world.wall_clock = False
    del inner[:]
    center.location = base_location + axis * (final + 4 * DRAG)
    bpy.context.view_layer.update()
    session.prepare_step()
    session.world.pending_step_seconds = 4 * STEP
    assert session.world.step()
    if target == "PMX":
        # PMX Editor's way: all of the frame's movement in its first step.
        positions = [(x - rest_x) * IMPORT_SCALE for _kind, _dt, _limit, x in inner]
        assert len(positions) == 4 and max(abs(value - positions[0]) for value in positions) < 1.0e-6, positions
    else:
        assert [(kind, limit) for kind, _dt, limit, _x in inner] == [("step", 10)], inner
    runtime.stop_preview(root)

ffi.Solver.step = original_step
ffi.Solver.step_raw = original_step_raw

# --- physics results carried onto a newer pose ---
layout = pose_math.PoseLayout(armature)
drivers = layout.indices(["鎖1", "鎖2"])
resolver = pose_math.PhysicsResolve(layout, drivers, [1, 2], members=layout.descendants(drivers))
center.location = base_location
bpy.context.view_layer.update()
animation = pose_math.read_pose_matrices(armature.pose.bones)
swing = np.identity(4)
swing[:3, :3] = [[np.cos(0.4), -np.sin(0.4), 0.0], [np.sin(0.4), np.cos(0.4), 0.0], [0.0, 0.0, 1.0]]
physics = np.stack([animation[index] @ swing for index in drivers])
solved = resolver.resolve(animation, physics)
local = resolver.driver_locals(solved)
# On the pose they were solved on, nothing changes.
assert np.abs(resolver.resolve_relative(animation, local) - solved).max() < 1.0e-9
# On a pose whose root has moved on, everything driven moves with it.
shift = np.identity(4)
shift[:3, 3] = (0.3, -0.2, 0.1)
later = shift @ animation
carried = resolver.resolve_relative(later, local)
members = np.flatnonzero(resolver.members)
assert np.abs(carried[members] - shift @ solved[members]).max() < 1.0e-9
assert np.abs(carried[members] - solved[members]).max() > 0.1

print("PHYSICS_INTERACTIVE_DRAG_OK")
