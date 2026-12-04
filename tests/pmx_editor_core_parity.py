"""Replay a PMX Editor physics trace through the PMX-target solver, bit for bit.

The trace comes from tests/tools/capture_pmxeditor_trace.py: PMX Editor's own physics
library (PmxNLib.dll), given the model the way the editor gives it, every bone-following
body moved once per tick, every body's matrix read back after every step.

Here the PMX-target DLL is given the same file's values, unconverted: the descriptors
are filled from the PMX fields directly (only reordered into the basis the DLL's
interface uses, which loses nothing), the world scale is 1. Then:

* the bodies as created are compared with the editor's initial matrices;
* the step the editor takes while setting the model up is taken;
* every tick, the bone-following bodies get the trace's matrices through
  set_body_target_basis and the world is stepped with step_raw.

After every step all bodies are compared with the trace: the 12 floats of basis and
origin, bit for bit. Nothing is forced; a difference stays and shows.

This is the solver core only. What Blender does to the values on import (its rigid body
properties have their own ranges) is a separate question and not measured here.

Plain Python, no Blender:
    python tests/pmx_editor_core_parity.py --trace <pxtr> --model <pmx> [--report <json>]
"""

import argparse
import importlib.util
import json
import struct
import sys
from pathlib import Path

import numpy as np


REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tests"))

from tools import pmx_physics  # noqa: E402


