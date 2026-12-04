"""Replay PMX Editor's motion view through the add-on's editor host, bit for bit.

tests/pmx_editor_core_parity.py covers the solver core: one body kind moved, one
step. This covers the sequence around it, the way the editor's motion view
(VMDViewForm) runs a playback:

* the model set up and its set-up step;
* the reset: every body placed and stopped, motion cleared, five steps in one call;
* every frame: the bone-following bodies placed, the frame's steps, PullFarBodys.

The model moves as one rigid piece that turns and sways; at ``--jump-tick`` it jumps
far enough that the simulated bodies are left behind and PullFarBodys has work to do.
The matrices are computed here, written to a drive file, and given unchanged to
both sides: PMX Editor's own physics library (PmxNLib.dll, run by
tests/tools/capture_pmxeditor_trace.py on a desktop of its own) and the PMX-target
DLL driven by mmd_station/physics_preview/pmx_editor_host.py, the code the add-on
runs. After the set-up step, after the reset and at the end of every frame all
bodies are compared: the 12 floats of basis and origin, bit for bit, and the number
of bodies PullFarBodys moved.

Plain Python, no Blender; needs a PMX Editor 0.2.5.4 folder:
    python tests/pmx_editor_host_parity.py --editor <PE folder> --model <pmx>
        [--ticks 240] [--steps-per-tick 2] [--jump-tick 120] [--work <folder>] [--report <json>]
"""

import argparse
import importlib.util
import json
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np


REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tests"))

import pmx_editor_core_parity as core  # noqa: E402
from tools import pmx_physics  # noqa: E402


