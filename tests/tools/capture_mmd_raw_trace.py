"""Capture a raw Bullet trace from a hidden, isolated MikuMikuDance while it plays a motion.

MikuMikuDance 9.32 x64 is copied to a temporary folder, started hidden, and gets two
libraries injected: the headless runtime of tests/tools/mmd_oracle.py and the raw trace
hook (tests/tools/bin/mmd_raw_trace_hook_mmd932.dll).  The hook writes every
btDiscreteDynamicsWorld::stepSimulation call: each body's whole state before and after.
The frame export that drives the playback also leaves the bone matrices of every frame.

MMD_RAW_TRACE_CONTROLLED stays unset, so the broadphase is the one the program built.
tests/mmd_raw_continuous_parity.py replays the result.

    python tests/tools/capture_mmd_raw_trace.py --mmd <MikuMikuDance folder> \
        --model <pmx> --motion <vmd> --output <folder> [--start 0 --end 180]
"""

import argparse
import ctypes
import hashlib
import json
import os
import sys
import time
from ctypes import wintypes
from pathlib import Path


TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS.parent))

from tools import mmd_oracle  # noqa: E402


WM_COMMAND = 0x0111
CB_GETCOUNT = 0x0146
# Menu command ids of MikuMikuDance 9.32.  The stock oracle sends 0x0110 from the physics
# menu before loading; this capture sends 0x010E there and 0x010E, 0x010C again before the
# export, which keeps the simulation running through it.
PHYSICS_BEFORE_LOAD = 0x010E
PHYSICS_BEFORE_EXPORT = (0x010E, 0x010C)
LOAD_MODEL = 435
MODEL_COMBO = 436
LOAD_MOTION = 0x00D1
EXPORT_PREPARE = 0x03FC
EXPORT_RUN = 0x00DF


def _commands(pid):
    user32 = ctypes.windll.user32
    user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.SendMessageW.restype = ctypes.c_ssize_t
    hwnd = mmd_oracle._find_main_window(pid)
    if user32.IsWindowVisible(hwnd):
        raise RuntimeError("the MikuMikuDance window is visible")
    user32.SendMessageW(hwnd, WM_COMMAND, PHYSICS_BEFORE_LOAD, 0)
    user32.SendMessageW(hwnd, WM_COMMAND, LOAD_MODEL, 0)
    combo = user32.GetDlgItem(hwnd, MODEL_COMBO)
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        if user32.SendMessageW(combo, CB_GETCOUNT, 0, 0) >= 2:
            break
        time.sleep(0.5)
    else:
        raise RuntimeError("MikuMikuDance did not load the model")
    user32.SendMessageW(hwnd, WM_COMMAND, LOAD_MOTION, 0)
    time.sleep(8)
    for command in PHYSICS_BEFORE_EXPORT:
        user32.SendMessageW(hwnd, WM_COMMAND, command, 0)
    time.sleep(1)
    user32.SendMessageW(hwnd, WM_COMMAND, EXPORT_PREPARE, 0)
    time.sleep(2)
    user32.SendMessageW(hwnd, WM_COMMAND, EXPORT_RUN, 0)


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest().upper()


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--mmd", required=True, help="MikuMikuDance 9.32 x64 folder")
    parser.add_argument("--model", required=True)
    parser.add_argument("--motion", required=True)
    parser.add_argument("--output", required=True, help="folder for the trace, bone matrices and manifest")
    parser.add_argument("--start", type=int, default=0)
    parser.add_argument("--end", type=int, default=180)
    parser.add_argument("--hook", default=str(TOOLS / "bin" / "mmd_raw_trace_hook_mmd932.dll"))
    parser.add_argument("--timeout", type=int, default=420)
    arguments = parser.parse_args()

    output = Path(arguments.output)
    output.mkdir(parents=True, exist_ok=True)
    trace = output / "mmd_trace.bin"
    for suffix in ("", ".meta", ".payload", ".constraints"):
        Path(str(trace) + suffix).unlink(missing_ok=True)
    os.environ["MMD_RAW_TRACE"] = str(trace)
    os.environ["MMD_IK_TRACE_HOOK"] = str(Path(arguments.hook).resolve())
    mmd_oracle._run_mmd_commands = _commands
    bones, frames = mmd_oracle.bake(
        arguments.mmd,
        arguments.model,
        arguments.motion,
        output / "bones.jsonl",
        arguments.start,
        arguments.end,
        timeout=arguments.timeout,
    )
    executable = Path(arguments.mmd) / "MikuMikuDance.exe"
    manifest = {
        "program": {"file": executable.name, "sha256": _sha256(executable)},
        "model": {"file": Path(arguments.model).name, "sha256": _sha256(arguments.model)},
        "motion": {"file": Path(arguments.motion).name, "sha256": _sha256(arguments.motion)},
        "hook": {"file": Path(arguments.hook).name, "sha256": _sha256(arguments.hook)},
        "frames": [arguments.start, arguments.end],
        "exported_frames": frames,
        "files": {
            path.name: {"bytes": path.stat().st_size, "sha256": _sha256(path)}
            for path in sorted(output.iterdir())
            if path.name != "manifest.json"
        },
    }
    (output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    print("MMD_RAW_TRACE_CAPTURED", trace, trace.stat().st_size, bones, frames)


if __name__ == "__main__":
    main()
