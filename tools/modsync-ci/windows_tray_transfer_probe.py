"""Exercise close-to-tray with a real GUI sharing owner and one original archive."""

import ctypes as C
from ctypes import wintypes as W
import json
import os
from pathlib import Path
import subprocess
import time

from shared_source_gate import SHARED_URL, make_zip, write_guide
from windows_desktop_proof import (notification_target, powershell, reopen_from_notification,
                                   sha, tree, visible_elements, write)
from windows_tray_preflight import require, screenshot


def prepare_guide(binary, private, env, settings):
    workspace = private / "workspace"
    workspace.mkdir()
    archive = workspace / "tray-proof.zip"
    expected = make_zip(archive, b"Original ModSync tray qualification fixture\n" * 4096)
    command = [str(binary), "torrent-derive", "--archive", str(archive), "--url", SHARED_URL,
               "--settings-dir", str(settings)]
    derived = subprocess.run(command, env=env, check=True, capture_output=True, text=True, timeout=30)
    result = json.loads(derived.stdout)
    require(result["sha256"] == expected, "Native CLI derived a different fixture archive hash")
    guide = private / "tray-guide.toml"
    write_guide(guide, "22222222-2222-4222-8222-222222222222", "Tray proof",
                "ExtractTo", SHARED_URL, archive.name)
    table = f'[Components.ResourceRegistry."{SHARED_URL}"]\n'
    files = f'[Components.ResourceRegistry."{SHARED_URL}".Files]'
    metadata = "".join(f"{key} = {json.dumps(result[field])}\n"
                       for key, field in (("ContentHashSHA256", "sha256"),
                                          ("Magnet", "magnet"), ("TorrentInfo", "torrent_info")))
    original = guide.read_text(encoding="utf-8")
    require(original.count(files) == 1, "Fixture guide source table missing")
    guide.write_text(original.replace(files, table + metadata + "\n" + files), encoding="utf-8")
    return {"guide": guide, "archive": archive, "sha256": expected, "info_hash": result["info_hash"]}


def close_with_keyboard(native, hwnd):
    class Keyboard(C.Structure):
        _fields_ = [("vk", W.WORD), ("scan", W.WORD), ("flags", W.DWORD),
                    ("time", W.DWORD), ("extra", C.c_size_t)]
    class Payload(C.Union):
        _fields_ = [("keyboard", Keyboard), ("padding", C.c_ubyte * 32)]
    class Input(C.Structure):
        _fields_ = [("type", W.DWORD), ("payload", Payload)]
    native.api("SetForegroundWindow", W.BOOL, W.HWND)(hwnd)
    require(native.api("GetForegroundWindow", W.HWND)() == hwnd, "App did not take foreground for Alt+F4")
    events = (Input * 4)()
    for event, (key, flags) in zip(events, [(0x12, 0), (0x73, 0), (0x73, 2), (0x12, 2)]):
        event.type = 1
        event.payload.keyboard.vk = key
        event.payload.keyboard.flags = flags
    sent = native.api("SendInput", W.UINT, W.UINT, C.POINTER(Input), C.c_int)(
        len(events), events, C.sizeof(Input))
    require(sent == len(events), "Native Alt+F4 input was incomplete")


def available_button(elements, label):
    matches = [item for item in visible_elements(elements, label.casefold())
               if item["type"] == "ControlType.Button" and item["name"].casefold() == label.casefold()]
    return matches[0] if len(matches) == 1 else None


