"""Exercise close-to-tray with a real GUI sharing owner and one original archive."""

import ctypes as C
from ctypes import wintypes as W
import json
import subprocess
import time

from shared_source_gate import SHARED_URL, make_zip, write_guide
from windows_desktop_proof import reopen_from_notification, sha, tree, visible_elements, write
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
        if not resumed and visible_elements(elements, "paused: "):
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