def load_ffi():
    # The package imports bpy; the binding itself needs only ctypes.
    spec = importlib.util.spec_from_file_location("physics_ffi", REPO / "mmd_station" / "physics_preview" / "ffi.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def read_trace(path):
    data = Path(path).read_bytes()
    assert data[:4] == b"PXTR", data[:4]
    version, bodies, joints, static_count, steps, steps_per_tick = struct.unpack_from("<6i", data, 4)
    assert version == 2, version
    offset = 28
    gravity = struct.unpack_from("<3f", data, offset)
    fps = struct.unpack_from("<f", data, offset + 12)[0]
    offset += 16
    static = np.frombuffer(data, dtype="<i4", count=static_count, offset=offset).copy()
    offset += 4 * static_count
    modes = np.frombuffer(data, dtype=np.uint8, count=bodies, offset=offset).copy()
    offset += bodies

    def matrices(count):
        nonlocal offset
        block = np.frombuffer(data, dtype="<f4", count=count * 16, offset=offset).reshape(count, 16).copy()
        offset += count * 64
        return block

    initial = matrices(bodies)
    first = matrices(bodies)
    ticks = []
    for _tick in range(steps // steps_per_tick):
        given = matrices(static_count)
        ticks.append((given, [matrices(bodies) for _step in range(steps_per_tick)]))
    assert offset == len(data), (offset, len(data))
    return {
        "bodies": bodies, "joints": joints, "static": static, "modes": modes, "gravity": gravity,
        "fps": fps, "steps_per_tick": steps_per_tick, "initial": initial, "first": first, "ticks": ticks,
    }


def rows(matrices):
    """The editor's row-vector 4x4 matrices as position + basis rows, the solver's layout."""
    out = np.empty((len(matrices), 12), dtype=np.float32)
    out[:, 0:3] = matrices[:, 12:15]
    for row in range(3):
        for column in range(3):
            out[:, 3 + row * 3 + column] = matrices[:, column * 4 + row]
    return out


def bits(values):
    return np.ascontiguousarray(values, dtype=np.float32).view(np.uint32)


def descriptors(ffi, library, bodies, joints):
    """PMX values in the interface's basis: y and z exchanged, angular vectors negated
    with their lower and upper ends exchanged. The DLL undoes exactly this."""

    def swapped(value):
        return ffi.Vec3(value[0], value[2], value[1])

    def angular(value):
        return ffi.Vec3(-value[0], -value[2], -value[1])

    def transform(position, rotation):
        return ffi.Transform(swapped(position), ffi.pmx_euler_to_blender_quaternion(rotation, library=library))

    body_descs = []
    for body in bodies:
        size = body["size"]
        placed = transform(body["position"], body["rotation"])
        body_descs.append(ffi.BodyDesc(
            body["mode"], body["shape"], placed, placed, 1,
            # A box keeps its three half extents; sphere and capsule read x (and y) as stored.
            swapped(size) if body["shape"] == 1 else ffi.Vec3(*size),
            body["mass"], body["linear_damping"], body["angular_damping"], body["restitution"], body["friction"],
            body["group"], body["mask"],
        ))
    joint_descs = []
    count = len(bodies)
    for joint in joints:
        a, b = joint["body_a"], joint["body_b"]
        if not (0 <= a < count and 0 <= b < count):
            a = b = 0
        joint_descs.append(ffi.JointDesc(
            a, b, transform(joint["position"], joint["rotation"]),
            swapped(joint["linear_lower"]), swapped(joint["linear_upper"]),
            angular(joint["angular_upper"]), angular(joint["angular_lower"]),
            swapped(joint["linear_spring"]), swapped(joint["angular_spring"]),
        ))
    return body_descs, joint_descs


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--trace", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--report")
    arguments = parser.parse_args()

    ffi = load_ffi()
    library = ffi.SolverLibrary(target="PMX")
    trace = read_trace(arguments.trace)
    bodies, joints = pmx_physics.read(arguments.model)
    count = len(bodies)
    assert count == trace["bodies"] and len(joints) == trace["joints"], (count, len(joints))
    names = [body["name"] for body in bodies]
    body_descs, joint_descs = descriptors(ffi, library, bodies, joints)
    solver = ffi.Solver(body_descs, joint_descs, 1.0, library=library)
    # The interface takes gravity in Blender's convention: z up, a tenth of the solver's.
    solver.set_gravity((trace["gravity"][0] / 10.0, trace["gravity"][2] / 10.0, trace["gravity"][1] / 10.0))

    def solver_rows():
        return np.frombuffer(solver.basis_transforms(), dtype=np.float32).reshape(count, 12).copy()

    def compare(label, got, expected):
        same = (bits(got) == bits(expected)).all(axis=1)
        error = np.abs(got - expected).max(axis=1)
        return {
            "step": label, "exact": int(same.sum()), "error_max": float(error.max()),
            "error_median": float(np.median(error)), "worst": names[int(np.argmax(error))],
        }, same

    created, created_same = compare("created", solver_rows(), rows(trace["initial"]))
    step_seconds = 1.0 / trace["fps"]
    solver.step_raw(step_seconds, 10)
    results = [compare("setup step", solver_rows(), rows(trace["first"]))[0]]
    targets = (ffi.BasisTransform * len(trace["static"]))()
    target_rows = np.frombuffer(targets, dtype=np.float32).reshape(len(trace["static"]), 12)
    first_difference = None
    step_number = 0
    for given, after in trace["ticks"]:
        target_rows[:] = rows(given)
        for slot, index in enumerate(trace["static"]):
            solver.set_body_target_matrix(int(index), targets[slot])
        for expected in after:
            step_number += 1
            solver.step_raw(step_seconds, 10)
            result, same = compare(step_number, solver_rows(), rows(expected))
            results.append(result)
            if first_difference is None and not same.all():
                first_difference = {
                    "step": step_number, "body": names[int(np.flatnonzero(~same)[0])], "bodies": int((~same).sum()),
                }
    solver.close()

    report = {
        "model": Path(arguments.model).name,
        "trace": Path(arguments.trace).name,
        "library": library.path.name,
        "bodies": count,
        "joints": len(joints),
        "bone_following": int(len(trace["static"])),
        "steps": step_number,
        "steps_per_tick": trace["steps_per_tick"],
        "created": created,
        "bodies_created_differently": [name for name, flag in zip(names, created_same) if not flag][:20],
        "steps_with_every_body_exact": sum(result["exact"] == count for result in results),
        "exact_per_step_min": min(result["exact"] for result in results),
        "error_max": max(result["error_max"] for result in results),
        "first_difference": first_difference,
        "rows": results,
    }
    if arguments.report:
        Path(arguments.report).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print("PMX_EDITOR_CORE_RESULT", json.dumps({key: value for key, value in report.items() if key != "rows"}, ensure_ascii=False))
    assert created["exact"] == count, f"{count - created['exact']} of {count} bodies are created differently"
    assert report["steps_with_every_body_exact"] == len(results), (
        f"{len(results) - report['steps_with_every_body_exact']} of {len(results)} steps differ"
    )
    print("PMX_EDITOR_CORE_OK", len(results))


if __name__ == "__main__":
    main()
