"""PMX Editor drive: self-contained regression on a generated PMX and VMD.

A hanging chain: a bone-following body at the top, two simulated links below it and
a bone-following body under the last link. PMX Editor itself is not needed here
(tests/pmx_editor_host_parity.py and tests/pmx_editor_export_parity.py compare with
it); what is checked is the wiring around the sequence:

* the scene is exported with mmd_tools, and the values and the order the add-on
  builds its world from are the exported file's, bit for bit;
* a preview started on a posed frame places every body by its bone's transform
  since the rest pose, then takes the set-up step and the reset's five steps;
* every frame writes the bone-following bodies once and takes two steps at 30 fps,
  one at 60 fps, each its own call;
* a model that jumps away has its bodies pulled back to within their joints' reach;
* the same inputs give the same bits, and a bake walks the same steps;
* the other drive and the other DLL are left as they were.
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
from mmd_station.physics_preview import ffi, pmx_editor_host as host, pmx_export, runtime
from mmd_station.physics_preview.bake import BakeJob
from tools import pmx_physics
from tools.mmd_fixture import write_chain_pmx, write_vmd


if not hasattr(bpy.types.Scene, "surface_proxy_creator"):
    mmd_station.register()

folder = Path(os.environ["TEMP"]) / "pmx-editor-drive-model"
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
        {"name": "鎖1", "bone": 2, "position": (0.3, 10.5, 0.1), "rotation": (0.2, -0.4, 0.3), "mode": 1, "mask": 0,
         "shape": 1, "size": (0.2, 0.5, 0.3), "linear_damping": 0.6, "angular_damping": 0.9},
        {"name": "鎖2", "bone": 3, "position": (0.0, 9.5, 0.0), "mode": 1, "mask": 0, "shape": 2, "size": (0.15, 0.6, 0.0)},
        {"name": "先", "bone": 4, "position": (0.0, 9.0, 0.0), "mode": 0, "mask": 0},
    ],
    joints=[
        {"name": "腕-鎖1", "rigid_a": 0, "rigid_b": 1, "position": (0.0, 11.0, 0.0), "rotation": (0.1, 0.2, -0.3)},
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
bpy.ops.object.select_all(action="DESELECT")
root.select_set(True)
bpy.context.view_layer.objects.active = root
bpy.ops.mmd_tools.import_vmd(
    files=[{"name": vmd_path.name}],
    directory=str(vmd_path.parent),
    scale=IMPORT_SCALE,
    margin=0,
    update_scene_settings=True,
)
action = armature.animation_data.action
FIRST_FRAME = 1
LAST = 12
POSED = 6
scene.frame_set(FIRST_FRAME)

# The file PMX Editor would be shown.
exported = folder / "exported.pmx"
assert bpy.ops.mmd_tools.export_pmx(
    filepath=str(exported),
    scale=1.0 / IMPORT_SCALE,
    copy_textures_mode="NONE",
    fix_bone_order=False,
    log_level="ERROR",
) == {"FINISHED"}
file_bodies, file_joints = pmx_physics.read(exported)
assert len(file_bodies) == 4 and len(file_joints) == 2
scene.frame_set(FIRST_FRAME)

settings = scene.surface_proxy_creator
settings.mmd_root = root
settings.preview_scope = "MODEL"
settings.preview_solver_target = "PMX"
settings.preview_pmx_drive = "EDITOR"
settings.preview_gravity = (0.0, 0.0, -9.8)
settings.preview_substeps = 10
settings.preview_frequency = 60
settings.preview_update_rigids = False
for obj in scene.objects:
    if getattr(obj, "mmd_type", "") == "ROOT":
        obj.spx_physics_preview_selected = obj == root

STEP = float(np.float32(host.STEP_SECONDS))
to_solver, from_solver = host.solver_basis(IMPORT_SCALE)
calls = []
original_step_raw = ffi.Solver.step_raw


def recording_step_raw(self, dt, max_substeps):
    calls.append((float(np.float32(dt)), int(max_substeps)))
    return original_step_raw(self, dt, max_substeps)


ffi.Solver.step_raw = recording_step_raw


def bits(values):
    return np.ascontiguousarray(values, dtype=np.float32).view(np.uint32)


def start(frame):
    scene.frame_set(frame)
    del calls[:]
    session = runtime.start_preview(bpy.context)[0]
    if bpy.app.timers.is_registered(runtime._timer_tick):
        bpy.app.timers.unregister(runtime._timer_tick)
    return session


def solver_rows(session):
    return np.frombuffer(
        session.world.solver.basis_transforms(), dtype=np.float32
    ).reshape(len(session.rigids), 12).copy()


# --- the world is the exported file's ---
session = start(FIRST_FRAME)
model = session.editor_model
assert model is not None and session.world.editor_models == (model,)
names = [rigid.mmd_rigid.name_j for rigid in session.rigids]
assert [rigid.name for rigid in session.rigids] == sorted(rigid.name for rigid in session.rigids)
assert names == [body["name"] for body in file_bodies], (names, [body["name"] for body in file_bodies])
assert [joint.mmd_joint.name_j for joint in session.joints] == [joint["name"] for joint in file_joints]
scale = 1.0 / IMPORT_SCALE
body_indices = {obj: index for index, obj in enumerate(session.rigids)}
for obj, stored in zip(session.rigids, file_bodies):
    values = pmx_export.rigid_values(obj, scale)
    for field in ("position", "rotation", "size", "mass", "linear_damping", "angular_damping", "restitution", "friction"):
        assert (bits(values[field]) == bits(stored[field])).all(), (stored["name"], field, values[field], stored[field])
    for field in ("mode", "shape", "group", "mask"):
        assert values[field] == stored[field], (stored["name"], field)
for obj, stored in zip(session.joints, file_joints):
    values = pmx_export.joint_values(obj, scale, body_indices)
    for field in (
        "position", "rotation", "linear_lower", "linear_upper", "angular_lower", "angular_upper",
        "linear_spring", "angular_spring",
    ):
        assert (bits(values[field]) == bits(stored[field])).all(), (stored["name"], field, values[field], stored[field])
    for field in ("kind", "body_a", "body_b"):
        assert values[field] == stored[field], (stored["name"], field)
# The bodies stand where the file puts them, to the bit.
assert (bits(model.initial_rows[:, :3]) == bits([body["position"] for body in file_bodies])).all()
assert list(model.static_slots) == [index for index, body in enumerate(file_bodies) if body["mode"] == 0]
# Both joints lock translation; their rest distances are the file's.
assert len(model.locked[0]) == 2
# The model's set-up step, then the reset's five steps in one call.
assert calls == [(STEP, 10), (float(np.float32(5.0) * np.float32(STEP)), 10)], calls
runtime.stop_preview(root)

# --- started on a posed frame: bound to the rest pose, placed by the pose ---
session = start(FIRST_FRAME + POSED)
model = session.editor_model
slot = {name: index for index, name in enumerate(names)}
placed = model.target_rows.copy()
rows = solver_rows(session)
for name in ("腕", "先"):
    head = armature.matrix_world @ armature.pose.bones[name].head
    expected = np.array((head.x, head.z, head.y)) / IMPORT_SCALE
    # Both bodies sit on their bone's head in the file.
    assert np.abs(rows[slot[name], :3] - expected).max() < 1.0e-4, (name, rows[slot[name], :3], expected)
    assert (bits(rows[slot[name]]) == bits(placed[slot[name]])).all(), name
assert np.abs(placed[slot["先"], :3] - model.initial_rows[slot["先"], :3]).max() > 1.0
# The simulated links were put where the pose has their bones, not left at rest.
assert np.abs(placed[slot["鎖2"], :3] - model.initial_rows[slot["鎖2"], :3]).max() > 0.5
assert np.abs(rows[slot["鎖2"], :3] - placed[slot["鎖2"], :3]).max() < 1.0
# The rigid body objects themselves were not moved for this.
runtime.stop_preview(root)


def play(fps=30, jump=0):
    """Reset on the first frame, then one tick a frame from the first frame on."""
    scene.render.fps = fps
    session = start(FIRST_FRAME)
    model = session.editor_model
    static = model.static_slots
    frames, poses, pulls = [], {}, []
    location = armature.location.copy()
    # The rest pose the bodies are bound to is the one the world was built on.
    rest_armature = armature.matrix_world.copy()
    for frame in range(0, LAST + 1):
        scene.frame_set(FIRST_FRAME + frame)
        if jump and frame == jump:
            armature.location.z += 40.0 * IMPORT_SCALE
            bpy.context.view_layer.update()
        before_calls, before_pulls = len(calls), model.pulled
        session.prepare_step()
        session.world.pending_step_seconds = 1.0 / fps
        assert session.world.step()
        session.apply_step(*session.world.outputs(), present_output=True, update_debug=False)
        assert calls[before_calls:] == [(STEP, 10)] * round(60 / fps), (frame, calls[before_calls:])
        rows = solver_rows(session)
        # The solver holds the matrices it was given, not a conversion of them.
        assert (bits(rows[static]) == bits(model.target_rows[static])).all(), frame
        frames.append(rows)
        pulls.append(model.pulled - before_pulls)
        # A simulated bone is where its body has it: body * initial^-1 * rest.
        for name in ("鎖1", "鎖2"):
            index = slot[name]
            body = np.identity(4)
            body[:3, :3] = rows[index, 3:].reshape(3, 3)
            body[:3, 3] = rows[index, :3]
            initial = np.identity(4)
            initial[:3, :3] = model.initial_rows[index, 3:].reshape(3, 3)
            initial[:3, 3] = model.initial_rows[index, :3]
            skin = from_solver @ body @ np.linalg.inv(initial) @ to_solver
            expected = skin @ np.array(rest_armature @ armature.data.bones[name].matrix_local)
            got = np.array(armature.matrix_world @ armature.pose.bones[name].matrix)
            assert np.abs(got - expected).max() < 1.0e-4, (frame, name, np.abs(got - expected).max())
        poses[frame] = {name: armature.pose.bones[name].matrix.copy() for name in ("鎖1", "鎖2")}
    locked = model.locked
    runtime.stop_preview(root)
    armature.location = location
    scene.render.fps = 30
    bpy.context.view_layer.update()
    return frames, poses, pulls, locked


frames, poses, pulls, locked = play()
assert np.isfinite(np.array(frames)).all()
assert sum(pulls) == 0
# The links are simulated: they swing away from where the pose alone has them.
assert np.abs(frames[LAST][slot["鎖2"], :3] - frames[0][slot["鎖2"], :3]).max() > 0.2

# Same inputs, same bits: stopping a preview leaves the rigid body and joint objects
# exactly as they were, so the next one builds the same world.
again = play()[0]
assert all((bits(first) == bits(second)).all() for first, second in zip(frames, again))

# 60 fps: one step a frame (asserted inside).
play(fps=60)

# A jump of 40 file units: the links are pulled back to within their joints' reach.
jumped, _poses, pulls, locked = play(jump=3)
assert pulls[3] > 0 and sum(pulls[:3]) == 0, pulls
first, second, rest = locked
reach = np.linalg.norm(jumped[3][first, :3] - jumped[3][second, :3], axis=1) - rest
assert (reach <= float(host.FAR_DISTANCE) + 1.0e-3).all(), reach

# A bake walks the same ticks.
settings.physics_bake_start = FIRST_FRAME
settings.physics_bake_end = FIRST_FRAME + LAST
settings.physics_bake_preroll = 0
settings.physics_bake_continuity = "INDEPENDENT"
del calls[:]
job = BakeJob(bpy.context, "FAST")
assert job.session.editor_model is not None
while job.step():
    pass
assert len(calls) == 2 + 2 * (LAST + 1), len(calls)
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

# The other drive and the other DLL do not take this path.
settings.preview_pmx_drive = "STATION"
session = start(FIRST_FRAME)
assert session.editor_model is None and session.world.editor_models == ()
session.prepare_step()
session.world.pending_step_seconds = 1.0 / 30.0
assert session.world.step()
assert calls == [], calls
runtime.stop_preview(root)
settings.preview_pmx_drive = "EDITOR"
settings.preview_solver_target = "MMD"
session = start(FIRST_FRAME)
assert session.editor_model is None and not session.editor_drive
runtime.stop_preview(root)

ffi.Solver.step_raw = original_step_raw
print("PMX_EDITOR_DRIVE_OK")
