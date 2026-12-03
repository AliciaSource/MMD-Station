"""Measure how far the add-on's own pipeline is from a MikuMikuDance playback.

The same model and motion are imported with mmd_tools; the preview session then advances
frame by frame the way a bake does (frame_set, prepare_step, one step of 1 / fps,
apply_step).  Every rigid body is compared with the raw trace of MikuMikuDance playing
the same motion (tests/tools/capture_mmd_raw_trace.py).  mmd_tools puts motion frame 0 on
Blender frame 1; the rigid bodies are moved to that pose before the preview starts, which
is where MikuMikuDance's own reset puts them.

Nothing here is bit exact: Blender evaluates the motion and the IK, and two runs of
MikuMikuDance itself differ.  The probe reports sizes, it asserts nothing about them.

Manual.  Environment:
  SPX_MMD_ORACLE_TRACE    raw trace (required)
  SPX_MMD_ORACLE_MOTION   VMD the trace was captured with (required)
  SPX_MMD_ORACLE_MODEL    PMX the trace was captured with
  SPX_MMD_ORACLE_DLL      another build of the solver (optional)
  SPX_MMD_ORACLE_FRAMES   last frame to play (default 180)
  SPX_MMD_ORACLE_REPORT   JSON report path
"""

import json
import os
import struct
import sys
from pathlib import Path

import bpy
import numpy as np


REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

import mmd_station
from mmd_station.physics_preview import ffi, runtime


MODEL = Path(
    os.environ.get(
        "SPX_MMD_ORACLE_MODEL",
        r"D:\MMD\MEGA\_Alicia模型\Endfield-Rossi\Endfield-RossiVer1.0_by_Alicia\Rossi Ver1.0.pmx",
    )
)
MOTION = Path(os.environ["SPX_MMD_ORACLE_MOTION"])
TRACE = Path(os.environ["SPX_MMD_ORACLE_TRACE"])
REPORT = Path(os.environ.get("SPX_MMD_ORACLE_REPORT", Path(os.environ["TEMP"]) / "mmd_end_to_end.json"))
LAST_FRAME = int(os.environ.get("SPX_MMD_ORACLE_FRAMES", "180"))
BODY = np.dtype([("values", "<f4", 48), ("activation", "<i4"), ("flags", "<i4")])
KINEMATIC = 2


def read_trace(path):
    data = path.read_bytes()
    offset = 0
    calls = []
    pending = {}
    while offset < len(data):
        magic, version, call, phase, count, step_bits, _max, _fixed = struct.unpack_from("<8I", data, offset)
        offset += 32
        assert magic == 0x5442524D and version == 2, (magic, version)
        bodies = np.frombuffer(data, dtype=BODY, count=count, offset=offset).copy()
        offset += count * BODY.itemsize
        step = struct.unpack("<f", struct.pack("<I", step_bits))[0]
        if phase == 0:
            pending[call] = (step, bodies)
        elif call in pending:
            before = pending.pop(call)
            calls.append({"call": call, "step": before[0], "pre": before[1][1:], "post": bodies[1:]})
    return calls


def bits(values):
    return np.ascontiguousarray(values).view(np.uint32)


def playback(calls, body_count):
    """Positive steps from the last reset before the long unreset run on."""
    calls = [record for record in calls if len(record["pre"]) == body_count]
    kinematic = (calls[-1]["pre"]["flags"] & KINEMATIC) != 0
    resets = []
    for index in range(1, len(calls)):
        before, after = calls[index - 1]["post"]["values"], calls[index]["pre"]["values"]
        rewritten = (bits(before[:, 0:12]) != bits(after[:, 0:12])).any(axis=1) & ~kinematic
        if rewritten.any():
            resets.append(index)
    # The longest stretch without a reset is the playback.
    edges = resets + [len(calls)]
    start = max(range(len(resets)), key=lambda item: edges[item + 1] - edges[item])
    steps = [record for record in calls[resets[start] : edges[start + 1]] if record["step"] > 0]
    return kinematic, calls[resets[start]], steps


if not hasattr(bpy.types.Scene, "surface_proxy_creator"):
    mmd_station.register()
if os.environ.get("SPX_MMD_ORACLE_DLL"):
    ffi._DEFAULT_LIBRARIES["MMD"] = ffi.SolverLibrary(path=os.environ["SPX_MMD_ORACLE_DLL"], target="MMD")
library = ffi.default_library("MMD")

bpy.ops.mmd_tools.import_model(
    filepath=str(MODEL),
    types={"ARMATURE", "PHYSICS"},
    scale=0.08,
    clean_model=False,
    remove_doubles=False,
    fix_bone_order=False,
    rename_bones=False,
)
scene = bpy.context.scene
root = next(obj for obj in scene.objects if getattr(obj, "mmd_type", "") == "ROOT")
root["import_folder"] = str(MODEL.parent.resolve())
bpy.ops.object.select_all(action="DESELECT")
root.select_set(True)
bpy.context.view_layer.objects.active = root
bpy.ops.mmd_tools.import_vmd(
    files=[{"name": MOTION.name}],
    directory=str(MOTION.parent),
    scale=0.08,
    margin=0,
    update_scene_settings=True,
)
fps = scene.render.fps / scene.render.fps_base
# Motion frame 0.
FIRST_FRAME = 1
scene.frame_set(FIRST_FRAME)
settings = scene.surface_proxy_creator
settings.preview_solver_target = "MMD"
settings.preview_scope = "MODEL"
settings.preview_gravity = (0.0, 0.0, -9.8)
settings.preview_substeps = 10
settings.preview_frequency = 60
for obj in scene.objects:
    if getattr(obj, "mmd_type", "") == "ROOT":
        obj.spx_physics_preview_selected = obj == root
