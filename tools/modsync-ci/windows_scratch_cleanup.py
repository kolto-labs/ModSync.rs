#!/usr/bin/env python3
"""Native Windows production CLI proof, not a Rust test or custom harness.

Withhold loopback peer bytes until a real fetch-downloads scratch payload is
locked. Release only on TempDirGuard's debug retry event, then require its
successful removal event. No sleeps are used to decide when to release a lock.
"""
import argparse
import ctypes
from ctypes import wintypes
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import platform
import queue
import re
import select
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid

from shared_source_gate import SHARED_URL, make_zip, write_guide


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def firewall(binary, name, remove=False):
    # DHT is enabled in production. Settings alone cannot establish isolation.
    # Refuse disabled firewall profiles rather than claiming a configuration is
    # enforcement. Block incoming remote peers as well as outbound discovery.
    script = r"""
    $ErrorActionPreference = 'Stop'
    $names = @("$env:MODSYNC_PROOF_RULE-in", "$env:MODSYNC_PROOF_RULE-out")
    if ($env:MODSYNC_PROOF_REMOVE -eq '1') {
      foreach ($n in $names) {
        Get-NetFirewallRule -Name $n -ErrorAction SilentlyContinue | Remove-NetFirewallRule
      }
      exit 0
    }
    $profiles = @(Get-NetFirewallProfile -PolicyStore ActiveStore)
    if ($profiles.Count -ne 3 -or @($profiles | Where-Object { $_.Enabled -ne 'True' }).Count) {
      throw 'All active firewall profiles must be enabled for this proof'
    }
    [string[]]$remote = $env:MODSYNC_PROOF_REMOTE -split ','
    $scopes = @{}
    foreach ($direction in @('Inbound','Outbound')) {
      $n = if ($direction -eq 'Inbound') { $names[0] } else { $names[1] }
      try {
        New-NetFirewallRule -Name $n -DisplayName $n -Direction $direction -Action Block -Enabled True -Profile Any -Program $env:MODSYNC_PROOF_PROGRAM -RemoteAddress $remote | Out-Null
      } catch {
        $failure = $_
        foreach ($prefix in $remote) {
          $diagnostic = "$n-diagnostic"
          try {
            New-NetFirewallRule -Name $diagnostic -DisplayName $diagnostic -Direction $direction -Action Block -Enabled True -Profile Any -Program $env:MODSYNC_PROOF_PROGRAM -RemoteAddress $prefix | Out-Null
          } catch {
            throw "Firewall rejected prefix ${prefix}: $_"
          } finally {
            Get-NetFirewallRule -Name $diagnostic -ErrorAction SilentlyContinue | Remove-NetFirewallRule
          }
        }
        throw $failure
      }
      $rule = Get-NetFirewallRule -PolicyStore ActiveStore -Name $n
      if ($rule.Enabled -ne 'True' -or $rule.Action -ne 'Block' -or $rule.PrimaryStatus -ne 'OK') { throw 'Firewall rule not active' }
      $app = $rule | Get-NetFirewallApplicationFilter
      if ($app.Program -ne $env:MODSYNC_PROOF_PROGRAM) { throw 'Firewall program mismatch' }
      $addresses = @($rule | Get-NetFirewallAddressFilter | Select-Object -ExpandProperty RemoteAddress)
      $scopes[$direction] = $addresses
    }
    @{enabledProfiles=@($profiles.Name); blockedRemoteAddresses=$scopes; program=$env:MODSYNC_PROOF_PROGRAM; inbound=$true; outbound=$true} | ConvertTo-Json -Compress
    """
    ipv4 = list(ipaddress.ip_network("0.0.0.0/0").address_exclude(ipaddress.ip_network("127.0.0.0/8")))
    ipv6 = list(ipaddress.ip_network("::/0").subnets())
    networks = ipv4 + ipv6
    env = dict(os.environ, MODSYNC_PROOF_RULE=name, MODSYNC_PROOF_PROGRAM=str(binary),
               MODSYNC_PROOF_REMOVE=str(int(remove)),
               MODSYNC_PROOF_REMOTE=",".join(map(str, networks)))
    result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                            env=env, capture_output=True, text=True, timeout=45)
    require(result.returncode == 0, f"Firewall enforcement failed: {result.stderr}")
    if remove:
        return None
    rules = json.loads(result.stdout)
    for direction in ("Inbound", "Outbound"):
        addresses = rules["blockedRemoteAddresses"][direction]
        effective = {ipaddress.ip_network(address, strict=False) for address in addresses}
        require(effective == set(networks), f"Firewall {direction} address mismatch: {addresses}")
    return rules


