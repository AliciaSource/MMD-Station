"""Replay a continuous MikuMikuDance physics trace through the MMD-target solver, bit for bit.

The trace comes from MikuMikuDance 9.32 x64 with a hook on
btDiscreteDynamicsWorld::stepSimulation: every call stores each body's full state
before and after.  Here every call is replayed in order:

* bone-following bodies get MikuMikuDance's motion state for that call, through the
  solver's own set_body_target_basis;
* a dynamic body is touched only where MikuMikuDance itself rewrote it between two
  calls (its physics resets while not playing); those states are copied in;
* everything else is left to evolve on its own, so any drift stays and is reported.

After each call all bodies' 12 transform floats are compared bit for bit, and then the
solver's own record of every call (same hook, same format) is compared field by field:
interpolation transform, motion state, velocities, activation state and collision flags.

Manual test.  Environment:
  SPX_MMD_ORACLE_TRACE   raw trace (required)
  SPX_MMD_ORACLE_MODEL   PMX the trace was captured with
  SPX_MMD_ORACLE_DLL     another build of the solver (optional, same file name)
  SPX_MMD_ORACLE_REPORT  JSON report path
  SPX_MMD_ORACLE_REINSERT  1 for traces captured with MMD_RAW_TRACE_CONTROLLED=1
"""

import ctypes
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
TRACE = Path(os.environ["SPX_MMD_ORACLE_TRACE"])
REPORT = Path(os.environ.get("SPX_MMD_ORACLE_REPORT", Path(os.environ["TEMP"]) / "mmd_raw_continuous.json"))
HOOK = REPO / "tests" / "tools" / "bin" / "mmd_raw_replay_hook.dll"
BODY = np.dtype([("values", "<f4", 48), ("activation", "<i4"), ("flags", "<i4")])
KINEMATIC = 2


def read_trace(path):
    data = path.read_bytes()
    offset = 0
    calls = []
    pending = {}
    while offset < len(data):
        magic, version, call, phase, count, step_bits, max_substeps, _fixed = struct.unpack_from(
            "<8I", data, offset
        )
        offset += 32
        assert magic == 0x5442524D and version == 2, (magic, version)
        bodies = np.frombuffer(data, dtype=BODY, count=count, offset=offset).copy()
        offset += count * BODY.itemsize
        step = struct.unpack("<f", struct.pack("<I", step_bits))[0]
        if phase == 0:
            pending[call] = (step, max_substeps, bodies)
        elif call in pending:
            before = pending.pop(call)
            calls.append({"call": call, "step": before[0], "max": before[1], "pre": before[2], "post": bodies})
    return calls


def find_vtable_rva(path, class_name):
    """RVA of a class's vtable in a PE image, found through its RTTI."""
    data = Path(path).read_bytes()
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    coff = pe + 4
    section_count = struct.unpack_from("<H", data, coff + 2)[0]
    optional_size = struct.unpack_from("<H", data, coff + 16)[0]
    optional = coff + 20
    image_base = struct.unpack_from("<Q", data, optional + 24)[0]
    sections = []
    for index in range(section_count):
        entry = optional + optional_size + index * 40
        virtual_size, virtual_address, raw_size, raw_offset = struct.unpack_from("<4I", data, entry + 8)
        sections.append((raw_offset, raw_offset + raw_size, virtual_address))

    def to_rva(file_offset):
        for raw_start, raw_end, virtual_address in sections:
            if raw_start <= file_offset < raw_end:
                return virtual_address + file_offset - raw_start
        raise ValueError(file_offset)

    name_offset = data.index(f".?AV{class_name}@@\0".encode("ascii"))
    descriptor = struct.pack("<I", to_rva(name_offset - 16))
    search = 0
    while True:
        reference = data.find(descriptor, search)
        if reference < 0:
            raise ValueError(f"RTTI vtable not found for {class_name}")
        search = reference + 1
        locator = reference - 12
        try:
            locator_rva = to_rva(locator)
        except ValueError:
            continue
        signature, self_rva = struct.unpack_from("<I16xI", data, locator)
        if signature != 1 or self_rva != locator_rva:
            continue
        pointer = data.find(struct.pack("<Q", image_base + locator_rva))
        if pointer >= 0:
            return to_rva(pointer + 8)