def active_close_and_open(native, process, hwnd, fixture, output, receipt):
    receipt["transfer_fixture"] = {"sha256": fixture["sha256"], "info_hash": fixture["info_hash"],
                                   "guide_sha256": sha(fixture["guide"])}
    native.api("ShowWindow", W.BOOL, W.HWND, C.c_int)(hwnd, 3)
    until = time.monotonic() + 32
    nav_clicks = set()
    found = None
    while time.monotonic() < until and process.poll() is None:
        elements = tree(hwnd)
        write(output / "transfer-accessibility.json", elements)
        buttons = [element for element in visible_elements(elements, "fetch downloads")
                   if element["type"] == "ControlType.Button"]
        if len(buttons) == 1:
            found = buttons[0]
            break
        for label in ("downloads", "guide editor"):
            nav = [entry for entry in visible_elements(elements, label)
                   if entry["name"].casefold() == label and entry["type"] == "ControlType.Button"]
            if len(nav) == 1 and label not in nav_clicks:
                native.click(hwnd, nav[0])
                nav_clicks.add(label)
                break
        time.sleep(0.4)
    require(found, "Fetch Downloads was not available in the normal desktop")
    receipt["transfer_fetch_click"] = native.click(hwnd, found)
    until = time.monotonic() + 42
    state = None
    opened_options = False
    resumed = False
    while time.monotonic() < until and process.poll() is None:
        elements = tree(hwnd)
        write(output / "transfer-accessibility.json", elements)
        states = visible_elements(elements, "active: ")
        states = [entry["name"] for entry in states if entry["name"].startswith("Active: ")]
        if len(states) == 1:
            state = states[0]
            break
        if not opened_options and not visible_elements(elements, "background transfers"):
            options = available_button(elements, "Network options")
            if options:
                receipt["network_options_click"] = native.click(hwnd, options)
                opened_options = True
        if not resumed and visible_elements(elements, "sharing enrollment: 1 admitted"):
            resume = available_button(elements, "Resume")
            if resume:
                receipt["transfer_resume_click"] = native.click(hwnd, resume)
                resumed = True
        time.sleep(0.25)
    require(state, "Original ZIP did not reach active desktop sharing")
    require(sha(fixture["archive"]) == fixture["sha256"], "Fixture archive changed")
    receipt["active_sharing_state"] = state
    receipt["active_sharing_screenshot"] = screenshot(output / "active-sharing.png")
    close_with_keyboard(native, hwnd)
    visible = native.api("IsWindowVisible", W.BOOL, W.HWND)
    until = time.monotonic() + 10
    while time.monotonic() < until and process.poll() is None and visible(hwnd):
        time.sleep(0.15)
    require(process.poll() is None and native.window(process.pid, visible=False) == hwnd
            and not visible(hwnd), "Active close did not hide the same running window")
    receipt["acceptance"]["active_close_to_tray"] = "verified"
    receipt["hidden_screenshot"] = screenshot(output / "active-hidden.png")
    reopen_from_notification(native, process, hwnd, output, receipt)
    receipt["acceptance"]["active_reopen"] = "verified"
    receipt["active_reopened_screenshot"] = screenshot(output / "active-reopened.png")


def window_owner(native, hwnd):
    pid = W.DWORD()
    native.api("GetWindowThreadProcessId", W.DWORD, W.HWND, C.POINTER(W.DWORD))(hwnd, C.byref(pid))
    return pid.value


def wait_for_element(process, hwnd, output, name, control=None):
    until = time.monotonic() + 20
    while time.monotonic() < until and process.poll() is None:
        elements = tree(hwnd)
        write(output, elements)
        matches = visible_elements(elements, name.casefold())
        if control:
            matches = [item for item in matches if item["type"] == control]
        if len(matches) == 1:
            return matches[0]
        time.sleep(0.25)
    raise RuntimeError(f"Expected one visible {name} after tray action")


