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

APP_SHA = os.environ["APP_SHA"]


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
                          "-Command", "$ErrorActionPreference='Stop';\n"
                          "[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false);\n" + script],
                         env=dict(os.environ, **(env or {})), capture_output=True,
                         encoding="utf-8", errors="replace", timeout=timeout)
    require(run.returncode == 0, "PowerShell failed: " + run.stderr[-1800:])
    return run.stdout.strip()


class LauncherProcess:
    """The launcher waits for its companion and forwards the companion exit status."""

    def __init__(self, launcher, binary):
        self.launcher = launcher
        self.pid = None
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline and self.poll() is None:
            children = json.loads(powershell(r"""
$parent = [int]$env:PROOF_LAUNCHER_PID
$children = @(Get-CimInstance Win32_Process -Filter "ParentProcessId=$parent" |
    Where-Object { $_.ExecutablePath -ieq $env:PROOF_COMPANION } |
    ForEach-Object { $_.ProcessId })
ConvertTo-Json -InputObject $children -Compress
""", {"PROOF_LAUNCHER_PID": str(launcher.pid),
      "PROOF_COMPANION": str(binary)}, timeout=10, executable="pwsh"))
            require(len(children) <= 1, "Launcher spawned multiple ModSync companions")
            if children:
                self.pid = int(children[0])
                return
            time.sleep(0.25)
        raise RuntimeError("Shipped launcher did not start the shipped ModSync companion")

    def poll(self):
        return self.launcher.poll()

    def wait(self, timeout):
        return self.launcher.wait(timeout=timeout)

    def terminate(self):
        end_launcher_tree(self.launcher)


def end_launcher_tree(launcher):
    subprocess.run(["taskkill.exe", "/PID", str(launcher.pid), "/T", "/F"],
                   capture_output=True, check=True, timeout=12)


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

    def window(self, pid, expected_title="ModSync.rs", visible=True):
        windows = []
        callback_type = C.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
        @callback_type
        def callback(hwnd, _):
            owner = W.DWORD()
            self.api("GetWindowThreadProcessId", W.DWORD, W.HWND, C.POINTER(W.DWORD))(hwnd, C.byref(owner))
            if owner.value == pid and (not visible or self.api("IsWindowVisible", W.BOOL, W.HWND)(hwnd)):
                title = C.create_unicode_buffer(256)
                self.api("GetWindowTextW", C.c_int, W.HWND, W.LPWSTR, C.c_int)(hwnd, title, 256)
                if title.value == expected_title:
                    windows.append(int(hwnd))
            return True
        self.api("EnumWindows", W.BOOL, callback_type, W.LPARAM)(callback, 0)
        return windows[0] if windows else None

    def click(self, hwnd, element, foreground=True, right=False):
        require(element["enabled"] and not element["offscreen"] and
                element["width"] > 0 and element["height"] > 0, "UIA target not visible/enabled")
        if foreground:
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
        events[0].payload.mouse.flags, events[1].payload.mouse.flags = (8, 16) if right else (2, 4)
        count = self.api("SendInput", W.UINT, W.UINT, C.POINTER(Input), C.c_int)(2, events, C.sizeof(Input))
        require(count == 2, "native mouse event insertion failed")
        return {"x": x, "y": y, "inserted": count, "target": element, "button": "right" if right else "left"}


    def tray_rect(self, window):
        class Guid(C.Structure):
            _fields_ = [("data1", W.DWORD), ("data2", W.WORD), ("data3", W.WORD),
                        ("data4", W.BYTE * 8)]
        class Icon(C.Structure):
            _fields_ = [("size", W.DWORD), ("window", W.HWND), ("identifier", W.UINT),
                        ("guid", Guid)]
        shell = C.WinDLL("shell32")
        rect = W.RECT()
        query = shell.Shell_NotifyIconGetRect
        query.argtypes = [C.POINTER(Icon), C.POINTER(W.RECT)]
        query.restype = W.LONG
        icon = Icon(size=C.sizeof(Icon), window=window, identifier=1)
        if query(C.byref(icon), C.byref(rect)) == 0:
            return [int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)]
        return None

    def shell_window(self, window_class):
        find = self.api("FindWindowW", W.HWND, W.LPCWSTR, W.LPCWSTR)
        return find(window_class, None)


def visible_elements(elements, label):
    return [item for item in elements if isinstance(item.get("name"), str)
            and label in item["name"].casefold()
            and item["enabled"] and not item["offscreen"]
            and item["width"] > 0 and item["height"] > 0]


