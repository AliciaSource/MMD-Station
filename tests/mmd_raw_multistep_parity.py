"""Bit comparison of the MMD-target solver against a raw MikuMikuDance trace, step by step.

The trace was captured from MikuMikuDance 9.32 x64 by hooking
btDiscreteDynamicsWorld::stepSimulation; every record holds each body's world
transform before and after one call.  Each call is replayed with the same
kinematic targets and time step, and every body's 12 transform floats are
compared bit for bit.  Unlike ``mmd_raw_core_parity`` this does not stop after
the first step, so drift over consecutive steps is visible.

Manual test: needs the Rossi PMX and the archived trace.  Writes a JSON report
and fails if any replayed step differs.
"""

import json
import os
import struct
import sys
from pathlib import Path

import bpy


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
TRACE = Path(
    os.environ.get(
        "SPX_MMD_ORACLE_TRACE",
        REPO
        / "_archive"
        / "headless-validation-runs"
        / "mmd-raw-core-parity-20260818"
        / "rossi_mmd_raw_trace_constraints.bin",
    )
)
REPORT = Path(os.environ.get("SPX_MMD_ORACLE_REPORT", Path(os.environ["TEMP"]) / "mmd_raw_multistep.json"))


HOOK_HELPER = "def find_vtable_rva(path,class_name):\n d=Path(path).read_bytes();pe=struct.unpack_from('<I',d,0x3c)[0];coff=pe+4\n section_count=struct.unpack_from('<H',d,coff+2)[0];optional_size=struct.unpack_from('<H',d,coff+16)[0];optional=coff+20\n image_base=struct.unpack_from('<Q',d,optional+24)[0];sections=[];section_table=optional+optional_size\n for index in range(section_count):\n  offset=section_table+index*40;virtual_size,virtual_address,raw_size,raw_offset=struct.unpack_from('<4I',d,offset+8)\n  sections.append((raw_offset,raw_offset+raw_size,virtual_address,max(virtual_size,raw_size)))\n def file_to_rva(offset):\n  for raw_start,raw_end,virtual_address,_ in sections:\n   if raw_start<=offset<raw_end:return virtual_address+offset-raw_start\n  raise ValueError(f'file offset {offset:#x} is outside PE sections')\n type_name=(f'.?AV{class_name}@@\\0').encode('ascii');name_offset=d.index(type_name);type_descriptor_rva=file_to_rva(name_offset-16)\n needle=struct.pack('<I',type_descriptor_rva);search=0\n while True:\n  reference=d.find(needle,search)\n  if reference<0:break\n  search=reference+1;col_offset=reference-12\n  if col_offset<0:continue\n  try:col_rva=file_to_rva(col_offset)\n  except ValueError:continue\n  signature,self_rva=struct.unpack_from('<I16xI',d,col_offset)\n  if signature!=1 or self_rva!=col_rva:continue\n  locator_pointer=struct.pack('<Q',image_base+col_rva);vtable_locator=d.find(locator_pointer)\n  if vtable_locator>=0:return file_to_rva(vtable_locator+8)\n raise ValueError(f'RTTI vtable not found for {class_name}')\n"


def read_trace(path):
    data = path.read_bytes()
    offset = 0
    calls = {}
    while offset < len(data):
        magic, version, call, phase, count, step_bits, max_substeps, _fixed = struct.unpack_from(
            "<8I", data, offset
        )
        offset += 32
        assert magic == 0x5442524D and version == 2, (magic, version)
        bodies = [struct.unpack_from("<48f2i", data, offset + index * 200) for index in range(count)]
        offset += count * 200
        calls.setdefault(call, {})[phase] = {
            "step": struct.unpack("<f", struct.pack("<I", step_bits))[0],
            "max_substeps": max_substeps,
            "bodies": bodies,
        }
    return calls


def solver_rows(solver):
    return [
        tuple(float(value) for value in transform.basis_row_major)
        + (float(transform.position.x), float(transform.position.y), float(transform.position.z))
        for transform in solver.basis_transforms()
    ]


def float_bits(value):
    return struct.pack("<f", value)