def bits(values):
    return np.ascontiguousarray(values).view(np.uint32)


if not hasattr(bpy.types.Scene, "surface_proxy_creator"):
    mmd_station.register()
if os.environ.get("SPX_MMD_ORACLE_DLL"):
    ffi._DEFAULT_LIBRARIES["MMD"] = ffi.SolverLibrary(path=os.environ["SPX_MMD_ORACLE_DLL"], target="MMD")
library = ffi.default_library("MMD")
OWN_TRACE = Path(os.environ["TEMP"]) / f"mmd_raw_continuous_{os.getpid()}.bin"
os.environ["MMD_RAW_TRACE"] = str(OWN_TRACE)
hook = ctypes.WinDLL(str(HOOK))
hook.install_for_module.argtypes = (ctypes.c_wchar_p, ctypes.c_ulonglong)
hook.install_for_module.restype = ctypes.c_int
hook.set_pending_states.argtypes = (ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int)
hook.set_pending_states.restype = ctypes.c_int
assert hook.install_for_module(library.path.name, find_vtable_rva(library.path, "btDiscreteDynamicsWorld")) == 1
hook.set_controlled_reinsert.argtypes = (ctypes.c_int,)
hook.set_controlled_reinsert(int(os.environ.get("SPX_MMD_ORACLE_REINSERT", "0") == "1"))

calls = read_trace(TRACE)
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
settings = scene.surface_proxy_creator
settings.preview_solver_target = "MMD"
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
solver = session.world.solver
names = [rigid.name for rigid in session.rigids]
body_count = len(names)


def solver_rows():
    rows = np.empty((body_count, 12), dtype=np.float32)
    for index, transform in enumerate(solver.basis_transforms()):
        rows[index, :9] = transform.basis_row_major[:]
        rows[index, 9:] = (transform.position.x, transform.position.y, transform.position.z)
    return rows


rows = []
previous_post = None
first_difference = None
forced_total = 0
for record in calls:
    pre, post = record["pre"], record["post"]
    if len(pre) != body_count + 1:
        continue
    # Body 0 of the trace is the ground plane.
    pre, post = pre[1:], post[1:]
    kinematic = (pre["flags"] & KINEMATIC) != 0
    modes = np.zeros(body_count, dtype=np.uint8)
    for index in np.flatnonzero(kinematic):
        motion = pre["values"][index, 24:36]
        solver.set_body_target_basis(int(index), motion[9:12].tolist(), motion[0:9].tolist())
    if previous_post is not None:
        rewritten = (
            (bits(previous_post["values"][:, 0:12]) != bits(pre["values"][:, 0:12])).any(axis=1)
            | (bits(previous_post["values"][:, 36:42]) != bits(pre["values"][:, 36:42])).any(axis=1)
        ) & ~kinematic
        modes[rewritten] = 1
    forced = int((modes == 1).sum())
    forced_total += forced
    before = solver_rows()
    untouched = modes != 1
    pre_exact = int((bits(before)[untouched] == bits(pre["values"][:, 0:12])[untouched]).all(axis=1).sum())
    states = np.ascontiguousarray(pre)
    assert hook.set_pending_states(states.ctypes.data, modes.ctypes.data, body_count) == 1
    solver.step_raw(record["step"], record["max"])
    after = solver_rows()
    same = (bits(after) == bits(post["values"][:, 0:12])).all(axis=1)
    exact = int(same.sum())
    if exact != body_count and first_difference is None:
        index = int(np.flatnonzero(~same)[0])
        component = int(np.flatnonzero(bits(after)[index] != bits(post["values"][index, 0:12]))[0])
        first_difference = {
            "call": record["call"],
            "body": index,
            "name": names[index],
            "kinematic": bool(kinematic[index]),
            "component": component,
            "actual": float(after[index, component]),
            "expected": float(post["values"][index, component]),
            "actual_bits": struct.pack("<f", after[index, component]).hex(),
            "expected_bits": struct.pack("<f", post["values"][index, component]).hex(),
        }
    rows.append({
        "call": record["call"],
        "step": record["step"],
        "forced_bodies": forced,
        "pre_exact_untouched": pre_exact,
        "untouched": int(untouched.sum()),
        "exact_bodies": exact,
        "max_error": float(np.abs(after - post["values"][:, 0:12]).max()),
    })
    previous_post = post