def qualify_settings(settings_dir, settings_file):
    # Elevated runner processes may create Windows files with Administrators as
    # owner. ModSync expects the token's user SID for the actual settings paths.
    script = r"""
    $ErrorActionPreference = 'Stop'
    $user = [System.Security.Principal.WindowsIdentity]::GetCurrent().User
    foreach ($path in @($env:MODSYNC_PROOF_SETTINGS_DIR, $env:MODSYNC_PROOF_SETTINGS_FILE)) {
      & "$env:SystemRoot/System32/icacls.exe" $path /setowner "*$($user.Value)"
      if ($LASTEXITCODE -ne 0) { throw 'Failed to assign fixture settings owner' }
      $actual = (Get-Acl -LiteralPath $path).GetOwner([System.Security.Principal.SecurityIdentifier])
      if ($actual.Value -cne $user.Value) { throw 'Settings owner does not match current user' }
    }
    """
    env = dict(os.environ, MODSYNC_PROOF_SETTINGS_DIR=str(settings_dir),
               MODSYNC_PROOF_SETTINGS_FILE=str(settings_file))
    result = subprocess.run(["pwsh", "-NoProfile", "-NonInteractive", "-Command", script],
                            env=env, capture_output=True, text=True, timeout=30)
    require(result.returncode == 0, f"Fixture settings ownership failed: {result.stderr}")


