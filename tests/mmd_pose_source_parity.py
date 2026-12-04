"""The add-on's own pipeline with the MMD pose source against a MikuMikuDance playback.

The model and the motion are imported with mmd_tools; the preview starts on motion
frame 0 with "MMD 原生求值" as the pose source and advances frame by frame the way a
bake does. Nothing of the trace is fed in: the poses come from the native bone
evaluator, the start state from its reset. After every frame all rigid bodies are
compared bit for bit with the raw trace of MikuMikuDance playing the same motion
(tests/tools/capture_mmd_raw_trace.py).

What cannot match is known and reported, not hidden: MikuMikuDance evaluates some
half-frame steps one unit in the last place later than frame + 0.5, differently on every
run, and its second-level IK (the heel chains of the test model) keeps a history the
evaluator reproduces only to that precision. The assertions hold the established
level; the report carries the full picture.

Manual. Environment:
  SPX_MMD_ORACLE_TRACE    raw trace (required)
  SPX_MMD_ORACLE_MOTION   VMD the trace was captured with (required)
  SPX_MMD_ORACLE_TRACE_B  a second capture of the same playback (optional): how far
                          MikuMikuDance is from itself, measured the same way
  SPX_MMD_ORACLE_MODEL    PMX the trace was captured with
  SPX_MMD_ORACLE_FRAMES   last frame to play (default 179)
  SPX_MMD_ORACLE_REPORT   JSON report path
"""

import json
import os
import struct
import sys
import time
from pathlib import Path

import bpy
import numpy as np


REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

import mmd_station
from mmd_station.physics_preview import runtime


MODEL = Path(
    os.environ.get(
        "SPX_MMD_ORACLE_MODEL",
        r"D:\MMD\MEGA\_Alicia模型\Endfield-Rossi\Endfield-RossiVer1.0_by_Alicia\Rossi Ver1.0.pmx",
    )
)
MOTION = Path(os.environ["SPX_MMD_ORACLE_MOTION"])
TRACE = Path(os.environ["SPX_MMD_ORACLE_TRACE"])
TRACE_B = os.environ.get("SPX_MMD_ORACLE_TRACE_B")
REPORT = Path(os.environ.get("SPX_MMD_ORACLE_REPORT", Path(os.environ["TEMP"]) / "mmd_pose_source_parity.json"))
LAST_FRAME = int(os.environ.get("SPX_MMD_ORACLE_FRAMES", "179"))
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
    return np.ascontiguousarray(values, dtype=np.float32).view(np.uint32)


def playback(calls, body_count):
    """Positive steps from the last physics reset before the long unreset run on."""
    calls = [record for record in calls if len(record["pre"]) == body_count]
    kinematic = (calls[-1]["pre"]["flags"] & KINEMATIC) != 0
    resets = []
    for index in range(1, len(calls)):
        before, after = calls[index - 1]["post"]["values"], calls[index]["pre"]["values"]
        if ((bits(before[:, 0:12]) != bits(after[:, 0:12])).any(axis=1) & ~kinematic).any():
            resets.append(index)
    edges = resets + [len(calls)]
    start = max(range(len(resets)), key=lambda item: edges[item + 1] - edges[item])
    return kinematic, [record for record in calls[resets[start] : edges[start + 1]] if record["step"] > 0]


if not hasattr(bpy.types.Scene, "surface_proxy_creator"):
    mmd_station.register()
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
# mmd_tools puts motion frame 0 on Blender frame 1.
FIRST_FRAME = 1
scene.frame_set(FIRST_FRAME)
settings = scene.surface_proxy_creator
settings.preview_solver_target = "MMD"
settings.preview_pose_source = "MMD"
settings.preview_scope = "MODEL"
settings.preview_gravity = (0.0, 0.0, -9.8)
settings.preview_substeps = 10
settings.preview_frequency = 60
for obj in scene.objects:
    if getattr(obj, "mmd_type", "") == "ROOT":
        obj.spx_physics_preview_selected = obj == root
session = runtime.start_preview(bpy.context)[0]
if bpy.app.timers.is_registered(runtime._timer_tick):
    bpy.app.timers.unregister(runtime._timer_tick)
world = session.world
assert session.pose_source is not None and world.mmd_sources == (session.pose_source,)
names = [rigid.name for rigid in session.rigids]
body_count = len(names)


def solver_rows():
    rows = np.frombuffer(world.solver.basis_transforms(), dtype=np.float32).reshape(body_count, 12)
    # Solver order is position then basis; the trace has the basis first.
    return np.concatenate([rows[:, 3:12], rows[:, 0:3]], axis=1)