def notification_target(native, process, output, receipt):
    until = time.monotonic() + 15
    icon_rect = None
    while time.monotonic() < until and process.poll() is None:
        callback = native.window(process.pid, "ModSync tray", visible=False)
        icon_rect = native.tray_rect(callback) if callback else None
        if icon_rect:
            break
        time.sleep(0.2)
    require(icon_rect, "Explorer did not register the opted-in ModSync icon")
    receipt["tray_registration"] = {"callback_hwnd": callback, "icon_id": 1, "shell_rect": icon_rect}
    acceptance = receipt.setdefault("acceptance", {})
    acceptance["explorer_icon_discovery"] = "registered"

    def notification_icons(elements):
        return [entry for entry in visible_elements(elements, "modsync")
                if entry["type"] == "ControlType.Button"
                and (entry["name"].casefold() == "modsync"
                     or entry["name"].casefold().startswith("modsync · "))]

    def overflow_icons():
        is_visible = native.api("IsWindowVisible", W.BOOL, W.HWND)
        for cls in ("TopLevelWindowForOverflowXamlIsland", "NotifyIconOverflowWindow"):
            popup = native.shell_window(cls)
            if popup and is_visible(popup):
                items = tree(popup)
                write(output / "explorer-overflow-accessibility.json", items)
                visible = notification_icons(items)
                if visible:
                    receipt["tray_icon_container"] = {"class": cls, "hwnd": popup}
                    return visible
        return []

    taskbar = native.shell_window("Shell_TrayWnd")
    require(taskbar, "Explorer taskbar unavailable")
    elements = tree(taskbar)
    write(output / "explorer-accessibility.json", elements)
    targets = []
    for entry in notification_icons(elements):
        x = entry["x"] + entry["width"] / 2
        y = entry["y"] + entry["height"] / 2
        if icon_rect[0] <= x < icon_rect[2] and icon_rect[1] <= y < icon_rect[3]:
            targets.append(entry)
    if not targets:
        targets = overflow_icons()
        if not targets:
            overflow = visible_elements(elements, "show hidden icons")
            require(len(overflow) == 1, "Expected one Explorer hidden-icons control")
            if not overflow[0]["name"].casefold().endswith(" hide"):
                receipt["tray_overflow_click"] = native.click(taskbar, overflow[0], foreground=False)
            until = time.monotonic() + 10
            while time.monotonic() < until and not targets:
                time.sleep(0.25)
                targets = overflow_icons()
    else:
        receipt["tray_icon_container"] = {"class": "Shell_TrayWnd", "hwnd": taskbar}
    require(len(targets) == 1, "Explorer did not expose one visible ModSync notification icon")
    acceptance["explorer_icon_discovery"] = "visible"
    return taskbar, targets[0]


def reopen_from_notification(native, process, hwnd, output, receipt):
    taskbar, target = notification_target(native, process, output, receipt)
    visible = native.api("IsWindowVisible", W.BOOL, W.HWND)
    iconic = native.api("IsIconic", W.BOOL, W.HWND)
    require(not visible(hwnd) or iconic(hwnd), "App was already visible and restored before tray click")
    receipt["tray_icon_click"] = native.click(taskbar, target, foreground=False)
    until = time.monotonic() + 10
    while time.monotonic() < until and process.poll() is None:
        if native.window(process.pid) == hwnd and not iconic(hwnd):
            return
        time.sleep(0.2)
    raise RuntimeError("Native Explorer notification icon did not restore ModSync")


def prove_idle_tray(native, process, hwnd, output, receipt):
    minimize = native.api("ShowWindow", W.BOOL, W.HWND, C.c_int)
    iconic = native.api("IsIconic", W.BOOL, W.HWND)
    minimize(hwnd, 6)
    require(iconic(hwnd), "App did not enter the minimized state")
    receipt["tray_minimized_before_click"] = True
    reopen_from_notification(native, process, hwnd, output, receipt)
    receipt["acceptance"]["tray_open_from_minimized"] = "verified"
    receipt["tray_reopened_screenshot"] = screenshot(output / "tray-reopened.png")