def native_menu_items(native, popup):
    class MenuInfo(C.Structure):
        _fields_ = [("size", W.DWORD), ("bounds", W.RECT), ("menu", W.HMENU),
                    ("menu_window", W.HWND), ("focus_flags", W.DWORD)]

    info = MenuInfo(size=C.sizeof(MenuInfo))
    query = native.api("GetMenuBarInfo", W.BOOL, W.HWND, W.LONG, W.LONG, C.POINTER(MenuInfo))
    if not query(popup, -4, 0, C.byref(info)) or not info.menu:  # OBJID_CLIENT
        return []
    count = native.api("GetMenuItemCount", C.c_int, W.HMENU)(info.menu)
    require(0 <= count <= 32, "Unexpected number of native sharing menu items")
    name_at = native.api("GetMenuStringW", C.c_int, W.HMENU, W.UINT, W.LPWSTR, C.c_int, W.UINT)
    state_at = native.api("GetMenuState", W.UINT, W.HMENU, W.UINT, W.UINT)
    rect_at = native.api("GetMenuItemRect", W.BOOL, W.HWND, W.HMENU, W.UINT, C.POINTER(W.RECT))
    items = []
    for index in range(count):
        title = C.create_unicode_buffer(256)
        state = state_at(info.menu, index, 0x400)  # MF_BYPOSITION
        rect = W.RECT()
        if (state != 0xFFFFFFFF and name_at(info.menu, index, title, len(title), 0x400)
                and rect_at(None, info.menu, index, C.byref(rect))):
            items.append({"name": title.value, "type": "ControlType.MenuItem",
                          "enabled": not (state & 3), "offscreen": False,
                          "x": rect.left, "y": rect.top, "width": rect.right - rect.left,
                          "height": rect.bottom - rect.top})
    return items


def choose_tray_menu(native, process, output, evidence, label):
    taskbar, target = notification_target(native, process, output, evidence)
    evidence["right_click"] = native.click(taskbar, target, foreground=False, right=True)
    until = time.monotonic() + 12
    while time.monotonic() < until and process.poll() is None:
        popup = native.shell_window("#32768")
        if popup and window_owner(native, popup) == process.pid:
            accessible = tree(popup)
            write(output / "menu-accessibility.json", accessible)
            items = native_menu_items(native, popup)
            write(output / "menu-native.json", items)
            if not items:
                items = accessible
            matches = [item for item in visible_elements(items, label.casefold())
                       if item["type"] == "ControlType.MenuItem" and item["name"].casefold() == label.casefold()]
            if len(matches) == 1:
                evidence["menu_screenshot"] = screenshot(output / "native-menu.png")
                evidence["menu_click"] = native.click(popup, matches[0], foreground=False)
                return
        time.sleep(0.25)
    raise RuntimeError(f"ModSync did not expose an enabled {label} item in its native popup")


