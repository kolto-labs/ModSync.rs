#!/usr/bin/env python3
"""Recorded ordinary ModSync launch and real native telemetry opt-out proof."""
import argparse
import ctypes as C
from ctypes import wintypes as W
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import uuid

from windows_tray_preflight import require, screenshot

APP_SHA = "6141d89cb285e1171bb2d0a7e493ccd7c0dc8a44"
BUILD_COMMAND = "cargo +1.95.0 build --locked --lib --bin modsync -j2"


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write(path, value):
    Path(path).write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def source(root, expected):
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root,
                                   text=True, timeout=10).strip()
    require(head == expected, "source SHA mismatch")
    dirty = subprocess.check_output(["git", "status", "--porcelain", "--untracked-files=no"],
                                    cwd=root, text=True, timeout=10).strip()
    require(not dirty, "tracked source has modifications")
    return head


def powershell(script, env=None, timeout=20, executable="powershell.exe"):
    run = subprocess.run([executable, "-NoLogo", "-NoProfile", "-NonInteractive",
                          "-Command", "$ErrorActionPreference='Stop';\n" + script],
                         env=dict(os.environ, **(env or {})), capture_output=True,
                         text=True, timeout=timeout)
    require(run.returncode == 0, "PowerShell failed: " + run.stderr[-1800:])
    return run.stdout.strip()


def firewall(binary, name, remove=False):
    return powershell(r"""
$names = @("$env:PROOF_RULE-in", "$env:PROOF_RULE-out")
if ($env:PROOF_REMOVE -eq '1') {
  foreach ($n in $names) { Get-NetFirewallRule -Name $n -ErrorAction SilentlyContinue | Remove-NetFirewallRule }
  exit 0
}
$profiles = @(Get-NetFirewallProfile -PolicyStore ActiveStore)
if ($profiles.Count -ne 3 -or @($profiles | Where-Object { $_.Enabled -ne 'True' }).Count) { throw 'Firewall profiles disabled' }
$rules = @()
foreach ($direction in @('Inbound','Outbound')) {
  $n = if ($direction -eq 'Inbound') { $names[0] } else { $names[1] }
  New-NetFirewallRule -Name $n -DisplayName $n -Direction $direction -Action Block -Enabled True -Profile Any -Program $env:PROOF_BINARY -RemoteAddress Any | Out-Null
  $rule = Get-NetFirewallRule -PolicyStore ActiveStore -Name $n
  if ($rule.Enabled -ne 'True' -or $rule.Action -ne 'Block' -or $rule.PrimaryStatus -ne 'OK') { throw 'Rule not active' }
  if (($rule | Get-NetFirewallApplicationFilter).Program -ne $env:PROOF_BINARY) { throw 'Wrong application filter' }
  $addresses = @($rule | Get-NetFirewallAddressFilter | Select-Object -ExpandProperty RemoteAddress)
  if ($addresses.Count -ne 1 -or $addresses[0] -ne 'Any') { throw 'Incomplete address scope' }
  $rules += @{name=$n; direction=$direction; remote=$addresses; active=$true}
}
@{program=$env:PROOF_BINARY; rules=$rules; profiles=@($profiles.Name)} | ConvertTo-Json -Depth 5 -Compress
""", {"PROOF_BINARY": str(binary), "PROOF_RULE": name, "PROOF_REMOVE": str(int(remove))}, 30)


def tree(hwnd):
    result = powershell(r"""
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
$root = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr][long]$env:PROOF_HWND)
$elements = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
$result = @()
for ($i=0; $i -lt [Math]::Min($elements.Count,1500); $i++) {
  try {
    $c = $elements.Item($i).Current; $r = $c.BoundingRectangle
    $result += @{name=$c.Name; type=$c.ControlType.ProgrammaticName; enabled=$c.IsEnabled; offscreen=$c.IsOffscreen; x=$r.X; y=$r.Y; width=$r.Width; height=$r.Height}
  } catch {}
}
ConvertTo-Json -InputObject @($result) -Depth 4 -Compress
""", {"PROOF_HWND": str(hwnd)})
    return json.loads(result)