FIELDS = {
    "world_transform": slice(0, 12),
    "interpolation_transform": slice(12, 24),
    "motion_state": slice(24, 36),
    "velocity": slice(36, 42),
    "interpolation_velocity": slice(42, 48),
}
own_calls = read_trace(OWN_TRACE)
for suffix in ("", ".meta", ".payload", ".constraints"):
    Path(str(OWN_TRACE) + suffix).unlink(missing_ok=True)
replayed = [record for record in calls if len(record["pre"]) == body_count + 1]
# Calls the session made on its own before the replay began.
own_before = [record["step"] for record in own_calls[: len(own_calls) - len(replayed)]]
own_calls = own_calls[len(own_before):]
assert len(own_calls) == len(replayed), (len(own_calls), len(replayed))
field_calls = {name: 0 for name in (*FIELDS, "activation", "flags")}
for own, expected in zip(own_calls, replayed):
    for name, part in FIELDS.items():
        field_calls[name] += bool((bits(own["post"]["values"][:, part]) == bits(expected["post"]["values"][:, part])).all())
    field_calls["activation"] += bool((own["post"]["activation"] == expected["post"]["activation"]).all())
    field_calls["flags"] += bool((own["post"]["flags"] == expected["post"]["flags"]).all())

exact_flags = [row["exact_bodies"] == body_count for row in rows]
# Longest stretch in which no dynamic body was given MikuMikuDance's state and every call matched.
longest = current = (0, 0)
for row, exact in zip(rows, exact_flags):
    if exact and row["forced_bodies"] == 0:
        current = (current[0] + 1, current[1] + (row["step"] > 0))
    else:
        current = (0, 0)
    longest = max(longest, current)
report = {
    "model": MODEL.name,
    "trace": TRACE.name,
    "library": library.path.name,
    "bodies": body_count,
    "calls": len(rows),
    "positive_steps": sum(row["step"] > 0 for row in rows),
    "exact_calls": sum(exact_flags),
    "calls_with_forced_dynamic_state": sum(row["forced_bodies"] > 0 for row in rows),
    "longest_unforced_exact_run": {"calls": longest[0], "positive_steps": longest[1]},
    "first_difference": first_difference,
    "calls_with_identical_field": field_calls,
    "solver_steps_before_replay": own_before,
    "rows": rows,
}
REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
runtime.stop_preview(root)
print(
    "MMD_RAW_CONTINUOUS_RESULT",
    json.dumps({key: value for key, value in report.items() if key != "rows"}, ensure_ascii=False),
    flush=True,
)
for row in rows:
    if row["exact_bodies"] != body_count:
        print("MMD_RAW_CONTINUOUS_FIRST_BAD", json.dumps(row), flush=True)
        break
assert rows, "the trace holds no call with this model's body count"
assert report["exact_calls"] == len(rows), f"{len(rows) - report['exact_calls']} of {len(rows)} calls differ"
assert all(count == len(rows) for count in field_calls.values()), field_calls
print("MMD_RAW_CONTINUOUS_OK", len(rows), *longest)
