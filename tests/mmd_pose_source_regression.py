"""MMD pose source: self-contained regression on a generated PMX and VMD.

A hanging chain: a bone-following body at the top, two simulated links below it and a
bone-following body under the last link, so that its target depends on the physics of
the step before. No recorded MikuMikuDance data is needed; what is checked is the
wiring: the solver gets the evaluator's matrices unchanged, once per 1/60 s, the result
is fed back, the same inputs give the same bits, a bake walks the same steps, and the
cases the mode cannot serve are refused before anything in the scene changes.
"""

import math
import os
import sys
from pathlib import Path

import bpy
import numpy as np


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "tests"))

import mmd_station
from mmd_station.mmd_ik_runtime.ffi import NativeBoneSolver
from mmd_station.mmd_ik_runtime.vmd_hook import SOURCE_VMD_KEY
from mmd_station.physics_preview import mmd_pose_source, runtime
from mmd_station.physics_preview.bake import BakeJob
from tools.mmd_fixture import write_chain_pmx, write_vmd


if not hasattr(bpy.types.Scene, "surface_proxy_creator"):
    mmd_station.register()

folder = Path(os.environ["TEMP"]) / "pose-source-model"
folder.mkdir(parents=True, exist_ok=True)
pmx_path = folder / "chain.pmx"
vmd_path = folder / "swing.vmd"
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
        {"name": "先", "bone": 4, "position": (0.0, 9.0, 0.0), "mode": 0, "mask": 0},
    ],
    joints=[
        {"name": "腕-鎖1", "rigid_a": 0, "rigid_b": 1, "position": (0.0, 11.0, 0.0)},
        {"name": "鎖1-鎖2", "rigid_a": 1, "rigid_b": 2, "position": (0.0, 10.0, 0.0)},
    ],
)


def about_z(angle):
    return (0.0, 0.0, math.sin(angle / 2.0), math.cos(angle / 2.0))


write_vmd(
    vmd_path,
    [
        {"name": "腕", "frame": 0, "position": (0.0, 0.0, 0.0), "rotation": about_z(0.0)},
        {"name": "腕", "frame": 6, "position": (0.0, 0.0, 0.0), "rotation": about_z(0.9)},
        {"name": "腕", "frame": 12, "position": (0.0, 0.0, 0.0), "rotation": about_z(-0.4)},
        {"name": "センター", "frame": 0, "position": (0.0, 0.0, 0.0), "rotation": about_z(0.0)},
        {"name": "センター", "frame": 12, "position": (1.5, 0.0, 0.0), "rotation": about_z(0.0)},
    ],
)

bpy.ops.mmd_tools.import_model(
    filepath=str(pmx_path),
    types={"ARMATURE", "PHYSICS"},
    scale=0.08,
    clean_model=False,
    remove_doubles=False,
    fix_bone_order=False,
    rename_bones=False,
)
scene = bpy.context.scene
root = next(obj for obj in scene.objects if getattr(obj, "mmd_type", "") == "ROOT")
root["import_folder"] = str(folder.resolve())
armature = next(obj for obj in root.children_recursive if obj.type == "ARMATURE")
bpy.ops.object.select_all(action="DESELECT")
root.select_set(True)
bpy.context.view_layer.objects.active = root
bpy.ops.mmd_tools.import_vmd(
    files=[{"name": vmd_path.name}],
    directory=str(vmd_path.parent),
    scale=0.08,
    margin=0,
    update_scene_settings=True,
)
action = armature.animation_data.action
assert action.get(SOURCE_VMD_KEY), "the VMD import did not record its source"
fps = scene.render.fps / scene.render.fps_base
FIRST_FRAME = 1
LAST = 12
settings = scene.surface_proxy_creator
settings.mmd_root = root
settings.preview_scope = "MODEL"
settings.preview_solver_target = "MMD"
settings.preview_pose_source = "MMD"
settings.preview_gravity = (0.0, 0.0, -9.8)
settings.preview_substeps = 10
settings.preview_frequency = 60
settings.preview_update_rigids = False
for obj in scene.objects:
    if getattr(obj, "mmd_type", "") == "ROOT":
        obj.spx_physics_preview_selected = obj == root