class Native:
    def __init__(self):
        self.user = C.WinDLL("user32", use_last_error=True)
        self.api("SetProcessDPIAware", W.BOOL)()

    def api(self, name, restype, *args):
        fn = getattr(self.user, name)
        fn.restype, fn.argtypes = restype, list(args)
        return fn

    def window(self, pid):
        windows = []
        callback_type = C.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
        @callback_type
        def callback(hwnd, _):
            owner = W.DWORD()
            self.api("GetWindowThreadProcessId", W.DWORD, W.HWND, C.POINTER(W.DWORD))(hwnd, C.byref(owner))
            if owner.value == pid and self.api("IsWindowVisible", W.BOOL, W.HWND)(hwnd):
                title = C.create_unicode_buffer(256)
                self.api("GetWindowTextW", C.c_int, W.HWND, W.LPWSTR, C.c_int)(hwnd, title, 256)
                if title.value == "ModSync.rs":
                    windows.append(int(hwnd))
            return True
        self.api("EnumWindows", W.BOOL, callback_type, W.LPARAM)(callback, 0)
        return windows[0] if windows else None

    def click(self, hwnd, element):
        require(element["enabled"] and not element["offscreen"] and
                element["width"] > 0 and element["height"] > 0, "UIA target not visible/enabled")
        self.api("SetForegroundWindow", W.BOOL, W.HWND)(hwnd)
        time.sleep(0.2)
        require(self.api("GetForegroundWindow", W.HWND)() == hwnd, "ModSync foreground unavailable")
        class Mouse(C.Structure):
            _fields_ = [("dx", W.LONG), ("dy", W.LONG), ("data", W.DWORD),
                        ("flags", W.DWORD), ("time", W.DWORD), ("extra", C.c_size_t)]
        class Payload(C.Union):
            _fields_ = [("mouse", Mouse)]
        class Input(C.Structure):
            _fields_ = [("type", W.DWORD), ("payload", Payload)]
        require(C.sizeof(Input) == 40, "unexpected x64 INPUT layout")
        x, y = int(element["x"] + element["width"] / 2), int(element["y"] + element["height"] / 2)
        require(self.api("SetCursorPos", W.BOOL, C.c_int, C.c_int)(x, y), "cursor placement failed")
        events = (Input * 2)()
        events[0].payload.mouse.flags, events[1].payload.mouse.flags = 2, 4
        count = self.api("SendInput", W.UINT, W.UINT, C.POINTER(Input), C.c_int)(2, events, C.sizeof(Input))
        require(count == 2, "native mouse event insertion failed")
        return {"x": x, "y": y, "inserted": count, "target": element}