def prove_explorer_recovery(native, process, hwnd, output, receipt):
    require(os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted", "Explorer restart needs a hosted VM")
    taskbar = native.shell_window("Shell_TrayWnd")
    require(taskbar, "No Explorer taskbar before recovery proof")
    original_pid = window_owner(native, taskbar)
    require(original_pid, "Cannot identify the current Explorer taskbar owner")
    close_with_keyboard(native, hwnd)
    visible = native.api("IsWindowVisible", W.BOOL, W.HWND)
    until = time.monotonic() + 10
    while visible(hwnd) and process.poll() is None and time.monotonic() < until:
        time.sleep(0.1)
    require(process.poll() is None and not visible(hwnd), "Expected ModSync hidden before restarting Explorer")
    powershell(r"""
$target = Get-Process -Id ([int]$env:PROOF_EXPLORER_PID)
$probe = Get-Process -Id ([int]$env:PROOF_PROBE_PID)
if ($target.Path -ine (Join-Path $env:SystemRoot 'explorer.exe') -or $target.SessionId -ne $probe.SessionId) {
    throw 'Refusing to restart a process outside this proof desktop'
}
Stop-Process -Id $target.Id -Force
""", {"PROOF_EXPLORER_PID": str(original_pid), "PROOF_PROBE_PID": str(os.getpid())})
    until = time.monotonic() + 24
    requested_start = False
    started = time.monotonic()
    while time.monotonic() < until and process.poll() is None:
        taskbar = native.shell_window("Shell_TrayWnd")
        new_pid = window_owner(native, taskbar) if taskbar else 0
        if new_pid and new_pid != original_pid and native.window(process.pid) == hwnd and visible(hwnd):
            receipt["explorer_recovery"] = {"previous_pid": original_pid, "current_pid": new_pid,
                                            "same_app_hwnd": hwnd,
                                            "screenshot": screenshot(output / "explorer-recovered.png")}
            receipt["acceptance"]["explorer_restart_recovers_window"] = "verified"
            return
        if not new_pid and not requested_start and time.monotonic() - started > 5:
            subprocess.Popen([str(Path(os.environ["SystemRoot"]) / "explorer.exe")],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            requested_start = True
        time.sleep(0.25)
    raise RuntimeError("The same ModSync window did not become visible after Explorer restarted")


def prove_tray_opt_in(native, process, hwnd, output, settings_file, receipt):
    changes = receipt["tray_opt_in_changes"] = []
    for enabled in (False, True):
        step = output / ("enable-tray" if enabled else "disable-tray")
        step.mkdir()
        label = "Use the system tray while sharing"
        checkbox = wait_for_element(process, hwnd, step / "settings-ui.json", label, "ControlType.CheckBox")
        change = {"enabled": enabled, "click": native.click(hwnd, checkbox)}
        changes.append(change)
        until = time.monotonic() + 15
        while time.monotonic() < until and process.poll() is None:
            saved = json.loads(settings_file.read_text(encoding="utf-8-sig"))
            callback = native.window(process.pid, "ModSync tray", visible=False)
            if saved.get("peerCloseToTray") is enabled and (
                    (enabled and callback and native.tray_rect(callback)) or (not enabled and not callback)):
                require(native.window(process.pid) == hwnd, "Changing tray opt-in hid or replaced the app")
                change["saved_settings_sha256"] = sha(settings_file)
                change["callback_hwnd"] = callback
                change["screenshot"] = screenshot(step / "settings.png")
                break
            time.sleep(0.25)
        else:
            raise RuntimeError(f"Tray opt-in {enabled} did not persist and update Explorer registration")
    receipt["acceptance"]["tray_setting_toggle"] = "verified"


def prove_tray_controls(native, process, hwnd, output, settings_file, receipt):
    controls = output / "tray-controls"
    controls.mkdir()
    proof = receipt["tray_controls"] = {}
    for verb, label, state in (("pause", "Pause sharing", "Paused: "),
                              ("resume", "Resume sharing", "Active: ")):
        step = controls / verb
        step.mkdir()
        proof[verb] = {}
        choose_tray_menu(native, process, step, proof[verb], label)
        proof[verb]["status"] = wait_for_element(process, hwnd, step / "app-state.json", state)["name"]
        proof[verb]["screenshot"] = screenshot(step / "app-state.png")
        receipt["acceptance"][f"tray_{verb}"] = "verified"

    prove_explorer_recovery(native, process, hwnd, controls, receipt)
    prove_tray_opt_in(native, process, hwnd, controls, settings_file, receipt)

    raw = wait_for_element(process, hwnd, controls / "before-raw.json", "Raw document", "ControlType.Button")
    proof["open_raw_document"] = native.click(hwnd, raw)
    wait_for_element(process, hwnd, controls / "raw.json", "Render current guide", "ControlType.Button")
    for action in ("Keep open", "Stop and close"):
        step = controls / action.lower().replace(" ", "-")
        step.mkdir()
        proof[action] = {}
        choose_tray_menu(native, process, step, proof[action], "Quit ModSync")
        wait_for_element(process, hwnd, step / "quit-guard.json", "Stop work and close?")
        proof[action]["screenshot"] = screenshot(step / "quit-guard.png")
        button = wait_for_element(process, hwnd, step / "quit-guard.json", action, "ControlType.Button")
        proof[action]["click"] = native.click(hwnd, button)
        if action == "Keep open":
            until = time.monotonic() + 8
            while time.monotonic() < until and process.poll() is None:
                elements = tree(hwnd)
                if not visible_elements(elements, "stop work and close?"):
                    break
                time.sleep(0.25)
            else:
                raise RuntimeError("Cancelling guarded Quit did not leave the app open")
            require(native.window(process.pid) == hwnd, "Cancelling guarded Quit did not retain the same window")
            receipt["acceptance"]["guarded_quit_cancel"] = "verified"
        else:
            require(process.wait(timeout=20) == 0, "Confirmed Quit did not exit normally")
            receipt["acceptance"]["guarded_quit_confirm"] = "verified"