kinematic, steps = playback(read_trace(TRACE), body_count)
dynamic = ~kinematic
assert [mode == 0 for mode in session.rigid_modes] == kinematic.tolist()
last = min(LAST_FRAME, (len(steps) - 1) // 2)
frames = [solver_rows()]
started = time.perf_counter()
for frame in range(1, last + 1):
    scene.frame_set(FIRST_FRAME + frame)
    session.prepare_step()
    world.pending_step_seconds = 1.0 / fps
    if world.step():
        session.apply_step(*world.outputs(), present_output=True, update_debug=False)
    frames.append(solver_rows())
seconds = time.perf_counter() - started
steps_taken = session.pose_source.steps
runtime.stop_preview(root)

rows = []
ever_different = np.zeros(body_count, dtype=bool)
first_difference = None
for frame, got in enumerate(frames):
    expected = steps[frame * 2]["post"]["values"][:, 0:12]
    same = (bits(got) == bits(expected)).all(axis=1)
    error = np.abs(got - expected).max(axis=1)
    ever_different |= ~same
    if first_difference is None and not same.all():
        index = int(np.flatnonzero(~same)[0])
        first_difference = {"frame": frame, "body": names[index], "kinematic": bool(kinematic[index]), "error": float(error[index])}
    worst = int(np.argmax(error))
    rows.append({
        "frame": frame,
        "exact_bone_following": int(same[kinematic].sum()),
        "exact_simulated": int(same[dynamic].sum()),
        "simulated_error_median": float(np.median(error[dynamic])),
        "simulated_error_p95": float(np.percentile(error[dynamic], 95)),
        "simulated_error_max": float(error[dynamic].max()),
        "worst": names[worst],
    })
report = {
    "model": MODEL.name,
    "motion": MOTION.name,
    "trace": TRACE.name,
    "bodies": body_count,
    "bone_following": int(kinematic.sum()),
    "simulated": int(dynamic.sum()),
    "frames": len(frames),
    "physics_steps": steps_taken,
    "milliseconds_per_frame": seconds / max(last, 1) * 1000,
    "first_difference": first_difference,
    "frames_with_every_body_exact": sum(
        row["exact_bone_following"] + row["exact_simulated"] == body_count for row in rows
    ),
    "bodies_exact_in_every_frame": int((~ever_different).sum()),
    "simulated_exact_in_every_frame": int((~ever_different & dynamic).sum()),
    "simulated_exact_at_the_last_frame": rows[-1]["exact_simulated"],
    "simulated_exact_per_frame_min": min(row["exact_simulated"] for row in rows),
    "simulated_error_max": max(row["simulated_error_max"] for row in rows),
    "simulated_error_median_of_frame_max": float(np.median([row["simulated_error_max"] for row in rows])),
    "simulated_error_median_of_frame_p95": float(np.median([row["simulated_error_p95"] for row in rows])),
    "simulated_error_median_of_frame_median": float(np.median([row["simulated_error_median"] for row in rows])),
    "bodies_that_ever_differ": [name for name, flag in zip(names, ever_different) if flag][:60],
    "rows": rows,
}
if TRACE_B:
    _kinematic_b, steps_b = playback(read_trace(Path(TRACE_B)), body_count)
    medians, p95s, maxima, exact = [], [], [], []
    for frame in range(min(len(frames), (len(steps_b) - 1) // 2 + 1)):
        one = steps[frame * 2]["post"]["values"][:, 0:12]
        two = steps_b[frame * 2]["post"]["values"][:, 0:12]
        error = np.abs(one - two).max(axis=1)[dynamic]
        medians.append(float(np.median(error)))
        p95s.append(float(np.percentile(error, 95)))
        maxima.append(float(error.max()))
        exact.append(int((bits(one) == bits(two)).all(axis=1)[dynamic].sum()))
    report["mikumikudance_against_itself"] = {
        "frames": len(medians),
        "simulated_exact_at_frames_0_1_2_5": [exact[frame] for frame in (0, 1, 2, 5) if frame < len(exact)],
        "simulated_error_max": max(maxima),
        "simulated_error_median_of_frame_max": float(np.median(maxima)),
        "simulated_error_median_of_frame_p95": float(np.median(p95s)),
        "simulated_error_median_of_frame_median": float(np.median(medians)),
    }
REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
print(
    "MMD_POSE_SOURCE_RESULT",
    json.dumps({key: value for key, value in report.items() if key != "rows"}, ensure_ascii=False),
    flush=True,
)
for row in rows:
    if row["frame"] in (0, 1, 2, 5, 10, 30, 60, 90, 120, 150, 179):
        print("MMD_POSE_SOURCE_FRAME", json.dumps(row, ensure_ascii=False), flush=True)

# The established level. Bone-following bodies: at most the two below simulated bones may
# differ on the reset pose, where MikuMikuDance's own idle physics shows through; later a
# handful of second-level IK results differ in the last place.
bone_following = [row["exact_bone_following"] for row in rows]
assert rows[0]["exact_bone_following"] >= int(kinematic.sum()) - 2, rows[0]
assert min(bone_following) >= int(kinematic.sum()) - 6, min(bone_following)
assert np.median(bone_following) >= int(kinematic.sum()) - 2, np.median(bone_following)
# Simulated bodies: MikuMikuDance does not repeat itself bit for bit, so the measure is
# its own spread (about 0.0016 and 0.017 for these two numbers on the recorded motion).
assert report["simulated_error_median_of_frame_median"] <= 0.003, report["simulated_error_median_of_frame_median"]
assert report["simulated_error_median_of_frame_p95"] <= 0.04, report["simulated_error_median_of_frame_p95"]
own = report.get("mikumikudance_against_itself")
if own:
    for key in ("simulated_error_median_of_frame_median", "simulated_error_median_of_frame_p95"):
        assert report[key] <= own[key] * 1.5, (key, report[key], own[key])
print("MMD_POSE_SOURCE_DONE", len(rows))