class Relay:
    """A closed byte gate prevents completion before payload lock placement."""
    def __init__(self, upstream):
        self.upstream = upstream
        self.release = threading.Event()
        self.stop = threading.Event()
        self.sockets = []
        self.listener = socket.socket()
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen()
        self.listener.settimeout(0.2)
        self.port = self.listener.getsockname()[1]
        threading.Thread(target=self.accept, daemon=True).start()

    def accept(self):
        while not self.stop.is_set():
            try:
                client, _ = self.listener.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            self.sockets.append(client)
            threading.Thread(target=self.forward, args=(client,), daemon=True).start()

    def forward(self, client):
        try:
            while not self.release.wait(0.1):
                if self.stop.is_set():
                    return
            server = socket.create_connection(self.upstream, timeout=10)
            self.sockets.append(server)
            while not self.stop.is_set():
                ready, _, _ = select.select([client, server], [], [], 0.2)
                for source in ready:
                    data = source.recv(65536)
                    if not data:
                        return
                    (server if source is client else client).sendall(data)
        except OSError:
            return

    def close(self):
        self.stop.set()
        self.listener.close()
        for connection in self.sockets:
            connection.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True, type=Path)
    parser.add_argument("--receipt-dir", required=True, type=Path)
    parser.add_argument("--source-sha", required=True)
    args = parser.parse_args()
    require(sys.platform == "win32", "This acceptance probe requires native Windows")
    require(re.fullmatch(r"[0-9a-f]{40}", args.source_sha), "Expected full source SHA")
    binary = args.binary.resolve(strict=True)
    out = args.receipt_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    receipt = {"schemaVersion": 1, "sourceCommit": args.source_sha,
               "binarySha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
               "platform": platform.platform(), "architecture": platform.machine(),
               "nativeAcceptance": "unverified", "events": []}
    processes, threads = [], []
    relay = None
    scratch_root = None
    handle = None
    mutex = threading.Lock()
    rule = "ModSync-scratch-proof-" + uuid.uuid4().hex
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                  wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    kernel.DeleteFileW.argtypes = [wintypes.LPCWSTR]
    kernel.DeleteFileW.restype = wintypes.BOOL
    retry_seen, removed = threading.Event(), threading.Event()
    messages = queue.Queue()
    reader_errors = queue.Queue()

    def event(kind, **values):
        receipt["events"].append({"event": kind, "monotonicNs": time.monotonic_ns(), **values})

    def launch(label, command, env):
        proc = subprocess.Popen([str(binary), *command], env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
        processes.append(proc)

        def read():
            nonlocal handle
            try:
                with (out / f"{label}.log").open("w", encoding="utf-8") as log:
                    for line in proc.stdout:
                        log.write(line)
                        log.flush()
                        messages.put((label, line))
                        if label != "fetch":
                            continue
                        match = re.fullmatch(r"modsync-scratch-cleanup retry attempt=([1-4]) os_error=(5|32)\s*", line)
                        if match:
                            with mutex:
                                event("guardRetry", attempt=int(match[1]), osError=int(match[2]))
                                if handle is not None:
                                    require(kernel.CloseHandle(handle), "CloseHandle failed")
                                    handle = None
                                    event("payloadLockReleased")
                                    retry_seen.set()
                        if re.fullmatch(r"modsync-scratch-cleanup removed_after_retry attempts=[1-4]\s*", line):
                            require(retry_seen.is_set(), "Removal event preceded lock release")
                            with mutex:
                                event("guardRemovedAfterRetry")
                            removed.set()
            except Exception as error:
                reader_errors.put(str(error))

        thread = threading.Thread(target=read, daemon=True)
        threads.append(thread)
        thread.start()
        return proc

    try:
        receipt["firewall"] = firewall(binary, rule)
        scratch_root = tempfile.TemporaryDirectory(prefix="modsync-native-cleanup-")
        root = Path(scratch_root.name)
        for name in ("seed", "downloads", "settings", "scratch", "home", "cache"):
            (root / name).mkdir()
        env = {key: value for key, value in os.environ.items() if not key.startswith("MODSYNC_")}
        env.update({key: str(root / "home") for key in
                    ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME")})
        env.update(TEMP=str(root / "scratch"), TMP=str(root / "scratch"),
                   XDG_CACHE_HOME=str(root / "cache"), MODSYNC_ALLOW_LOOPBACK_P2P="1",
                   MODSYNC_P2P_TRANSPORT="direct")
        archive = root / "seed" / "locked.zip"
        expected = make_zip(archive, b"native Windows scratch cleanup proof\n" * 8192)
        receipt["expectedSha256"] = expected
        seed = launch("seed", ["torrent-derive", "--archive", str(archive), "--url", SHARED_URL,
                               "--settings-dir", str(root / "seed-settings"), "--no-proxy", "--seed",
                               "--tracker", "http://127.0.0.1:1/announce"], env)
        deadline = time.monotonic() + 60
        info = None
        while time.monotonic() < deadline:
            require(seed.poll() is None, "Seeder exited before reporting its peer")
            try:
                label, line = messages.get(timeout=0.2)
                candidate = json.loads(line)
                if label == "seed" and candidate.get("peer"):
                    info = candidate
                    break
            except (queue.Empty, ValueError, AttributeError):
                continue
        require(info is not None, "Seeder did not report a peer within 60s")
        port = int(info["peer"].rsplit(":", 1)[1])
        require(0 < port < 65536 and info["sha256"] == expected, "Invalid seeder metadata")
        relay = Relay(("127.0.0.1", port))
        settings = {"peerSharing": True, "peerKeepSharing": False,
                    "peerUploadWhileDownloading": False, "peerMode": "fallback",
                    "peerProxies": [], "peerProxyListUrl": None, "peerTrackerListUrl": [],
                    "peerTrackers": ["http://127.0.0.1:1/announce"],
                    "peerExtraPeers": [f"127.0.0.1:{relay.port}"]}
        settings_file = root / "settings" / "settings.json"
        settings_file.write_text(json.dumps(settings), encoding="utf-8")
        qualify_settings(settings_file.parent, settings_file)
        guide = root / "guide.toml"
        write_guide(guide, "22222222-2222-4222-8222-222222222222", "Cleanup proof",
                    "ExtractTo", SHARED_URL, archive.name)
        table = f'[Components.ResourceRegistry."{SHARED_URL}"]\n'
        metadata = "".join(f"{key} = {json.dumps(info[value])}\n" for key, value in
                           (("ContentHashSHA256", "sha256"), ("Magnet", "magnet"), ("TorrentInfo", "torrentInfo")))
        text = guide.read_text(encoding="utf-8")
        guide.write_text(text.replace(f'[Components.ResourceRegistry."{SHARED_URL}".Files]',
                                      table + metadata + f'\n[Components.ResourceRegistry."{SHARED_URL}".Files]'), encoding="utf-8")
        fetch = launch("fetch", ["fetch-downloads", "--input", str(guide), "--source-dir",
                                  str(root / "downloads"), "--settings-dir", str(root / "settings"),
                                  "--peer-mode", "fallback", "--plaintext"], env)
        deadline = time.monotonic() + 45
        child = None
        while time.monotonic() < deadline:
            require(fetch.poll() is None, "Fetch exited before scratch lock placement")
            candidates = [path for parent in (root / "scratch").glob(".modsync-peer-dl-*")
                          for path in parent.iterdir() if path.is_dir()]
            require(len(candidates) <= 1, "Ambiguous scratch children")
            if candidates:
                payloads = [path for path in candidates[0].rglob("*") if path.is_file()]
                require(len(payloads) <= 1, "Ambiguous torrent scratch payloads")
                if payloads:
                    child = candidates[0]
                    payload = payloads[0]
                    break
            time.sleep(0.01)
        require(child is not None, "fetch-downloads did not create DirectPeerSession scratch")
        # Lock the real payload: an extra sentinel would violate only_file().
        # GENERIC_READ; FILE_SHARE_READ|WRITE; OPEN_EXISTING. DELETE sharing omitted.
        with mutex:
            handle = kernel.CreateFileW(str(payload), 0x80000000, 3, None, 3, 0x80, None)
            require(handle != ctypes.c_void_p(-1).value, f"CreateFileW failed: {ctypes.get_last_error()}")
            require(not kernel.DeleteFileW(str(payload)) and ctypes.get_last_error() == 32,
                    "Payload lock did not produce ERROR_SHARING_VIOLATION")
            event("payloadLocked", deleteProbeOsError=32)
        # The actual transfer can complete only after the native payload lock is held.
        relay.release.set()
        code = fetch.wait(timeout=120)
        threads[-1].join(timeout=10)
        require(not threads[-1].is_alive(), "Fetch log reader did not settle")
        require(reader_errors.empty(), f"Log reader failed: {list(reader_errors.queue)}")
        require(code == 0, f"fetch-downloads exited {code}; inspect fetch.log")
        require(removed.is_set() and retry_seen.is_set(), "Actual guard retry/removal evidence missing")
        require(not child.exists(), "Guard scratch child remains")
        received = root / "downloads" / archive.name
        actual = hashlib.sha256(received.read_bytes()).hexdigest()
        require(actual == expected, "Downloaded archive SHA-256 mismatch")
        receipt.update(nativeAcceptance="passed", outputSha256=actual, expectedSha256=expected,
                       scope="debug production CLI DirectPeerSession TempDirGuard cleanup after native sharing violation")
    except Exception as error:
        receipt["error"] = str(error)
        raise
    finally:
        try:
            with mutex:
                if handle is not None and handle != ctypes.c_void_p(-1).value:
                    kernel.CloseHandle(handle)
            for proc in reversed(processes):
                if proc.poll() is None:
                    proc.kill()
                proc.wait(timeout=10)
            if relay:
                relay.close()
            for thread in threads:
                thread.join(timeout=5)
            if scratch_root:
                scratch_root.cleanup()
        except Exception as error:
            receipt.update(nativeAcceptance="unverified", cleanupError=str(error))
            raise
        finally:
            try:
                firewall(binary, rule, remove=True)
            except Exception as error:
                receipt.update(nativeAcceptance="unverified", firewallCleanupError=str(error))
                raise
            finally:
                (out / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print("Native Windows scratch cleanup acceptance passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
