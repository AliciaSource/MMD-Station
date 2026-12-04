"""The native bone evaluator against a MikuMikuDance playback, step by step, without Blender.

For every physics step of a raw trace (tests/tools/capture_mmd_raw_trace.py) the
evaluator is asked for the pose of that step, k / 2 motion frames, continuing from the
step before; the simulated bodies of the previous step are fed back from the trace. The
matrices it gives for the bone-following bodies are compared bit for bit with the motion
states MikuMikuDance wrote.

Not everything can match, and the report says where it does not: MikuMikuDance evaluates
some half-frame steps one unit in the last place after frame + 0.5, on different steps in
every run, and its second-level IK differs in the last place on some steps. The assertion
holds what every capture so far shows: on a typical step at most the bodies below simulated
bones differ.

Plain Python, no Blender:
    python tests/mmd_bone_evaluator_parity.py --trace <mmd_trace.bin> --model <pmx> --motion <vmd>
"""

import argparse
import ctypes
import importlib.util
import json
import struct
from pathlib import Path

import numpy as np


REPO = Path(__file__).resolve().parents[1]
BODY = np.dtype([("values", "<f4", 48), ("activation", "<i4"), ("flags", "<i4")])
KINEMATIC = 2
ROW = 12


def evaluator_class():
    # The package imports bpy; the binding itself needs only ctypes.
    spec = importlib.util.spec_from_file_location(
        "mmd_bone_ffi", REPO / "mmd_station" / "mmd_ik_runtime" / "ffi.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.NativeBoneSolver


def read_trace(path):
    data = Path(path).read_bytes()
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
            # Object 0 of the trace is the ground plane.
            calls.append({"step": before[0], "pre": before[1][1:], "post": bodies[1:]})
    return calls


def bits(values):
    return np.ascontiguousarray(values, dtype=np.float32).view(np.uint32)


def playback(calls):
    """Positive steps from the last physics reset before the long unreset run on."""
    count = max(len(record["pre"]) for record in calls)
    calls = [record for record in calls if len(record["pre"]) == count]
    kinematic = (calls[-1]["pre"]["flags"] & KINEMATIC) != 0
    resets = []
    for index in range(1, len(calls)):
        before, after = calls[index - 1]["post"]["values"], calls[index]["pre"]["values"]
        if ((bits(before[:, 0:12]) != bits(after[:, 0:12])).any(axis=1) & ~kinematic).any():
            resets.append(index)
    edges = resets + [len(calls)]
    start = max(range(len(resets)), key=lambda item: edges[item + 1] - edges[item])
    return kinematic, [record for record in calls[resets[start] : edges[start + 1]] if record["step"] > 0]


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--trace", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--motion", required=True)
    parser.add_argument("--steps", type=int, default=361, help="playback steps to compare")
    parser.add_argument("--report")
    arguments = parser.parse_args()

    kinematic, steps = playback(read_trace(arguments.trace))
    steps = steps[: arguments.steps]
    solver = evaluator_class()(arguments.model, arguments.motion)
    assert solver.rigid_count == len(kinematic), (solver.rigid_count, len(kinematic))
    followers = np.flatnonzero(kinematic)
    buffer = (ctypes.c_float * (solver.rigid_count * ROW))()
    rows = np.frombuffer(buffer, dtype=np.float32).reshape(-1, ROW)
    feedback = (ctypes.c_float * (solver.rigid_count * ROW))()
    feed = np.frombuffer(feedback, dtype=np.float32).reshape(-1, ROW)

    exact = []
    errors = []
    differing = np.zeros((2, len(followers)), dtype=np.int64)
    for index, record in enumerate(steps):
        if index:
            # The evaluator's layout is position then basis; the trace has the basis first.
            previous = steps[index - 1]["post"]["values"]
            feed[:, 0:3] = previous[:, 9:12]
            feed[:, 3:12] = previous[:, 0:9]
            solver.set_external_rigid_matrices_mmd(feedback)
            solver.commit_external()
            solver.evaluate_step(index / 2.0)
        else:
            solver.evaluate(0.0)
        solver.rigid_matrices(buffer)
        got = np.concatenate([rows[followers, 3:12], rows[followers, 0:3]], axis=1)
        expected = record["pre"]["values"][followers, 24:36]
        same = (bits(got) == bits(expected)).all(axis=1)
        exact.append(int(same.sum()))
        errors.append(np.abs(got - expected).max(axis=1))
        differing[index % 2] += ~same
    solver.close()

    errors = np.array(errors)
    total = len(followers)
    whole, half = exact[0::2], exact[1::2]
    report = {
        "trace": str(arguments.trace),
        "steps": len(exact),
        "bone_following_bodies": total,
        "steps_with_every_body_exact": sum(value == total for value in exact),
        "whole_frame_steps_with_every_body_exact": [sum(value == total for value in whole), len(whole)],
        "half_frame_steps_with_every_body_exact": [sum(value == total for value in half), len(half)],
        "exact_per_step_min_median_max": [min(exact), int(np.median(exact)), max(exact)],
        "error_median_p95_p99_max": [
            float(np.median(errors)),
            float(np.percentile(errors, 95)),
            float(np.percentile(errors, 99)),
            float(errors.max()),
        ],
        # Rigid body index in the PMX: steps it differs on, whole frames and half frames.
        "bodies_that_differ": {
            int(followers[slot]): [int(differing[0, slot]), int(differing[1, slot])]
            for slot in np.argsort(-differing.sum(axis=0))
            if differing[:, slot].any()
        },
    }
    if arguments.report:
        Path(arguments.report).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print("MMD_BONE_EVALUATOR_RESULT", json.dumps(report, ensure_ascii=False))
    assert np.median(exact) >= total - 2, report["exact_per_step_min_median_max"]
    print("MMD_BONE_EVALUATOR_OK", report["steps_with_every_body_exact"], len(exact))


if __name__ == "__main__":
    main()
