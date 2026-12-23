"""The MMD target puts bodies that a joint has lost back the way MikuMikuDance does.

* The rule on its own: acts from 2 units beyond the allowed distance on, counts what a
  joint may travel, takes the joints in order with what the ones before it moved,
  keeps rotations, leaves bone-following bodies to their bones, minds the offset of a
  model in a shared solver.
* The preview: once per shown frame, behind the frame's steps, in the default and the
  fast display, for a pose edited by hand, with the MMD pose source and in both bakes.
  A whirl that tears the chain apart without the rule stays within it.
* PMX Editor's target keeps its own rule.

On a generated chain; tests/mmd_raw_continuous_parity.py compares with MikuMikuDance.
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
from mmd_station.blender_compat import assign_action
from mmd_station.physics_preview import bake, ffi, mmd_host, runtime
from tools.mmd_fixture import write_chain_pmx, write_vmd


# --- the rule on its own ---
def body(mode, x, y=0.0):
    desc = ffi.BodyDesc()
    desc.mode = mode
    desc.transform.position = ffi.Vec3(x, y, 0.0)
    return desc


def joint(first, second, x, lower=(0.0, 0.0, 0.0), upper=(0.0, 0.0, 0.0)):
    desc = ffi.JointDesc()
    desc.body_a, desc.body_b = first, second
    desc.transform.position = ffi.Vec3(x, 0.0, 0.0)
    desc.linear_lower, desc.linear_upper = ffi.Vec3(*lower), ffi.Vec3(*upper)
    return desc


class Recorder:
    def __init__(self):
        self.written = {}

    def reset_body_matrix(self, index, target):
        self.written[index] = tuple(target.position)


def run_rule(pull, places):
    buffer = (ffi.BasisTransform * len(places))()
    rows = np.frombuffer(buffer, dtype=np.float32).reshape(-1, 12)
    rows[:, 3:] = np.arange(9, dtype=np.float32)
    rows[:, 0] = places
    solver = Recorder()
    moved = pull.apply(solver, buffer)
    assert (rows[:, 3:] == np.arange(9, dtype=np.float32)).all()
    return moved, rows[:, 0].tolist(), solver.written


ffi.Vec3.__iter__ = lambda value: iter((value.x, value.y, value.z))
bodies = [body(0, 0.0), body(1, 1.0), body(1, 3.0), body(0, 4.0)]
joints = [
    joint(0, 1, 0.5),
    joint(1, 2, 2.0, lower=(-3.0, 0.0, -1.0), upper=(1.0, 4.0, 0.0)),
    joint(2, 3, 3.5),
]
pull = mmd_host.JointPull(bodies, joints)
assert np.allclose(pull.allowed, (1.0, 2.0 + math.sqrt(26.0), 1.0))
below = float(np.nextafter(np.float32(3.0), np.float32(0.0)))
assert run_rule(pull, [0.0, below, 3.0, 4.0]) == (0, [0.0, below, 3.0, 4.0], {})
moved, places, written = run_rule(pull, [0.0, 3.0, 3.0, 4.0])
assert moved == 1 and places == [0.0, 1.0, 3.0, 4.0] and written == {1: (1.0, 0.0, 0.0)}
# The first joint brings its body back; seen from there the second one is too far too.
# The last body follows a bone: later joints see it moved, the solver does not.
moved, places, written = run_rule(pull, [0.0, 20.0, 25.0, 40.0])
reach = 1.0 + float(pull.allowed[1])
assert moved == 3 and np.allclose(places, (0.0, 1.0, reach, reach + 1.0)), (moved, places)
assert set(written) == {1, 2}, written
second = mmd_host.JointPull(bodies, joints, offset=4)
moved, places, written = run_rule(second, [0.0, 50.0, 0.0, 0.0, 0.0, 20.0, 3.0, 4.0])
assert moved == 1 and set(written) == {5} and places[1] == 50.0 and places[5] == 1.0
print("JOINT_PULL_RULE_OK")

# --- the preview ---
if not hasattr(bpy.types.Scene, "surface_proxy_creator"):
    mmd_station.register()
folder = Path(os.environ["TEMP"]) / "joint-pull-model"
folder.mkdir(parents=True, exist_ok=True)
CHAIN = ("鎖1", "鎖2")
LAST = 30
write_chain_pmx(
    folder / "chain.pmx",
    bones=[
        {"name": "センター", "position": (0.0, 10.0, 0.0)},
        {"name": "腕", "position": (12.0, 12.0, 0.0), "parent": 0},
        {"name": "鎖1", "position": (12.0, 11.0, 0.0), "parent": 1},
        {"name": "鎖2", "position": (12.0, 10.0, 0.0), "parent": 2},
        {"name": "先", "position": (12.0, 9.0, 0.0), "parent": 3},
    ],
    rigids=[
        {"name": "腕", "bone": 1, "position": (12.0, 12.0, 0.0), "mode": 0, "mask": 0},
        {"name": "鎖1", "bone": 2, "position": (12.0, 10.5, 0.0), "mode": 1, "mask": 0},
        {"name": "鎖2", "bone": 3, "position": (12.0, 9.5, 0.0), "mode": 1, "mask": 0},
    ],
    joints=[
        {"name": "腕-鎖1", "rigid_a": 0, "rigid_b": 1, "position": (12.0, 11.0, 0.0)},
        {"name": "鎖1-鎖2", "rigid_a": 1, "rigid_b": 2, "position": (12.0, 10.0, 0.0)},
    ],
)
whirl = []
for frame in range(LAST + 1):
    turn = math.radians(100.0 * max(frame - 5, 0)) / 2.0
    whirl.append({
        "name": "センター", "frame": frame, "position": (0.0, 0.0, 0.0),
        "rotation": (0.0, math.sin(turn), 0.0, math.cos(turn)),
    })
write_vmd(folder / "whirl.vmd", whirl)
bpy.ops.mmd_tools.import_model(
    filepath=str(folder / "chain.pmx"), types={"MESH", "ARMATURE", "PHYSICS"}, scale=0.08,
    clean_model=False, remove_doubles=False, fix_bone_order=False, rename_bones=False,
)
scene = bpy.context.scene
settings = scene.surface_proxy_creator
root = next(obj for obj in scene.objects if getattr(obj, "mmd_type", "") == "ROOT")
root["import_folder"] = str(folder)
armature = next(obj for obj in root.children_recursive if obj.type == "ARMATURE")
bpy.ops.object.select_all(action="DESELECT")
armature.select_set(True)
bpy.context.view_layer.objects.active = armature
bpy.ops.mmd_tools.import_vmd(filepath=str(folder / "whirl.vmd"), scale=0.08, margin=0)
source = armature.animation_data.action
scene.render.fps = 30
scene.render.fps_base = 1.0
scene.frame_start, scene.frame_end = 0, LAST
settings.mmd_root = root
settings.preview_scope = "MODEL"
settings.preview_gravity = (0.0, 0.0, -9.8)
settings.preview_substeps = 10
settings.preview_frequency = 60
settings.preview_update_rigids = False
for obj in runtime.preview_roots(scene):
    obj.spx_physics_preview_selected = obj == root
playing = False
runtime._scene_is_playing = lambda _scene: playing
wall = 100.0

native_apply = mmd_host.JointPull.apply
seen = []


def watched_apply(pull, solver, buffer):
    moved = native_apply(pull, solver, buffer)
    rows = np.frombuffer(solver.basis_transforms(), dtype=np.float32).reshape(-1, 12)
    difference = rows[pull.first, :3] - rows[pull.second, :3]
    seen.append((moved, float((np.linalg.norm(difference, axis=1) - pull.allowed).max())))
    return moved


def torn_apply(pull, solver, buffer):
    rows = np.frombuffer(buffer, dtype=np.float32).reshape(-1, 12)
    difference = rows[pull.first, :3] - rows[pull.second, :3]
    seen.append((0, float((np.linalg.norm(difference, axis=1) - pull.allowed).max())))
    return 0


def tick(seconds):
    global wall
    wall += seconds
    for session in tuple(runtime._ACTIVE_SESSIONS.values()):
        runtime._timer_tick_session(session, wall, interactive=True)
        session.world.drain()


def play(display, pose_source, target="MMD"):
    global playing
    playing = False
    scene.frame_set(0)
    settings.preview_solver_target = target
    settings.preview_display_mode = display
    settings.preview_pose_source = pose_source
    runtime.start_preview(bpy.context)
    session = next(iter(runtime._ACTIVE_SESSIONS.values()))
    tick(1.0 / 60.0)
    tick(1.0 / 60.0)
    playing = True
    tick(1.0 / 60.0)
    seen.clear()
    gap = 0.0
    for frame in range(1, LAST + 1):
        scene.frame_set(frame)
        tick(1.0 / 30.0)
        bpy.context.view_layer.update()
        heads = [np.array(armature.pose.bones[name].head) for name in ("腕", *CHAIN)]
        gap = max(gap, *(float(np.linalg.norm(b - a)) for a, b in zip(heads, heads[1:])))
    pulls = session.world.joint_pulls
    playing = False
    tick(1.0 / 60.0)
    runtime.stop_preview()
    return pulls, gap / 0.08


def check(case, frames):
    assert sum(moved for moved, _excess in seen) > 5, (case, seen)
    assert max(excess for _moved, excess in seen) < 2.0, (case, seen)
    if frames is not None:
        assert len(seen) == frames, (case, len(seen))


mmd_host.JointPull.apply = torn_apply
play("BLENDER", "BLENDER")
torn = max(excess for _moved, excess in seen)
assert torn > 5.0, torn
mmd_host.JointPull.apply = watched_apply

for pose_source in ("BLENDER", "MMD"):
    _pulls, shown = play("BLENDER", pose_source)
    check(("BLENDER", pose_source), LAST)
    # The bones shown are those of the bodies put back: 1.5 and 1 units apart at rest,
    # up to 2 more, and the bones' heads half a unit from their bodies.
    assert shown < 5.0, (pose_source, shown)
    # Uneven display: more or fewer steps at a time, never one without the rule.
    play("FAST", pose_source)
    check(("FAST", pose_source), None)
settings.preview_pose_source = "BLENDER"
settings.preview_display_mode = "BLENDER"

# A pose edited by hand.
assign_action(armature.animation_data, None)
settings.preview_solver_target = "MMD"
center = armature.pose.bones["センター"]
center.rotation_mode = "XYZ"
center.rotation_euler = (0.0, 0.0, 0.0)
bpy.context.view_layer.update()
runtime.start_preview(bpy.context)
tick(1.0 / 60.0)
seen.clear()
for index in range(1, 25):
    center.rotation_euler = (0.0, math.radians(100.0 * index), 0.0)
    bpy.context.view_layer.update()
    tick(1.0 / 30.0)
    tick(1.0 / 60.0)
check("edited by hand", None)
session = next(iter(runtime._ACTIVE_SESSIONS.values()))
world = session.world
assert world.joint_pulls == (session.joint_pull,)
runtime.stop_preview()
assert world.joint_pulls == ()

# Both bakes.
for mode in ("FAST", "PLAYBACK"):
    assign_action(armature.animation_data, source)
    center.rotation_mode = "QUATERNION"
    scene.frame_set(0)
    settings.physics_bake_start, settings.physics_bake_end = 0, LAST
    settings.physics_bake_preroll = 0
    settings.physics_bake_continuity = "INDEPENDENT"
    seen.clear()
    job = bake.BakeJob(bpy.context, mode)
    while job.step():
        pass
    job.finish()
    check(("bake", mode), None)
    assert len(seen) >= LAST, (mode, len(seen))
assign_action(armature.animation_data, source)

seen.clear()
pulls, _gap = play("BLENDER", "BLENDER", target="PMX")
assert pulls == () and not seen
mmd_host.JointPull.apply = native_apply
print("MMD_JOINT_PULL_REGRESSION_OK", round(torn, 1))
