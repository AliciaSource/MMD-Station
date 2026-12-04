"""PMX Editor drive through Blender, against the PMX exported from that scene.

A model is imported, a motion is put on it, and the scene is exported with mmd_tools:
that file is what PMX Editor would be shown. The physics preview then runs with the
PMX Editor DLL in the "PMX Editor motion view" drive, started on the first frame
and advanced one frame at a time. What it gives the solver is recorded: where it
puts every body at the reset, where it puts the bone-following bodies every frame.

The recorded matrices go, unchanged, to PMX Editor's own physics library
(PmxNLib.dll), which is given the exported file and run the way the editor's motion
view plays (tests/tools/capture_pmxeditor_trace.py). Compared bit for bit, every
body:

* the world as created (the add-on's values and order against the exported file),
  after an earlier preview has run and stopped on the same scene;
* after the model's set-up step and after the reset;
* at the end of every frame, and the number of bodies PullFarBodys moved.

The exported file's rigid bodies and joints are also compared field by field with
the values the add-on computed, so that a difference in the created world names its
field.

What this does not cover: the bone poses themselves. PMX Editor evaluates a motion
with its own code; here the poses are Blender's, on both sides.

Run in Blender:
    SPX_PMX_EDITOR          PMX Editor 0.2.5.4 folder
    SPX_PMX_PARITY_MODEL    PMX file
    SPX_PMX_PARITY_MOTION   VMD file (optional; without it only the armature moves)
    SPX_PMX_PARITY_FRAMES   frames to play (120)
    SPX_PMX_PARITY_FPS      scene frame rate, 30 or 60 (30)
    SPX_PMX_PARITY_JUMP     frame at which the armature object jumps 40 file units,
                            so that PullFarBodys acts (0: never)
    SPX_PMX_PARITY_WORK     folder for the exported file, the drive and the trace
    SPX_PMX_PARITY_REPORT   JSON report (optional)
"""

import json
import os
import struct
import subprocess
import sys
from pathlib import Path

import bpy
import numpy as np


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "tests"))

import mmd_station
from mmd_station.physics_preview import pmx_editor_host as host
from mmd_station.physics_preview import pmx_export, runtime
import pmx_editor_core_parity as core
import pmx_editor_host_parity as plain
from tools import pmx_physics


if not hasattr(bpy.types.Scene, "surface_proxy_creator"):
    mmd_station.register()

EDITOR = Path(os.environ["SPX_PMX_EDITOR"])
MODEL = Path(os.environ["SPX_PMX_PARITY_MODEL"])
MOTION = os.environ.get("SPX_PMX_PARITY_MOTION")
FRAMES = int(os.environ.get("SPX_PMX_PARITY_FRAMES", "120"))
FPS = int(os.environ.get("SPX_PMX_PARITY_FPS", "30"))
JUMP = int(os.environ.get("SPX_PMX_PARITY_JUMP", "0"))
WORK = Path(os.environ["SPX_PMX_PARITY_WORK"])
REPORT = os.environ.get("SPX_PMX_PARITY_REPORT")
GRAVITY = 9.8
IMPORT_SCALE = 0.08
FIRST_FRAME = 1
WORK.mkdir(parents=True, exist_ok=True)