def compare(actual, expected, names, modes):
    exact_bodies = 0
    exact_floats = 0
    worst = 0.0
    first = None
    for index, (mine, theirs) in enumerate(zip(actual, expected)):
        same = True
        for component, (left, right) in enumerate(zip(mine, theirs)):
            if float_bits(left) == float_bits(right):
                exact_floats += 1
                continue
            same = False
            worst = max(worst, abs(left - right))
            if first is None:
                first = {
                    "body": index,
                    "name": names[index],
                    "mode": modes[index],
                    "component": component,
                    "actual": left,
                    "expected": right,
                    "actual_bits": float_bits(left).hex(),
                    "expected_bits": float_bits(right).hex(),
                }
        exact_bodies += same
    return exact_bodies, exact_floats, worst, first


if not hasattr(bpy.types.Scene, "surface_proxy_creator"):
    mmd_station.register()
if os.environ.get("SPX_MMD_ORACLE_DLL"):
    # Try another build of the solver; it must keep the shipped file name.
    from mmd_station.physics_preview import ffi

    ffi._DEFAULT_LIBRARIES["MMD"] = ffi.SolverLibrary(
        path=os.environ["SPX_MMD_ORACLE_DLL"], target="MMD"
    )
if os.environ.get("SPX_MMD_ORACLE_HOOK"):
    # The archived trace comes from a "controlled" MikuMikuDance world: the capture hook
    # removed and re-added every body before the first step.  The same hook does the same
    # to this solver, so both broadphases hold the bodies in the same order.
    import ctypes

    from mmd_station.physics_preview import ffi

    exec(compile(HOOK_HELPER, "find_vtable_rva", "exec"))
    library = ffi.default_library("MMD")
    hook = ctypes.WinDLL(os.environ["SPX_MMD_ORACLE_HOOK"])
    hook.install_for_module.argtypes = (ctypes.c_wchar_p, ctypes.c_ulonglong)
    hook.install_for_module.restype = ctypes.c_int
    os.environ.setdefault("MMD_RAW_TRACE", str(Path(os.environ["TEMP"]) / "solver_raw_trace.bin"))
    assert hook.install_for_module(
        library.path.name, find_vtable_rva(library.path, "btDiscreteDynamicsWorld")
    ) == 1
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
modes = [int(desc.mode) for desc in session.body_descs]
body_count = len(names)

rows = []
for call in sorted(calls):
    before = calls[call].get(0)
    after = calls[call].get(1)
    if not before or not after or len(before["bodies"]) != body_count + 1 or before["step"] <= 0.0:
        continue
    # Body 0 of the trace is MMD's ground plane.
    pre_exact, _floats, _worst, _first = compare(
        solver_rows(solver), [body[0:12] for body in before["bodies"][1:]], names, modes
    )
    for index, mode in enumerate(modes):
        if mode == 0:
            motion = before["bodies"][index + 1][24:36]
            solver.set_body_target_basis(index, motion[9:12], motion[0:9])
    # MikuMikuDance makes exactly one stepSimulation call here.
    solver.step_raw(before["step"], before["max_substeps"])
    exact, exact_floats, worst, first = compare(
        solver_rows(solver), [body[0:12] for body in after["bodies"][1:]], names, modes
    )
    row = {
        "call": call,
        "step": before["step"],
        "pre_exact_bodies": pre_exact,
        "exact_bodies": exact,
        "bodies": body_count,
        "exact_floats": exact_floats,
        "floats": body_count * 12,
        "max_error": worst,
        "first_difference": first,
    }
    rows.append(row)
    print("MMD_RAW_MULTISTEP", json.dumps(row, ensure_ascii=False), flush=True)

library = session.library.path
report = {
    "model": MODEL.name,
    "trace": TRACE.name,
    "library": library.name,
    "steps": len(rows),
    "exact_steps": sum(row["exact_bodies"] == body_count for row in rows),
    "first_inexact_call": next((row["call"] for row in rows if row["exact_bodies"] != body_count), None),
    "rows": rows,
}
REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
runtime.stop_preview(root)
print(
    "MMD_RAW_MULTISTEP_RESULT",
    json.dumps({key: report[key] for key in ("library", "steps", "exact_steps", "first_inexact_call")}),
    flush=True,
)
assert rows, "the trace holds no positive step with this model's body count"
assert report["exact_steps"] == len(rows), f"{len(rows) - report['exact_steps']} of {len(rows)} steps differ"
print("MMD_RAW_MULTISTEP_OK", len(rows))