def play():
    """Start on motion frame 0 and advance like a bake; every body after every frame."""
    scene.frame_set(FIRST_FRAME)
    session = runtime.start_preview(bpy.context)[0]
    if bpy.app.timers.is_registered(runtime._timer_tick):
        bpy.app.timers.unregister(runtime._timer_tick)
    world, source = session.world, session.pose_source
    assert source is not None and world.mmd_sources == (source,)
    count = len(session.rigids)

    def rows():
        return np.frombuffer(world.solver.basis_transforms(), dtype=np.float32).reshape(count, 12).copy()

    kinematic = [index for index, mode in enumerate(session.rigid_modes) if mode == 0]
    frames = [rows()]
    targets = [source._target_rows.copy()]
    times = [source.time]
    poses = {}
    for frame in range(1, LAST + 1):
        scene.frame_set(FIRST_FRAME + frame)
        session.prepare_step()
        world.pending_step_seconds = 1.0 / fps
        assert world.step()
        session.apply_step(*world.outputs(), present_output=True, update_debug=False)
        frames.append(rows())
        targets.append(source._target_rows.copy())
        times.append(source.time)
        poses[frame] = {
            name: armature.pose.bones[name].matrix.copy() for name in ("鎖1", "鎖2")
        }
    steps = source.steps
    names = [rigid.mmd_rigid.name_j for rigid in session.rigids]
    indices = list(session.source_rigid_indices)
    runtime.stop_preview(root)
    assert source.evaluator is None, "stopping the preview must free the evaluator"
    return frames, targets, times, steps, kinematic, names, indices, poses


frames, targets, times, steps, kinematic, names, indices, poses = play()
assert indices == [0, 1, 2, 3], indices
assert kinematic == [0, 3], kinematic
# One step on the reset pose, then two per 30 fps frame, the last on the frame itself.
assert steps == 1 + 2 * LAST, steps
assert times == [float(frame) for frame in range(LAST + 1)], times
# The solver holds the evaluator's matrices, not a conversion of them.
for frame, (got, want) in enumerate(zip(frames, targets)):
    assert (got[kinematic].view(np.uint32) == want[kinematic].view(np.uint32)).all(), frame
# The links are simulated: they left the pose and stayed finite.
assert np.isfinite(np.array(frames)).all()
assert np.abs(frames[LAST][1, 0:3] - targets[LAST][1, 0:3]).max() > 1.0e-3

# The body under the last link follows the simulated bone, not the motion alone.
plain = NativeBoneSolver(pmx_path, vmd_path)
plain.evaluate(float(LAST))
without_physics = np.array(plain.rigid_matrix(3), dtype=np.float32)
plain.close()
assert np.abs(frames[LAST][3] - without_physics).max() > 1.0e-3

# Same inputs, same bits.
again = play()[0]
assert all(
    (first.view(np.uint32) == second.view(np.uint32)).all() for first, second in zip(frames, again)
)

# A bake walks the same steps: its first frame is the reset, each later one two steps.
settings.physics_bake_start = FIRST_FRAME
settings.physics_bake_end = FIRST_FRAME + LAST
settings.physics_bake_preroll = 0
settings.physics_bake_continuity = "INDEPENDENT"
job = BakeJob(bpy.context, "FAST")
assert job.session.pose_source is not None
while job.step():
    pass
assert job.session.pose_source.steps == 1 + 2 * LAST, job.session.pose_source.steps
job.finish()
for frame in (3, LAST):
    scene.frame_set(FIRST_FRAME + frame)
    for name, expected in poses[frame].items():
        baked = armature.pose.bones[name].matrix
        difference = max(
            abs(baked[row][column] - expected[row][column]) for row in range(4) for column in range(4)
        )
        assert difference < 1.0e-4, (frame, name, difference)
assert bpy.ops.surface_proxy.clear_mmd_physics_bake() == {"FINISHED"}
assert armature.animation_data.action is action


def refused(fragment):
    connections = [bone.use_connect for bone in armature.data.bones]
    try:
        runtime.start_preview(bpy.context)
    except RuntimeError as error:
        assert fragment in str(error), str(error)
    else:
        raise AssertionError("the preview started: " + fragment)
    assert not runtime.is_running(root)
    assert [bone.use_connect for bone in armature.data.bones] == connections


scene.frame_set(FIRST_FRAME)
settings.preview_solver_target = "PMX"
refused("MMD 姿态来源只能配合")
settings.preview_solver_target = "MMD"

source_vmd = action[SOURCE_VMD_KEY]
del action[SOURCE_VMD_KEY]
refused("没有记录源 VMD")
action[SOURCE_VMD_KEY] = source_vmd

armature.location.x = 0.5
bpy.context.view_layer.update()
refused("位于世界原点")
armature.location.x = 0.0
bpy.context.view_layer.update()

import_folder = root["import_folder"]
del root["import_folder"]
refused("需要模型的源 PMX")
root["import_folder"] = import_folder

# With everything restored the mode starts again; the default source ignores all of it.
session = runtime.start_preview(bpy.context)[0]
assert session.pose_source is not None
runtime.stop_preview(root)
settings.preview_pose_source = "BLENDER"
session = runtime.start_preview(bpy.context)[0]
assert session.pose_source is None and session.world.mmd_sources == ()
runtime.stop_preview(root)
assert mmd_pose_source.IDLE_CYCLES == 8
print("MMD_POSE_SOURCE_REGRESSION_OK", steps, len(frames))
