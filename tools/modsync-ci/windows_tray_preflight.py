#!/usr/bin/env python3
"""Bounded real-input desktop preflight, not ModSync tray acceptance.

Uses only Python's standard library and inbox Windows PowerShell/.NET. It does
not open network connections, run ModSync, or restart Explorer.
"""
import argparse
import ctypes as C
from ctypes import wintypes as W
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import time


def require(value, message):
    if not value:
        raise RuntimeError(message)


def screenshot(path):
    script = r"""
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
$bounds = [System.Windows.Forms.SystemInformation]::VirtualScreen
$bitmap = New-Object System.Drawing.Bitmap $bounds.Width, $bounds.Height
$graphics = [System.Drawing.Graphics]::FromImage($bitmap)
try {
    $graphics.CopyFromScreen($bounds.Location, [System.Drawing.Point]::Empty, $bounds.Size)
    $bitmap.Save($env:MODSYNC_PREFLIGHT_SCREENSHOT, [System.Drawing.Imaging.ImageFormat]::Png)
} finally { $graphics.Dispose(); $bitmap.Dispose() }
"""
    env = dict(os.environ, MODSYNC_PREFLIGHT_SCREENSHOT=str(path))
    subprocess.run(["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive",
                    "-Command", script], env=env, check=True, timeout=20,
                   capture_output=True, text=True)
    require(path.is_file() and path.stat().st_size > 0, "screenshot absent")
    return {"file": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def probe(receipt, output, expected_architecture):
    require(sys.platform == "win32" and C.sizeof(C.c_void_p) == 8,
            "requires 64-bit Windows Python")
    matching_architectures = {
        "x64": ("AMD64", "X86_64"),
        "arm64": ("ARM64", "AARCH64"),
    }
    require(platform.machine().upper() in matching_architectures[expected_architecture],
            f"requires {expected_architecture} Windows Python")
    user = C.WinDLL("user32", use_last_error=True)
    kernel = C.WinDLL("kernel32", use_last_error=True)
    wts = C.WinDLL("wtsapi32", use_last_error=True)

    def api(dll, name, restype, *args):
        fn = getattr(dll, name)
        fn.restype, fn.argtypes = restype, list(args)
        return fn

    api(user, "SetProcessDPIAware", W.BOOL)()
    handle = W.HANDLE
    pid_to_session = api(kernel, "ProcessIdToSessionId", W.BOOL, W.DWORD, C.POINTER(W.DWORD))
    def session(pid):
        result = W.DWORD()
        require(pid_to_session(pid, C.byref(result)), "ProcessIdToSessionId failed")
        return result.value

    get_name = api(user, "GetUserObjectInformationW", W.BOOL, handle, C.c_int,
                   W.LPVOID, W.DWORD, C.POINTER(W.DWORD))
    def object_name(obj):
        require(obj, "missing window station/desktop handle")
        needed = W.DWORD()
        get_name(obj, 2, None, 0, C.byref(needed))  # UOI_NAME
        require(0 < needed.value < 65536, "invalid user object name length")
        buf = C.create_unicode_buffer((needed.value + 1) // 2)
        require(get_name(obj, 2, buf, C.sizeof(buf), C.byref(needed)),
                "GetUserObjectInformationW failed")
        return buf.value

    station = api(user, "GetProcessWindowStation", handle)()
    thread_id = api(kernel, "GetCurrentThreadId", W.DWORD)()
    desktop = api(user, "GetThreadDesktop", handle, W.DWORD)(thread_id)
    receipt["desktop"] = {"window_station": object_name(station),
                          "thread_desktop": object_name(desktop)}
    input_desktop = api(user, "OpenInputDesktop", handle, W.DWORD, W.BOOL, W.DWORD)(0, False, 0x01)
    close_desktop = api(user, "CloseDesktop", W.BOOL, handle)
    try:
        receipt["desktop"]["input_desktop"] = object_name(input_desktop)
    finally:
        if input_desktop:
            close_desktop(input_desktop)
    require(receipt["desktop"]["window_station"].lower() == "winsta0", "not on WinSta0")
    require(receipt["desktop"]["thread_desktop"] == receipt["desktop"]["input_desktop"],
            "thread desktop differs from input desktop")
    sid = session(os.getpid())
    state_ptr, state_bytes = W.LPWSTR(), W.DWORD()
    query = api(wts, "WTSQuerySessionInformationW", W.BOOL, handle, W.DWORD, C.c_int,
                C.POINTER(W.LPWSTR), C.POINTER(W.DWORD))
    free = api(wts, "WTSFreeMemory", None, W.LPVOID)
    require(query(None, sid, 8, C.byref(state_ptr), C.byref(state_bytes)), "WTS state query failed")
    try:
        require(state_bytes.value >= C.sizeof(C.c_int), "short WTS state")
        state = C.cast(state_ptr, C.POINTER(C.c_int)).contents.value
    finally:
        free(state_ptr)
    receipt["session"] = {"probe_pid": os.getpid(), "id": sid, "wts_connect_state": state}
    require(sid != 0 and state == 0, "session is not active interactive WTS session")

    find = api(user, "FindWindowW", W.HWND, W.LPCWSTR, W.LPCWSTR)
    owner = api(user, "GetWindowThreadProcessId", W.DWORD, W.HWND, C.POINTER(W.DWORD))
    tray = find("Shell_TrayWnd", None)
    require(tray, "Explorer taskbar Shell_TrayWnd absent")
    shell_pid = W.DWORD()
    require(owner(tray, C.byref(shell_pid)), "taskbar owner query failed")
    shell = api(user, "GetShellWindow", W.HWND)()
    require(shell, "shell desktop HWND absent")
    shell_desktop_pid = W.DWORD()
    require(owner(shell, C.byref(shell_desktop_pid)), "shell owner query failed")
    open_process = api(kernel, "OpenProcess", handle, W.DWORD, W.BOOL, W.DWORD)
    process = open_process(0x1000, False, shell_pid.value)
    require(process, "cannot inspect taskbar owner executable")
    try:
        path, length = C.create_unicode_buffer(32768), W.DWORD(32768)
        require(api(kernel, "QueryFullProcessImageNameW", W.BOOL, handle, W.DWORD,
                    W.LPWSTR, C.POINTER(W.DWORD))(process, 0, path, C.byref(length)),
                "taskbar owner executable query failed")
        shell_image = path.value
    finally:
        api(kernel, "CloseHandle", W.BOOL, handle)(process)
    receipt["explorer"] = {"taskbar_hwnd": int(tray), "pid": shell_pid.value,
                           "image": shell_image, "session": session(shell_pid.value),
                           "desktop_hwnd": int(shell), "desktop_pid": shell_desktop_pid.value}
    require(Path(shell_image).name.lower() == "explorer.exe", "taskbar owner is not Explorer")
    require(receipt["explorer"]["session"] == sid, "Explorer is in another session")
    require(session(shell_desktop_pid.value) == sid, "shell desktop is in another session")
    metrics = api(user, "GetSystemMetrics", C.c_int, C.c_int)
    receipt["screen"] = {"width": metrics(0), "height": metrics(1)}
    require(metrics(0) >= 640 and metrics(1) >= 480, "desktop resolution insufficient")

    # Built-in classes only. No synthetic WM_CHAR/WM_COMMAND or app callbacks.
    create = api(user, "CreateWindowExW", W.HWND, W.DWORD, W.LPCWSTR, W.LPCWSTR,
                 W.DWORD, C.c_int, C.c_int, C.c_int, C.c_int, W.HWND,
                 handle, handle, W.LPVOID)
    destroy = api(user, "DestroyWindow", W.BOOL, W.HWND)
    # Keep the short-lived probe visible so a real click can activate it.
    window = create(0x00000008, "STATIC", "ModSync desktop preflight (local input probe)",
                    0x10CF0000, 80, 80, 600, 220, None, None, None, None)
    require(window, "local input window creation failed")
    try:
        edit = create(0x200, "EDIT", "", 0x50000080, 25, 55, 510, 40,
                      window, None, None, None)
        require(edit, "local edit creation failed")
        message = W.MSG()
        peek = api(user, "PeekMessageW", W.BOOL, C.POINTER(W.MSG), W.HWND, W.UINT, W.UINT, W.UINT)
        translate = api(user, "TranslateMessage", W.BOOL, C.POINTER(W.MSG))
        dispatch = api(user, "DispatchMessageW", C.c_ssize_t, C.POINTER(W.MSG))
        def pump(seconds):
            until = time.monotonic() + seconds
            while time.monotonic() < until:
                while peek(C.byref(message), None, 0, 0, 1):
                    translate(C.byref(message))
                    dispatch(C.byref(message))
                time.sleep(0.01)

        foreground = api(user, "GetForegroundWindow", W.HWND)
        activate = api(user, "SetForegroundWindow", W.BOOL, W.HWND)
        receipt["input"] = {"set_foreground_result": bool(activate(window))}
        pump(0.5)

        class Mouse(C.Structure):
            _fields_ = [("dx", W.LONG), ("dy", W.LONG), ("mouseData", W.DWORD),
                        ("dwFlags", W.DWORD), ("time", W.DWORD), ("extra", C.c_size_t)]
        class Keyboard(C.Structure):
            _fields_ = [("vk", W.WORD), ("scan", W.WORD), ("flags", W.DWORD),
                        ("time", W.DWORD), ("extra", C.c_size_t)]
        class Payload(C.Union):
            _fields_ = [("mouse", Mouse), ("keyboard", Keyboard)]
        class Input(C.Structure):
            _fields_ = [("type", W.DWORD), ("payload", Payload)]
        require(C.sizeof(Input) == 40, "unexpected 64-bit Windows INPUT ABI")
        send = api(user, "SendInput", W.UINT, W.UINT, C.POINTER(Input), C.c_int)
        rect = W.RECT()
        require(api(user, "GetWindowRect", W.BOOL, W.HWND, C.POINTER(W.RECT))(edit, C.byref(rect)),
                "edit bounds unavailable")
        point = W.POINT((rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2)
        hit = api(user, "WindowFromPoint", W.HWND, W.POINT)(point)
        receipt["input"]["click_target_is_probe_edit"] = hit == edit
        require(hit == edit, "probe edit is not visible at the click position")
        require(api(user, "SetCursorPos", W.BOOL, C.c_int, C.c_int)(point.x, point.y),
                "cursor move failed")
        clicks = (Input * 2)()
        clicks[0].payload.mouse.dwFlags = 0x02
        clicks[1].payload.mouse.dwFlags = 0x04
        count = send(2, clicks, C.sizeof(Input))
        receipt["input"]["mouse_events_inserted"] = count
        require(count == 2, "SendInput mouse insertion failed")
        pump(0.3)
        require(foreground() == window and api(user, "GetFocus", W.HWND)() == edit,
                "real click did not activate the probe and focus its edit")
        receipt["input"]["mouse_focus_observed"] = True
        token = "modsync-native-" + receipt["source_sha"][:12]
        keys = (Input * (2 * len(token)))()
        for index, char in enumerate(token):
            for release in range(2):
                event = keys[index * 2 + release]
                event.type = 1
                event.payload.keyboard.scan = ord(char)
                event.payload.keyboard.flags = 0x04 | (0x02 if release else 0)
        count = send(len(keys), keys, C.sizeof(Input))
        receipt["input"]["keyboard_events_inserted"] = count
        require(count == len(keys), "SendInput keyboard insertion failed")
        pump(0.5)
        text = C.create_unicode_buffer(256)
        api(user, "GetWindowTextW", C.c_int, W.HWND, W.LPWSTR, C.c_int)(edit, text, len(text))
        receipt["input"].update(expected=token, observed=text.value,
                                foreground_hwnd=int(foreground() or 0),
                                probe_hwnd=int(window), edit_hwnd=int(edit))
        require(text.value == token and foreground() == window,
                "native input response did not match in foreground edit")
        receipt["screenshot"] = screenshot(output / "native-input.png")
    finally:
        destroy(window)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--expected-sha", required=True)
    parser.add_argument("--architecture", choices=("x64", "arm64"), default="x64")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    receipt = {"schema": 1, "status": "blocked", "tray_lifecycle_acceptance": "unverified",
               "started_utc": datetime.now(timezone.utc).isoformat(),
               "scope": "harmless local desktop input preflight only",
               "platform": platform.platform(), "architecture": platform.machine(),
               "image_os": os.environ.get("ImageOS"), "image_version": os.environ.get("ImageVersion"),
               "run_id": os.environ.get("GITHUB_RUN_ID"), "run_attempt": os.environ.get("GITHUB_RUN_ATTEMPT"),
               "workflow_sha": os.environ.get("GITHUB_WORKFLOW_SHA"),
               "probe_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}
    try:
        require(re.fullmatch(r"[0-9a-f]{40}", args.expected_sha), "expected SHA must be 40 lowercase hex")
        root = Path(__file__).resolve().parents[2]
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root,
                                       text=True, timeout=10).strip()
        receipt["source_sha"] = head
        require(head == args.expected_sha, "checkout differs from expected source SHA")
        changed = subprocess.check_output(["git", "status", "--porcelain", "--untracked-files=no"],
                                          cwd=root, text=True, timeout=10).strip()
        require(not changed, "tracked checkout has local modifications")
        probe(receipt, args.output, args.architecture)
        receipt["status"] = "passed"
    except Exception as error:
        receipt["error"] = f"{type(error).__name__}: {error}"
        if sys.platform == "win32":
            try:
                receipt["failure_screenshot"] = screenshot(args.output / "blocked-desktop.png")
            except Exception as capture_error:
                receipt["failure_screenshot_error"] = str(capture_error)
    finally:
        receipt["finished_utc"] = datetime.now(timezone.utc).isoformat()
        (args.output / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(receipt, indent=2))
    return 0 if receipt["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
