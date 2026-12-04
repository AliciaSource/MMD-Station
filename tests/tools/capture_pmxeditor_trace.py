"""Run capture_pmxeditor_trace.ps1 on a desktop of its own.

PMX Editor's libraries are window code; if anything in them ever opens a message box,
it must not land in front of the person at the machine. The script is started in a
64-bit PowerShell whose windows belong to a separate, never shown desktop. If it does
not finish in time, the texts of the windows it opened there are printed and the
process is ended.

    python tests/tools/capture_pmxeditor_trace.py --editor <PE folder> --model <pmx> \
        --output <trace> [--ticks 240] [--steps-per-tick 1] [--gravity 9.8] [--still]
    python tests/tools/capture_pmxeditor_trace.py --editor <PE folder> --model <pmx> \
        --output <trace> --drive <drive file> [--gravity 9.8]

With --drive the matrices of the drive file are replayed the way the editor's motion
view plays: its reset, then every tick with PullFarBodys (see the .ps1).
"""

import argparse
import ctypes
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path


SCRIPT = Path(__file__).with_name("capture_pmxeditor_trace.ps1")
DESKTOP = "mmd_station_capture"
GENERIC_ALL = 0x10000000

user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.CreateDesktopW.restype = wintypes.HANDLE
user32.CreateDesktopW.argtypes = (
    wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
)
user32.CloseDesktop.argtypes = (wintypes.HANDLE,)
WINDOW_CALLBACK = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
user32.EnumDesktopWindows.argtypes = (wintypes.HANDLE, WINDOW_CALLBACK, wintypes.LPARAM)
user32.EnumChildWindows.argtypes = (wintypes.HWND, WINDOW_CALLBACK, wintypes.LPARAM)


def window_texts(desktop):
    texts = []

    def text(handle):
        buffer = ctypes.create_unicode_buffer(512)
        user32.GetWindowTextW(handle, buffer, 512)
        return buffer.value

    def child(handle, _):
        if text(handle):
            texts.append("    " + text(handle))
        return True

    def top(handle, _):
        texts.append(text(handle) or "(untitled)")
        user32.EnumChildWindows(handle, WINDOW_CALLBACK(child), 0)
        return True

    user32.EnumDesktopWindows(desktop, WINDOW_CALLBACK(top), 0)
    return texts


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--editor", required=True, help="PMX Editor folder (holds Lib)")
    parser.add_argument("--model", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--ticks", type=int, default=240)
    parser.add_argument("--steps-per-tick", type=int, default=1)
    parser.add_argument("--gravity", type=float, default=9.8)
    parser.add_argument("--still", action="store_true", help="keep the bone-following bodies where they are")
    parser.add_argument("--drive", help="matrices to replay the way the editor's motion view plays")
    parser.add_argument("--timeout", type=int, default=600)
    arguments = parser.parse_args()

    desktop = user32.CreateDesktopW(DESKTOP, None, None, 0, GENERIC_ALL, None)
    if not desktop:
        raise OSError(ctypes.get_last_error(), "CreateDesktopW failed")
    startup = subprocess.STARTUPINFO()
    startup.lpDesktop = DESKTOP
    command = [
        "powershell.exe", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT),
        "-Editor", str(Path(arguments.editor).resolve()),
        "-Model", str(Path(arguments.model).resolve()),
        "-Output", str(Path(arguments.output).resolve()),
        "-Ticks", str(arguments.ticks),
        "-StepsPerTick", str(arguments.steps_per_tick),
        "-Gravity", repr(arguments.gravity),
    ]
    if arguments.still:
        command.append("-Still")
    if arguments.drive:
        command += ["-Drive", str(Path(arguments.drive).resolve())]
    process = subprocess.Popen(
        command, startupinfo=startup, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
    )
    try:
        output, _ = process.communicate(timeout=arguments.timeout)
    except subprocess.TimeoutExpired:
        time.sleep(0.5)
        texts = window_texts(desktop)
        process.kill()
        output, _ = process.communicate()
        print(output.decode("utf-8", "replace"))
        print("The capture did not finish. Windows it had open:")
        print("\n".join(texts) if texts else "(none)")
        return 1
    finally:
        user32.CloseDesktop(desktop)
    print(output.decode("utf-8", "replace").strip())
    return process.returncode


if __name__ == "__main__":
    sys.exit(main())
