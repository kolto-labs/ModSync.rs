#!/usr/bin/env python3
"""Exercise Windows Shell URL delivery using an unpublished ModSync package."""

import argparse
import ctypes as C
from ctypes import wintypes as W
import json
import os
import re
from pathlib import Path
import subprocess
import time
from urllib.parse import quote
import uuid
import winreg

from windows_desktop_proof import (
    APP_SHA, Native, Recording, firewall, powershell, require, sha, source, tree,
    visible_elements, write,
)


def wait_for(label, check):
    deadline = time.monotonic() + 35
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(0.6)
    raise RuntimeError(f"Timed out waiting for {label}")


def register(binary, operation):
    return json.loads(subprocess.check_output(
        [str(binary), "protocol", operation, "--executable", str(binary), "--json"],
        encoding="utf-8", timeout=25,
    ))


def states(report):
    return {row["scheme"]: row["state"] for row in report["entries"]}


def owns_command(binary, scheme):
    path = f"Software\\Classes\\{scheme}\\shell\\open\\command"
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
        command, kind = winreg.QueryValueEx(key, "")
    match = re.fullmatch(r'"([^"]+)" gui --protocol "%1"', command)
    require(kind == winreg.REG_SZ and match is not None
            and not match[1].startswith((r"\\?" + "\\", r"\\." + "\\"))
            and Path(match[1]).samefile(binary),
            f"Unexpected registered command for {scheme}: {command!r}")
    return command


def registry_value(path, name=""):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
        value, kind = winreg.QueryValueEx(key, name)
        require(kind == winreg.REG_SZ, f"Unexpected registry value kind for {path}")
        return value


def replace_registry_value(path, expected, value):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0,
                       winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE) as key:
        current, kind = winreg.QueryValueEx(key, "")
        require(kind == winreg.REG_SZ and current == expected,
                f"Test-owned registry value changed unexpectedly for {path}")
        winreg.SetValueEx(key, "", 0, winreg.REG_SZ, value)


def verify_legacy_repair(binary, commands):
    idempotent = register(binary, "register")
    require(all(not row["changed"] for row in idempotent["entries"]),
            "A current registration should already be up to date")
    owners = {}
    changes = []
    try:
        for scheme, command in commands.items():
            root = f"Software\\Classes\\{scheme}"
            owner = registry_value(root, "ModSyncOwnership")
            owners[root] = owner
            canonical = json.loads(owner)["executable"]
            require(canonical.startswith(r"\\?" + "\\") and Path(canonical).samefile(binary),
                    "Ownership should retain the verbatim path of the installed executable")
            ordinary = command.split('"')[1]
            values = [
                (root + "\\DefaultIcon", f'"{ordinary}",0', f'"{canonical}",0'),
                (root + "\\shell\\open\\command", command, f'"{canonical}" gui --protocol "%1"'),
            ]
            for path, current, legacy in values:
                replace_registry_value(path, current, legacy)
                changes.append((path, current, legacy))
        legacy_status = register(binary, "status")
        require(states(legacy_status) == {scheme: "owned" for scheme in commands},
                "Exact legacy entries should remain owned")
        repaired = register(binary, "register")
        require(states(repaired) == states(legacy_status)
                and all(row["changed"] for row in repaired["entries"]),
                "Registration did not report repairing both legacy handlers")
        for path, expected, _ in changes:
            require(registry_value(path) == expected, f"Legacy value remained at {path}")
        for path, owner in owners.items():
            require(registry_value(path, "ModSyncOwnership") == owner,
                    f"Repair changed the owner at {path}")
        icon_path, current_icon, legacy_icon = changes[0]
        replace_registry_value(icon_path, current_icon, legacy_icon)
        mixed = register(binary, "status")
        require(states(mixed) == {"modsync": "otherModSync", "nxm": "owned"},
                "A mix of current and legacy values must require explicit replacement")
        refusal = subprocess.run(
            [str(binary), "protocol", "register", "--executable", str(binary), "--json"],
            encoding="utf-8", capture_output=True, timeout=25,
        )
        require(refusal.returncode != 0 and registry_value(icon_path) == legacy_icon
                and all(owns_command(binary, scheme) == command
                        for scheme, command in commands.items()),
                "The mixed registration was not preserved")
        return {"idempotent": idempotent, "legacy": legacy_status, "repaired": repaired,
                "mixed": mixed, "mixed_refused": True}
    finally:
        for path, current, legacy in reversed(changes):
            if registry_value(path) == legacy:
                replace_registry_value(path, legacy, current)


def primary(native, binary):
    pids = json.loads(powershell(r"""
$matches = @(Get-CimInstance Win32_Process -Filter "Name='modsync.exe'" |
    Where-Object { $_.ExecutablePath -ieq $env:PROOF_BINARY } |
    ForEach-Object { [int]$_.ProcessId })
ConvertTo-Json -InputObject @($matches) -Compress
""", {"PROOF_BINARY": str(binary)}))
    windows = [(pid, hwnd) for pid in pids if (hwnd := native.window(pid))]
    return windows[0] if len(windows) == 1 else None