def load_host():
    # The package imports bpy; the host itself needs only numpy.
    path = REPO / "mmd_station" / "physics_preview" / "pmx_editor_host.py"
    spec = importlib.util.spec_from_file_location("pmx_editor_host", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def editor_matrices(rows):
    """Solver rows as the editor's row-vector 4x4 matrices."""
    out = np.zeros((len(rows), 16), dtype=np.float32)
    for row in range(3):
        for column in range(3):
            out[:, column * 4 + row] = rows[:, 3 + row * 3 + column]
    out[:, 12:15] = rows[:, 0:3]
    out[:, 15] = 1.0
    return out


def motion(tick, jump_tick, count):
    """The whole model's transform since the rest pose at a tick, per body."""
    angle = 0.3 + 0.6 * np.sin(2.0 * np.pi * tick / 90.0)
    skin = np.identity(4)
    skin[0, 0] = skin[2, 2] = np.cos(angle)
    skin[0, 2] = np.sin(angle)
    skin[2, 0] = -np.sin(angle)
    skin[:3, 3] = (
        1.0 + 2.0 * np.sin(2.0 * np.pi * tick / 120.0),
        2.0 + 0.5 * np.sin(2.0 * np.pi * tick / 45.0),
        3.0 + 1.0 * np.sin(2.0 * np.pi * tick / 150.0),
    )
    if jump_tick and tick >= jump_tick:
        skin[:3, 3] += (0.0, 0.0, 40.0)
    return np.broadcast_to(skin, (count, 4, 4))


def read_trace(path):
    data = Path(path).read_bytes()
    assert data[:4] == b"PXTR", data[:4]
    version, bodies, joints, static_count, steps, steps_per_tick, reset_steps = struct.unpack_from("<7i", data, 4)
    assert version == 3, version
    offset = 32 + 16
    static = np.frombuffer(data, dtype="<i4", count=static_count, offset=offset).copy()
    offset += 4 * static_count + bodies

    def matrices():
        nonlocal offset
        block = np.frombuffer(data, dtype="<f4", count=bodies * 16, offset=offset).reshape(bodies, 16).copy()
        offset += bodies * 64
        return block

    trace = {
        "bodies": bodies, "joints": joints, "static": static, "steps_per_tick": steps_per_tick,
        "reset_steps": reset_steps, "gravity": struct.unpack_from("<3f", data, 32),
        "initial": matrices(), "first": matrices(), "reset": matrices(), "ticks": [],
    }
    for _tick in range(steps // steps_per_tick):
        offset += bodies * 64 * steps_per_tick
        pulled = struct.unpack_from("<i", data, offset)[0]
        offset += 4
        trace["ticks"].append((pulled, matrices()))
    assert offset == len(data), (offset, len(data))
    return trace


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--editor", required=True, help="PMX Editor folder (holds Lib)")
    parser.add_argument("--model", required=True)
    parser.add_argument("--ticks", type=int, default=240)
    parser.add_argument("--steps-per-tick", type=int, default=2)
    parser.add_argument("--jump-tick", type=int, default=120)
    parser.add_argument("--gravity", type=float, default=9.8)
    parser.add_argument("--work", help="folder for the drive file and the trace; a temporary one otherwise")
    parser.add_argument("--report")
    arguments = parser.parse_args()

    ffi = core.load_ffi()
    host = load_host()
    library = ffi.SolverLibrary(target="PMX")
    bodies, joints = pmx_physics.read(arguments.model)
    count = len(bodies)
    names = [body["name"] for body in bodies]
    body_descs, joint_descs = core.descriptors(ffi, library, bodies, joints)
    solver = ffi.Solver(body_descs, joint_descs, 1.0, library=library)
    solver.set_gravity((0.0, 0.0, -arguments.gravity))
    model = host.EditorModel(
        [body["mode"] for body in bodies],
        host.locked_joints(
            [body["position"] for body in bodies],
            [
                (joint["kind"], joint["body_a"], joint["body_b"], joint["position"],
                 joint["linear_lower"], joint["linear_upper"])
                for joint in joints
            ],
        ),
    )
    model.bind(solver, 0)
    static = model.static_slots

    # The drive: the reset's matrices for every body, then every tick's for the
    # bone-following ones, exactly the floats the host is given below.
    reset_rows = np.empty((count, 12), dtype=np.float32)
    host.placed_rows(model.initial_rows, motion(0, arguments.jump_tick, count), reset_rows)
    tick_rows = np.empty((arguments.ticks, count, 12), dtype=np.float32)
    for tick in range(1, arguments.ticks + 1):
        host.placed_rows(model.initial_rows, motion(tick, arguments.jump_tick, count), tick_rows[tick - 1])

    with tempfile.TemporaryDirectory() as temporary:
        work = Path(arguments.work) if arguments.work else Path(temporary)
        work.mkdir(parents=True, exist_ok=True)
        drive_path = work / "host_drive.pxdr"
        trace_path = work / "host_trace.pxtr"
        with open(drive_path, "wb") as stream:
            stream.write(b"PXDR")
            stream.write(struct.pack(
                "<7i", 1, count, len(static), arguments.ticks, arguments.steps_per_tick, host.RESET_STEPS, 1,
            ))
            stream.write(editor_matrices(reset_rows).tobytes())
            for rows in tick_rows:
                stream.write(editor_matrices(rows[static]).tobytes())
        capture = subprocess.run(
            [
                sys.executable, str(REPO / "tests" / "tools" / "capture_pmxeditor_trace.py"),
                "--editor", arguments.editor, "--model", arguments.model, "--output", str(trace_path),
                "--drive", str(drive_path), "--gravity", repr(arguments.gravity),
            ],
            capture_output=True, text=True,
        )
        print(capture.stdout.strip())
        assert capture.returncode == 0 and "PMX_EDITOR_TRACE_CAPTURED" in capture.stdout, capture.stderr
        trace = read_trace(trace_path)
    assert trace["bodies"] == count and (trace["static"] == static).all()

    def solver_rows():
        return np.frombuffer(solver.basis_transforms(), dtype=np.float32).reshape(count, 12).copy()

    def compare(label, expected):
        got = solver_rows()
        expected = core.rows(expected)
        same = (core.bits(got) == core.bits(expected)).all(axis=1)
        error = np.abs(got - expected).max(axis=1)
        return {
            "at": label, "exact": int(same.sum()), "error_max": float(error.max()),
            "worst": names[int(np.argmax(error))],
        }

    results = [compare("created", trace["initial"])]
    host.set_up(solver)
    results.append(compare("set-up step", trace["first"]))
    model.target_rows[:] = reset_rows
    host.reset(solver, [model])
    results.append(compare("reset", trace["reset"]))
    pulls_differ = 0
    pulled_total = 0
    for tick, (pulled, expected) in enumerate(trace["ticks"], 1):
        model.target_rows[static] = tick_rows[tick - 1][static]
        model.place_static(solver)
        before = model.pulled
        host.tick(solver, [model], arguments.steps_per_tick)
        pulled_total += pulled
        pulls_differ += (model.pulled - before) != pulled
        results.append(compare(tick, expected))
    solver.close()

    differing = [result for result in results if result["exact"] != count]
    report = {
        "model": Path(arguments.model).name,
        "library": library.path.name,
        "bodies": count,
        "joints": len(joints),
        "bone_following": int(len(static)),
        "locked_joints": int(len(model.locked[0])),
        "ticks": arguments.ticks,
        "steps_per_tick": arguments.steps_per_tick,
        "reset_steps": trace["reset_steps"],
        "bodies_pulled_by_the_editor": pulled_total,
        "bodies_pulled_here": int(model.pulled),
        "ticks_with_another_pull_count": int(pulls_differ),
        "compared": len(results),
        "compared_with_every_body_exact": len(results) - len(differing),
        "exact_min": min(result["exact"] for result in results),
        "error_max": max(result["error_max"] for result in results),
        "first_difference": differing[0] if differing else None,
        "rows": results,
    }
    if arguments.report:
        Path(arguments.report).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print("PMX_EDITOR_HOST_RESULT", json.dumps({key: value for key, value in report.items() if key != "rows"}, ensure_ascii=False))
    assert not differing, f"{len(differing)} of {len(results)} comparisons differ, first {differing[0]}"
    assert not pulls_differ and pulled_total == model.pulled
    assert not arguments.jump_tick or pulled_total > 0, "the jump did not make PullFarBodys act"
    print("PMX_EDITOR_HOST_OK", arguments.ticks, pulled_total)


if __name__ == "__main__":
    main()