bpy.ops.mmd_tools.import_model(
    filepath=str(MODEL),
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
if MOTION:
    motion = Path(MOTION)
    bpy.ops.mmd_tools.import_vmd(
        files=[{"name": motion.name}],
        directory=str(motion.parent),
        scale=IMPORT_SCALE,
        margin=0,
        update_scene_settings=True,
    )
scene.render.fps = FPS
scene.render.fps_base = 1.0
scene.frame_set(FIRST_FRAME)

# The file PMX Editor would be shown.
exported = WORK / "exported.pmx"
assert bpy.ops.mmd_tools.export_pmx(
    filepath=str(exported),
    scale=1.0 / IMPORT_SCALE,
    copy_textures_mode="NONE",
    fix_bone_order=False,
    log_level="ERROR",
) == {"FINISHED"}
file_bodies, file_joints = pmx_physics.read(exported)
scene.frame_set(FIRST_FRAME)

settings = scene.surface_proxy_creator
settings.mmd_root = root
settings.preview_scope = "MODEL"
settings.preview_solver_target = "PMX"
settings.preview_pmx_drive = "EDITOR"
settings.preview_gravity = (0.0, 0.0, -GRAVITY)
settings.preview_substeps = 10
settings.preview_frequency = 60
settings.preview_update_rigids = False
for obj in scene.objects:
    if getattr(obj, "mmd_type", "") == "ROOT":
        obj.spx_physics_preview_selected = obj == root


def start():
    session = runtime.start_preview(bpy.context)[0]
    if bpy.app.timers.is_registered(runtime._timer_tick):
        bpy.app.timers.unregister(runtime._timer_tick)
    return session


# A preview that ran before, with the rigid body objects shown moving, must leave the
# scene as the exported file describes it.
settings.preview_update_rigids = True
session = start()
for frame in range(1, 6):
    scene.frame_set(FIRST_FRAME + frame)
    session.prepare_step()
    session.world.pending_step_seconds = 1.0 / FPS
    assert session.world.step()
    session.apply_step(*session.world.outputs(), present_output=True, update_debug=True)
runtime.stop_preview(root)
settings.preview_update_rigids = False
scene.frame_set(FIRST_FRAME)

session = start()
world, model = session.world, session.editor_model
assert model is not None and world.editor_models == (model,)
count = len(session.rigids)
names = [rigid.mmd_rigid.name_j or rigid.name for rigid in session.rigids]
static = model.static_slots


def solver_rows():
    return np.frombuffer(world.solver.basis_transforms(), dtype=np.float32).reshape(count, 12).copy()


# The add-on's values for the file's fields, exactly as the file stores them.
scale = 1.0 / IMPORT_SCALE
body_indices = {obj: index for index, obj in enumerate(session.rigids)}
body_values = [pmx_export.rigid_values(obj, scale) for obj in session.rigids]
joint_values = [pmx_export.joint_values(obj, scale, body_indices) for obj in session.joints]


def same_float(first, second):
    return np.array_equal(
        np.asarray(first, dtype=np.float32).view(np.uint32), np.asarray(second, dtype=np.float32).view(np.uint32)
    )


def field_differences(here, there, fields):
    counts = {}
    for mine, theirs in zip(here, there):
        for field in fields:
            a, b = mine[field], theirs[field]
            equal = same_float(a, b) if isinstance(b, (float, tuple)) else a == b
            if not equal:
                counts[field] = counts.get(field, 0) + 1
    return counts


body_fields = (
    "position", "rotation", "size", "mode", "shape", "group", "mask", "mass",
    "linear_damping", "angular_damping", "restitution", "friction",
)
joint_fields = (
    "kind", "body_a", "body_b", "position", "rotation", "linear_lower", "linear_upper",
    "angular_lower", "angular_upper", "linear_spring", "angular_spring",
)
assert len(file_bodies) == count and len(file_joints) == len(joint_values), (
    len(file_bodies), count, len(file_joints), len(joint_values),
)
order_matches = [body["name"] for body in file_bodies] == names
body_differences = field_differences(body_values, file_bodies, body_fields)
joint_differences = field_differences(joint_values, file_joints, joint_fields)

reset_rows = model.target_rows.copy()
after_reset = solver_rows()
initial_rows = model.initial_rows.copy()
tick_rows = np.empty((FRAMES, count, 12), dtype=np.float32)
frames = []
pulls = []
steps_per_frame = round(60 / FPS)
for frame in range(1, FRAMES + 1):
    scene.frame_set(FIRST_FRAME + frame)
    if JUMP and frame == JUMP:
        armature.location.z += 40.0 * IMPORT_SCALE
        bpy.context.view_layer.update()
    session.prepare_step()
    tick_rows[frame - 1] = model.target_rows
    before = model.pulled
    world.pending_step_seconds = 1.0 / FPS
    assert world.step()
    pulls.append(model.pulled - before)
    session.apply_step(*world.outputs(), present_output=True, update_debug=False)
    frames.append(solver_rows())
runtime.stop_preview(root)

drive_path = WORK / "export_drive.pxdr"
trace_path = WORK / "export_trace.pxtr"
with open(drive_path, "wb") as stream:
    stream.write(b"PXDR")
    stream.write(struct.pack("<7i", 1, count, len(static), FRAMES, steps_per_frame, host.RESET_STEPS, 1))
    stream.write(plain.editor_matrices(reset_rows).tobytes())
    for rows in tick_rows:
        stream.write(plain.editor_matrices(rows[static]).tobytes())
capture = subprocess.run(
    [
        sys.executable, str(PROJECT_ROOT / "tests" / "tools" / "capture_pmxeditor_trace.py"),
        "--editor", str(EDITOR), "--model", str(exported), "--output", str(trace_path),
        "--drive", str(drive_path), "--gravity", repr(GRAVITY),
    ],
    capture_output=True, text=True,
)
print(capture.stdout.strip())
assert capture.returncode == 0 and "PMX_EDITOR_TRACE_CAPTURED" in capture.stdout, capture.stderr
trace = plain.read_trace(trace_path)
assert trace["bodies"] == count and (trace["static"] == static).all()


def compare(label, got, expected):
    expected = core.rows(expected)
    same = (core.bits(got) == core.bits(expected)).all(axis=1)
    error = np.abs(got - expected).max(axis=1)
    return {
        "at": label, "exact": int(same.sum()), "error_max": float(error.max()),
        "worst": names[int(np.argmax(error))],
    }


results = [
    compare("created", initial_rows, trace["initial"]),
    compare("reset", after_reset, trace["reset"]),
]
for frame, (rows, (_pulled, expected)) in enumerate(zip(frames, trace["ticks"]), 1):
    results.append(compare(frame, rows, expected))
editor_pulls = [pulled for pulled, _expected in trace["ticks"]]
differing = [result for result in results if result["exact"] != count]
moved = float(np.abs(frames[-1][:, :3] - initial_rows[:, :3]).max())
report = {
    "model": MODEL.name,
    "motion": Path(MOTION).name if MOTION else None,
    "blender": bpy.app.version_string,
    "bodies": count,
    "joints": len(joint_values),
    "bone_following": int(len(static)),
    "locked_joints": int(len(model.locked[0])),
    "frames": FRAMES,
    "fps": FPS,
    "steps_per_frame": steps_per_frame,
    "body_order_matches_the_file": order_matches,
    "body_fields_differing_from_the_file": body_differences,
    "joint_fields_differing_from_the_file": joint_differences,
    "bodies_pulled_by_the_editor": int(sum(editor_pulls)),
    "bodies_pulled_here": int(sum(pulls)),
    "largest_displacement": moved,
    "compared": len(results),
    "compared_with_every_body_exact": len(results) - len(differing),
    "exact_min": min(result["exact"] for result in results),
    "error_max": max(result["error_max"] for result in results),
    "first_difference": differing[0] if differing else None,
    "rows": results,
}
if REPORT:
    Path(REPORT).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
print("PMX_EDITOR_EXPORT_RESULT", json.dumps({key: value for key, value in report.items() if key != "rows"}, ensure_ascii=False))
assert order_matches, "the bodies are not in the exported file's order"
assert not body_differences and not joint_differences, (body_differences, joint_differences)
assert not differing, f"{len(differing)} of {len(results)} comparisons differ, first {differing[0]}"
assert editor_pulls == pulls
assert not JUMP or sum(pulls) > 0, "the jump did not make PullFarBodys act"
assert moved > 1.0, "nothing moved"
print("PMX_EDITOR_EXPORT_OK", FRAMES, sum(pulls))