def control(hwnd, label):
    return wait_for(label, lambda: next(iter(visible_elements(tree(hwnd), label)), None))


def run(args, receipt):
    out = args.output.resolve()
    binary = args.binary.resolve()
    source(Path(__file__).resolve().parents[2], args.proof_sha)
    source(args.app_source, APP_SHA)
    package = json.loads(args.package_receipt.read_text(encoding="utf-8"))
    require(package["sourceCommit"] == APP_SHA and package["binarySha256"] == sha(binary)
            and Path(package["binaryPath"]).resolve() == binary and package["publication"] is False,
            "Package receipt mismatch")
    receipt["package"] = package
    os.environ.update(GALLIUM_DRIVER="llvmpipe", LIBGL_ALWAYS_SOFTWARE="true")
    appdata = Path(powershell("[Environment]::GetFolderPath('ApplicationData')"))
    require(appdata.is_dir(), "Hosted user has no Windows roaming data folder")
    settings = appdata / "ModSync"
    require(not settings.exists(), "Hosted user already has ModSync settings")
    settings.mkdir()
    write(settings / "telemetry_config.json", {
        "enabled": False, "user_consented": False, "is_first_run": False,
        "anonymous_user_id": str(uuid.uuid4()), "session_id": str(uuid.uuid4()),
    })
    receipt["associations_before"] = register(binary, "status")
    require(states(receipt["associations_before"]) == {"modsync": "absent", "nxm": "absent"},
            "Hosted test profile must start without either association")
    native = Native()
    rule = "ModSync-protocol-proof-" + uuid.uuid4().hex
    recording = None
    registered = False
    try:
        receipt["firewall"] = json.loads(firewall(binary, rule))
        registered = True
        receipt["registered"] = register(binary, "register")
        require(states(receipt["registered"]) == {"modsync": "owned", "nxm": "owned"},
                "Both URL handlers must be owned")
        receipt["association_commands"] = {s: owns_command(binary, s) for s in ("modsync", "nxm")}
        recording = Recording(args.ffmpeg.resolve(), out)
        require(recording.ready.wait(15), "Desktop capture did not start")

        os.startfile("modsync://install?url=" + quote("https://cold-fixture.invalid/first.toml", safe=""))
        pid, hwnd = wait_for("primary ModSync window", lambda: primary(native, binary))
        control(hwnd, "open modsync build link")
        write(out / "cold-uia.json", tree(hwnd))
        native.click(hwnd, control(hwnd, "cancel"))
        wait_for("cold prompt dismissal", lambda: not visible_elements(tree(hwnd), "open modsync build link"))

        os.startfile("modsync://kotor2/install?url=" + quote("https://warm-fixture.invalid/second.toml", safe=""))
        control(hwnd, "kotor2/install")
        require(primary(native, binary) == (pid, hwnd), "Warm ModSync link opened a different window")
        write(out / "warm-uia.json", tree(hwnd))
        native.click(hwnd, control(hwnd, "cancel"))
        wait_for("warm prompt dismissal", lambda: not visible_elements(tree(hwnd), "open modsync build link"))

        os.startfile("nxm://kotor/mods/321/files/654")
        control(hwnd, "mods/321/files/654")
        require(primary(native, binary) == (pid, hwnd), "Nexus link opened a different window")
        write(out / "nxm-uia.json", tree(hwnd))
        receipt["primary"] = {"pid": pid, "window": hwnd}
        receipt["protocol_activation"] = "cold ModSync, warm ModSync and warm Nexus links delivered"

        require(native.api("PostMessageW", W.BOOL, W.HWND, W.UINT, W.WPARAM, W.LPARAM)(hwnd, 0x0010, 0, 0),
                "Posting the native close request failed")
        native.click(hwnd, control(hwnd, "stop and close"))
        wait_for("native window close", lambda: not native.api("IsWindow", W.BOOL, W.HWND)(hwnd))
        receipt["native_close"] = True
        receipt["legacy_repair"] = verify_legacy_repair(binary, receipt["association_commands"])
    finally:
        try:
            if recording:
                receipt["recording"] = recording.stop()
        finally:
            try:
                if registered:
                    receipt["unregistered"] = register(binary, "unregister")
                    receipt["associations_after"] = register(binary, "status")
                    require(states(receipt["associations_after"]) == states(receipt["associations_before"]),
                            "Protocol association state was not restored")
            finally:
                firewall(binary, rule, remove=True)
    subprocess.run([str(args.ffmpeg), "-nostdin", "-loglevel", "error", "-xerror",
                    "-i", str(out / "desktop.mp4"), "-f", "null", "-"], check=True, timeout=90)
    receipt["recording"]["fully_decoded"] = True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("app-source", "binary", "package-receipt", "output", "ffmpeg"):
        parser.add_argument("--" + field, type=Path, required=True)
    parser.add_argument("--proof-sha", required=True)
    args = parser.parse_args()
    receipt = {"status": "unverified", "proof_sha": args.proof_sha}
    try:
        run(args, receipt)
        receipt["status"] = "verified"
    finally:
        write(args.output / "protocol-verification.json", receipt)