class Recording:
    def __init__(self, ffmpeg, output):
        self.log = (output / "recording.log").open("w", encoding="utf-8")
        self.path = output / "desktop.mp4"
        self.ready = threading.Event()
        self.process = subprocess.Popen([str(ffmpeg), "-y", "-f", "gdigrab", "-framerate", "5",
            "-i", "desktop", "-t", "210", "-c:v", "libx264", "-preset", "ultrafast",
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
    require(not args.tray_transfer or args.tray_opt_in, "transfer proof requires tray opt-in")
    require(not args.tray_controls or args.tray_transfer, "tray controls proof requires an active share")
    source(Path(__file__).resolve().parents[2], args.proof_sha)
    source(args.app_source, APP_SHA)
    binding = json.loads(args.package_receipt.read_text(encoding="utf-8"))
    require(binding["sourceCommit"] == APP_SHA
            and binding["binarySha256"] == sha(args.binary)
            and Path(binding["binaryPath"]).resolve() == args.binary
            and binding["publication"] is False, "package receipt mismatch")
    if args.launcher:
        require(args.launcher == args.binary.with_name("modsync-gui.exe")
                and binding["launcherSha256"] == sha(args.launcher), "launcher receipt mismatch")
    receipt["package"] = binding
    receipt["recorder"] = {"sha256": sha(args.ffmpeg), "path": str(args.ffmpeg)}
    private = args.output / "isolated"
    require(not private.exists(), "isolated fixture directory already exists")
    settings = private / "settings"
    settings.mkdir(parents=True)
    for name in ("home", "temp", "appdata", "localappdata"):
        (private / name).mkdir()
    # First-run telemetry is deliberately absent: require a real GUI refusal.
    settings_file = settings / "settings.json"
    peer = {"peerSharing": args.tray_opt_in, "peerKeepSharing": args.tray_opt_in,
            "peerCloseToTaskbar": args.tray_opt_in, "peerCloseToTray": args.tray_opt_in,
            "peerMode": "fallback" if args.tray_opt_in else "off"}
    if args.tray_transfer:
        peer.update(peerUploadWhileDownloading=False, peerProxies=[], peerProxyListUrl=None,
                    peerTrackerListUrl=[], peerTrackers=["http://127.0.0.1:1/announce"],
                    peerExtraPeers=["127.0.0.1:1"])
    write(settings_file, peer)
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
    if args.tray_transfer:
        env.update(MODSYNC_ALLOW_LOOPBACK_P2P="1", MODSYNC_P2P_TRANSPORT="direct")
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
            argv = ([str(args.launcher)] if args.launcher else [str(args.binary), "gui"])
            argv += ["--settings-dir", str(settings), "--allow-multiple-instances"]
            if args.tray_transfer:
                from windows_tray_transfer_probe import prepare_guide
                fixture = prepare_guide(args.binary, private, env, settings)
                argv += ["--input", str(fixture["guide"]), "--source-dir", str(fixture["archive"].parent)]
            receipt["argv"] = argv
            launched = subprocess.Popen(argv, cwd=private, env=env, stdout=stdout, stderr=stderr)
            if args.launcher:
                receipt["launcher_pid"] = launched.pid
                try:
                    process = LauncherProcess(launched, args.binary)
                except Exception:
                    if launched.poll() is None:
                        end_launcher_tree(launched)
                    raise
            else:
                process = launched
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
            peer = json.loads(settings_file.read_text(encoding="utf-8-sig"))
            require(all(peer.get(key) is args.tray_opt_in for key in
                        ("peerSharing", "peerKeepSharing", "peerCloseToTaskbar", "peerCloseToTray")),
                    "isolated peer settings changed")
            receipt["peer_settings_sha256"] = sha(settings_file)
            if args.tray_opt_in:
                receipt["acceptance"]["tray_settings"] = "fixture_opt_in"
                prove_idle_tray(native, process, hwnd, args.output, receipt)
            if args.tray_transfer:
                from windows_tray_transfer_probe import active_close_and_open
                active_close_and_open(native, process, hwnd, fixture, args.output, receipt)
            if args.tray_controls:
                from windows_tray_transfer_probe import prove_tray_controls
                prove_tray_controls(native, process, hwnd, args.output, settings_file, receipt)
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
    parser.add_argument("--app-source", type=Path, required=True)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--launcher", type=Path)
    parser.add_argument("--package-receipt", type=Path, required=True)
    parser.add_argument("--proof-sha")
    parser.add_argument("--ffmpeg", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--tray-opt-in", action="store_true")
    parser.add_argument("--tray-transfer", action="store_true")
    parser.add_argument("--tray-controls", action="store_true")
    args = parser.parse_args()
    args.app_source, args.binary = args.app_source.resolve(), args.binary.resolve()
    if args.launcher:
        args.launcher = args.launcher.resolve()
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