class Recording:
    def __init__(self, ffmpeg, output):
        self.log = (output / "recording.log").open("w", encoding="utf-8")
        self.path = output / "desktop.mp4"
        self.ready = threading.Event()
        self.process = subprocess.Popen([str(ffmpeg), "-y", "-f", "gdigrab", "-framerate", "5",
            "-i", "desktop", "-t", "150", "-c:v", "libx264", "-preset", "ultrafast",
            "-crf", "23", "-pix_fmt", "yuv420p", "-progress", "pipe:1", str(self.path)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.log, text=True)
        def progress():
            for line in self.process.stdout:
                if line.startswith("frame=") and int(line.partition("=")[2].strip()) > 0:
                    self.ready.set()
        self.thread = threading.Thread(target=progress, daemon=True)
        self.thread.start()

    def stop(self):
        running = self.process.poll() is None
        try:
            if running:
                self.process.stdin.write("q\n")
                self.process.stdin.flush()
            code = self.process.wait(timeout=20)
        except Exception:
            if self.process.poll() is None:
                self.process.kill()
                self.process.wait(timeout=10)
            raise
        finally:
            self.thread.join(timeout=2)
            self.log.close()
        require(running and code == 0 and self.path.is_file() and self.path.stat().st_size > 1024,
                "recording ended early or failed")
        return {"file": self.path.name, "sha256": sha(self.path), "complete": True}


def run(args, receipt):
    require(sys.platform == "win32", "requires Windows x64")
    source(Path(__file__).resolve().parents[2], args.proof_sha)
    source(args.app_source, APP_SHA)
    binding = json.loads(args.build_receipt.read_text(encoding="utf-8-sig"))
    require(binding["source_sha"] == APP_SHA and binding["binary_sha256"] == sha(args.binary)
            and binding["cargo_lock_sha256"] == sha(args.app_source / "Cargo.lock")
            and binding["command"] == BUILD_COMMAND, "build receipt mismatch")
    receipt["build"] = binding
    receipt["recorder"] = {"sha256": sha(args.ffmpeg), "path": str(args.ffmpeg)}
    private = args.output / "isolated"
    require(not private.exists(), "isolated fixture directory already exists")
    settings = private / "settings"
    settings.mkdir(parents=True)
    for name in ("home", "temp", "appdata", "localappdata"):
        (private / name).mkdir()
    # First-run telemetry is deliberately absent: require a real GUI refusal.
    settings_file = settings / "settings.json"
    write(settings_file, {"peerSharing": False, "peerKeepSharing": False,
                          "peerCloseToTaskbar": False, "peerCloseToTray": False, "peerMode": "off"})
    receipt["settings_ownership"] = json.loads(powershell(r"""
$sid = [Security.Principal.WindowsIdentity]::GetCurrent().User
$owners = @()
foreach ($path in @($env:PROOF_SETTINGS, (Join-Path $env:PROOF_SETTINGS 'settings.json'))) {
  $acl = Get-Acl -LiteralPath $path
  $acl.SetOwner($sid)
  $acl.SetAccessRuleProtection($true,$false)
  $inherit = if ((Get-Item -LiteralPath $path).PSIsContainer) { 'ContainerInherit, ObjectInherit' } else { 'None' }
  $access = New-Object Security.AccessControl.FileSystemAccessRule($sid,'FullControl',$inherit,'None','Allow')
  $acl.SetAccessRule($access)
  Set-Acl -LiteralPath $path -AclObject $acl
  $owner = (Get-Acl -LiteralPath $path).GetOwner([Security.Principal.SecurityIdentifier]).Value
  if ($owner -ne $sid.Value) { throw 'Disposable settings owner mismatch' }
  $owners += @{path=$path; owner=$owner}
}
@{token_user=$sid.Value; paths=$owners} | ConvertTo-Json -Depth 4 -Compress
""", {"PROOF_SETTINGS": str(settings)}, executable="pwsh"))
    env = dict(os.environ, HOME=str(private / "home"), USERPROFILE=str(private / "home"),
               APPDATA=str(private / "appdata"), LOCALAPPDATA=str(private / "localappdata"),
               TEMP=str(private / "temp"), TMP=str(private / "temp"),
               GALLIUM_DRIVER="llvmpipe", LIBGL_ALWAYS_SOFTWARE="true")
    rule = "ModSync-desktop-proof-" + uuid.uuid4().hex
    process, recording = None, None
    native = Native()
    try:
        receipt["firewall"] = json.loads(firewall(args.binary, rule))
        recording = Recording(args.ffmpeg, args.output)
        require(recording.ready.wait(15) and recording.process.poll() is None, "recording failed to start")
        receipt["recording_started_before_launch"] = True
        with (args.output / "application.stdout.log").open("w") as stdout, \
             (args.output / "application.stderr.log").open("w") as stderr:
            argv = [str(args.binary), "gui", "--settings-dir", str(settings), "--allow-multiple-instances"]
            receipt["argv"] = argv
            process = subprocess.Popen(argv, cwd=private, env=env, stdout=stdout, stderr=stderr)
            receipt["app_pid"] = process.pid
            until = time.monotonic() + 35
            hwnd = None
            while time.monotonic() < until and process.poll() is None:
                hwnd = native.window(process.pid)
                if hwnd:
                    break
                time.sleep(0.2)
            require(hwnd, "ordinary ModSync visible HWND not observed")
            receipt["visible_hwnd"] = hwnd
            receipt["acceptance"]["visible_app"] = "verified"
            receipt["launch_screenshot"] = screenshot(args.output / "ordinary-launch.png")
            receipt["renderer"] = json.loads(powershell(r"""
$loaded = @((Get-Process -Id ([int]$env:PROOF_APP_PID)).Modules | Where-Object ModuleName -eq 'libgallium_wgl.dll')
if ($loaded.Count -ne 1 -or $loaded[0].FileName -ine $env:PROOF_MESA_DLL) { throw 'Application-local Mesa WGL module not loaded' }
@{module=$loaded[0].FileName; sha256=(Get-FileHash $loaded[0].FileName -Algorithm SHA256).Hash.ToLowerInvariant()} | ConvertTo-Json -Compress
""", {"PROOF_APP_PID": str(process.pid), "PROOF_MESA_DLL": str(args.binary.parent / "libgallium_wgl.dll")}, executable="pwsh"))
            mesa = json.loads((args.output / "mesa.json").read_text(encoding="utf-8-sig"))
            library = next(item for item in mesa["libraries"] if item["file"] == "libgallium_wgl.dll")
            require(receipt["renderer"]["sha256"] == library["sha256"], "Loaded software renderer hash differs")
            # Querying UIA activates AccessKit; input remains real SendInput.
            until = time.monotonic() + 25
            target = None
            while time.monotonic() < until:
                elements = tree(hwnd)
                write(args.output / "app-accessibility.json", elements)
                matches = [e for e in elements if e["name"] == "Keep telemetry off"
                           and e["type"] == "ControlType.Button"
                           and e["enabled"] and not e["offscreen"]]
                if len(matches) == 1:
                    target = matches[0]
                    break
                time.sleep(0.5)
            require(target, "native accessibility did not expose unique Keep telemetry off button")
            receipt["telemetry_click"] = native.click(hwnd, target)
            config = settings / "telemetry_config.json"
            until = time.monotonic() + 15
            declined = None
            while time.monotonic() < until and process.poll() is None:
                if config.is_file():
                    try:
                        value = json.loads(config.read_text(encoding="utf-8-sig"))
                        if value.get("enabled") is False and value.get("user_consented") is False and value.get("is_first_run") is False:
                            declined = value
                            break
                    except (OSError, ValueError):
                        pass
                time.sleep(0.2)
            require(declined, "GUI opt-out did not persist disabled consent")
            receipt["telemetry_config_sha256"] = sha(config)
            receipt["acceptance"]["gui_telemetry_opt_out"] = "verified"
            receipt["opt_out_screenshot"] = screenshot(args.output / "telemetry-off.png")
            require(native.window(process.pid) == hwnd, "app no longer visible after opt-out")
            receipt["acceptance"]["native_app_still_visible"] = "verified"
            # No guide/transfer owner exists. This slice does not enable tray.
            peer = json.loads(settings_file.read_text(encoding="utf-8-sig"))
            require(peer.get("peerSharing") is False and peer.get("peerCloseToTray") is False,
                    "isolated peer opt-out changed")
            receipt["peer_settings_sha256"] = sha(settings_file)
            receipt["status"] = "passed"
    finally:
        # Keep recording through actual process teardown. Quit lifecycle is not claimed.
        if process is not None and process.poll() is None:
            try:
                process.terminate()
                process.wait(timeout=15)
                receipt["cleanup"] = "isolated idle app terminated; guarded quit untested"
            except Exception as error:
                receipt["status"], receipt["cleanup_error"] = "blocked", str(error)
        if recording is not None:
            try:
                receipt["recording"] = recording.stop()
            except Exception as error:
                receipt["status"] = "blocked"
                receipt["recording_error"] = str(error)
        try:
            firewall(args.binary, rule, remove=True)
        except Exception as error:
            receipt["status"], receipt["firewall_cleanup_error"] = "blocked", str(error)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bind-build", action="store_true")
    parser.add_argument("--app-source", type=Path, required=True)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--build-receipt", type=Path, required=True)
    parser.add_argument("--proof-sha")
    parser.add_argument("--ffmpeg", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    args.app_source, args.binary = args.app_source.resolve(), args.binary.resolve()
    if args.bind_build:
        source(args.app_source, APP_SHA)
        write(args.build_receipt, {"source_sha": APP_SHA, "binary_sha256": sha(args.binary),
              "cargo_lock_sha256": sha(args.app_source / "Cargo.lock"), "command": BUILD_COMMAND,
              "rustc": subprocess.check_output(["rustc", "+1.95.0", "-Vv"], text=True, timeout=10)})
        return 0
    require(args.output and args.ffmpeg and args.proof_sha, "proof requires output, ffmpeg, proof-sha")
    args.output = args.output.resolve()
    args.output.mkdir(parents=True, exist_ok=True)
    receipt = {"status": "blocked", "schema": 1, "proof_sha": args.proof_sha,
        "script_sha256": sha(__file__), "started_utc": datetime.now(timezone.utc).isoformat(),
        "run_id": os.environ.get("GITHUB_RUN_ID"), "run_attempt": os.environ.get("GITHUB_RUN_ATTEMPT"),
        "image_version": os.environ.get("ImageVersion"), "app_source_sha": APP_SHA,
        "acceptance": {"visible_app": "unverified", "gui_telemetry_opt_out": "unverified",
                       "native_app_still_visible": "unverified", "tray_settings": "not_attempted",
                       "explorer_icon_discovery": "not_attempted", "tray_lifecycle": "unverified"}}
    try:
        run(args, receipt)
    except Exception as error:
        receipt["status"], receipt["error"] = "blocked", f"{type(error).__name__}: {error}"
    finally:
        receipt["finished_utc"] = datetime.now(timezone.utc).isoformat()
        write(args.output / "desktop-receipt.json", receipt)
        print(json.dumps(receipt, indent=2))
    return 0 if receipt["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
