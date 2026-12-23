"""Run a probe script in Blender with a real window, on a desktop nobody sees.

Draw handlers, playback and the main loop work as they do for a user, which a
background Blender cannot show; nothing appears on the user's own desktop.

    python tests/tools/run_in_window.py probe.py --blender <blender.exe> --out <folder>

The probe runs through tests/blender_test_bootstrap.py, with this checkout of the
add-on enabled and an empty user profile. What it prints goes to <out>/<probe>.log. It
finds the folder in PROBE_OUT, and ends Blender itself with os._exit(0). Long steps
belong in a generator driven by a timer:

    def step():
        try:
            return next(steps)          # yields the seconds to wait
        except StopIteration:
            os._exit(0)
    bpy.app.timers.register(step, first_interval=1.0, persistent=True)

Blender counts a timer's wait from the start of the round the timer ran in, so after a
slow call `yield 0.01` once before a wait that has to last. Files are opened by the probe
(bpy.ops.wm.open_mainfile) and must not be saved over. Pass "--enable-event-simulate"
through --blender-args to send mouse and key events with Window.event_simulate.
"""

import argparse
import ctypes
from ctypes import wintypes
import msvcrt
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
GENERIC_ALL = 0x10000000


def run(probe, blender, out, timeout, blender_args=()):
    """The exit code of Blender, or None when it was ended after the timeout."""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.CreateDesktopW.restype = wintypes.HANDLE
    user32.CreateDesktopW.argtypes = (
        wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
    )
    name = f"mmd_probe_{os.getpid()}"
    desktop = user32.CreateDesktopW(name, None, None, 0, GENERIC_ALL, None)
    if not desktop:
        raise ctypes.WinError(ctypes.get_last_error())
    with tempfile.TemporaryDirectory(prefix="mmd_probe_", ignore_cleanup_errors=True) as profile:
        env = dict(
            os.environ,
            PYTHONUTF8="1",
            PROBE_OUT=str(out),
            MMD_TEST_SCRIPT=str(probe),
            MMD_TEST_ADDON_ROOT=str(ROOT),
            MMD_TEST_ENABLE_ADDON="1",
            BLENDER_USER_CONFIG=f"{profile}/config",
            BLENDER_USER_SCRIPTS=f"{profile}/scripts",
            BLENDER_USER_EXTENSIONS=f"{profile}/extensions",
        )
        env.setdefault(
            "MMD_TEST_EXTENSIONS",
            f"{os.environ['APPDATA']}/Blender Foundation/Blender/5.3/extensions/blender_org",
        )
        with open(out / f"{probe.stem}.log", "wb") as log:
            wait = _start_on_desktop(
                [
                    str(blender), "--factory-startup", *blender_args,
                    "--window-geometry", "60", "60", "1500", "900",
                    "--python", str(ROOT / "tests" / "blender_test_bootstrap.py"),
                ],
                name, env, log,
            )
            try:
                return wait(timeout)
            finally:
                user32.CloseDesktop(wintypes.HANDLE(desktop))


def _start_on_desktop(command, desktop, env, log):
    """Start the process and return how to wait for it. subprocess cannot name the desktop."""

    class StartupInfo(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR),
            ("lpDesktop", wintypes.LPWSTR), ("lpTitle", wintypes.LPWSTR),
            *((field, wintypes.DWORD) for field in (
                "dwX", "dwY", "dwXSize", "dwYSize", "dwXCountChars", "dwYCountChars",
                "dwFillAttribute", "dwFlags",
            )),
            ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD),
            ("lpReserved2", ctypes.c_void_p),
            ("hStdInput", wintypes.HANDLE), ("hStdOutput", wintypes.HANDLE),
            ("hStdError", wintypes.HANDLE),
        ]

    class ProcessInformation(ctypes.Structure):
        _fields_ = [
            ("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
            ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel32.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
    kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    output = msvcrt.get_osfhandle(log.fileno())
    os.set_handle_inheritable(output, True)
    startup = StartupInfo()
    startup.cb = ctypes.sizeof(startup)
    startup.lpDesktop = desktop
    startup.dwFlags = subprocess.STARTF_USESTDHANDLES
    startup.hStdOutput = startup.hStdError = output
    created = ProcessInformation()
    block = "".join(f"{key}={value}\0" for key, value in env.items()) + "\0"
    if not kernel32.CreateProcessW(
        None, ctypes.create_unicode_buffer(subprocess.list2cmdline(command)), None, None, True,
        0x00000400 | subprocess.CREATE_NO_WINDOW,  # CREATE_UNICODE_ENVIRONMENT
        ctypes.create_unicode_buffer(block, len(block)), str(ROOT),
        ctypes.byref(startup), ctypes.byref(created),
    ):
        raise ctypes.WinError(ctypes.get_last_error())

    def wait(timeout):
        if kernel32.WaitForSingleObject(created.hProcess, int(timeout * 1000)) != 0:
            kernel32.TerminateProcess(created.hProcess, 1)
            kernel32.WaitForSingleObject(created.hProcess, 5000)
            return None
        code = wintypes.DWORD()
        kernel32.GetExitCodeProcess(created.hProcess, ctypes.byref(code))
        return code.value

    return wait


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("probe", type=Path)
    parser.add_argument("--blender", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--timeout", type=float, default=60.0)
    parser.add_argument("--blender-args", default="", help="further arguments, separated by spaces")
    options = parser.parse_args()
    code = run(
        options.probe.resolve(), options.blender, options.out.resolve(),
        options.timeout, options.blender_args.split(),
    )
    print("ended after the timeout" if code is None else f"exit code {code}")
    return 1 if code is None else code


if __name__ == "__main__":
    sys.exit(main())