assert bpy.ops.surface_proxy.align_mmd_physics_to_pose() == {"FINISHED"}
session = runtime.start_preview(bpy.context)[0]
if bpy.app.timers.is_registered(runtime._timer_tick):
    bpy.app.timers.unregister(runtime._timer_tick)
world = session.world
body_count = len(session.rigids)
names = [rigid.name for rigid in session.rigids]


def solver_rows():
    rows = np.empty((body_count, 12), dtype=np.float32)
    for index, transform in enumerate(world.solver.basis_transforms()):
        rows[index, :9] = transform.basis_row_major[:]
        rows[index, 9:] = (transform.position.x, transform.position.y, transform.position.z)
    return rows


kinematic, reset_call, steps = playback(read_trace(TRACE), body_count)
dynamic = ~kinematic
frames = [solver_rows()]
for frame in range(1, LAST_FRAME + 1):
    scene.frame_set(FIRST_FRAME + frame)
    session.prepare_step()
    world.pending_step_seconds = 1.0 / fps
    if world.step():
        session.apply_step(*world.outputs(), present_output=True, update_debug=False)
    frames.append(solver_rows())
frames = np.array(frames)
runtime.stop_preview(root)

steps_per_frame = round(60.0 / fps)
expected_start = reset_call["pre"]["values"][:, 0:12]
posts = np.array([record["post"]["values"][:, 0:12] for record in steps])


def expected_index(frame, shift):
    return frame * steps_per_frame - 1 + shift


# Which recorded step is frame N is not known beforehand: take the shift with the closest
# bone-following bodies.
usable = range(5, min(LAST_FRAME, (len(posts) - 6) // steps_per_frame))
shifts = {}
for shift in range(-4, 5):
    # Median over the bodies: a few of them hang on IK chains, which Blender solves differently.
    errors = [
        np.median(np.abs(frames[frame][kinematic, 9:] - posts[expected_index(frame, shift)][kinematic, 9:]).max(axis=1))
        for frame in usable
    ]
    shifts[shift] = float(np.mean(errors))
shift = min(shifts, key=shifts.get)

rows = []
for frame in range(1, LAST_FRAME + 1):
    index = expected_index(frame, shift)
    if not 0 <= index < len(posts):
        break
    difference = np.abs(frames[frame][:, 9:] - posts[index][:, 9:]).max(axis=1)
    worst = int(np.argmax(np.where(dynamic, difference, -1.0)))
    worst_kinematic = int(np.argmax(np.where(kinematic, difference, -1.0)))
    rows.append({
        "frame": frame,
        "kinematic_max": float(difference[kinematic].max()),
        "kinematic_mean": float(difference[kinematic].mean()),
        "kinematic_worst": names[worst_kinematic],
        "kinematic_median": float(np.median(difference[kinematic])),
        "dynamic_max": float(difference[dynamic].max()),
        "dynamic_mean": float(difference[dynamic].mean()),
        "dynamic_median": float(np.median(difference[dynamic])),
        "dynamic_worst": names[worst],
    })
start_difference = np.abs(frames[0][:, 9:] - expected_start[:, 9:]).max(axis=1)
kinematic_error = np.array([
    np.abs(frames[row["frame"]][kinematic, 9:] - posts[expected_index(row["frame"], shift)][kinematic, 9:]).max(axis=1)
    for row in rows
])
kinematic_names = [name for name, flag in zip(names, kinematic) if flag]
by_body = sorted(zip(kinematic_error.max(axis=0).tolist(), kinematic_names), reverse=True)
report = {
    "model": MODEL.name,
    "motion": MOTION.name,
    "library": library.path.name,
    "fps": fps,
    "bodies": body_count,
    "kinematic_bodies": int(kinematic.sum()),
    "frames_compared": len(rows),
    "step_shift": shift,
    "kinematic_error_by_shift": shifts,
    "start": {
        "kinematic_max": float(start_difference[kinematic].max()),
        "dynamic_max": float(start_difference[dynamic].max()),
        "dynamic_worst": names[int(np.argmax(np.where(dynamic, start_difference, -1.0)))],
    },
    "kinematic_max": max(row["kinematic_max"] for row in rows),
    "kinematic_median_of_frame_max": float(np.median([row["kinematic_max"] for row in rows])),
    "dynamic_max": max(row["dynamic_max"] for row in rows),
    "dynamic_median_of_frame_max": float(np.median([row["dynamic_max"] for row in rows])),
    "dynamic_median_of_frame_mean": float(np.median([row["dynamic_mean"] for row in rows])),
    "kinematic_median_of_frame_median": float(np.median([row["kinematic_median"] for row in rows])),
    "dynamic_median_of_frame_median": float(np.median([row["dynamic_median"] for row in rows])),
    "worst_kinematic_bodies": by_body[:8],
    "rows": rows,
}
REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
print(
    "MMD_END_TO_END_RESULT",
    json.dumps({key: value for key, value in report.items() if key != "rows"}, ensure_ascii=False),
    flush=True,
)
for row in rows:
    if row["frame"] in (1, 2, 5, 10, 30, 60, 90, 120, 150, 180):
        print("MMD_END_TO_END_FRAME", json.dumps(row, ensure_ascii=False), flush=True)
print("MMD_END_TO_END_DONE", len(rows))
