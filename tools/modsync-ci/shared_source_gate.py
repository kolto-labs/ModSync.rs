#!/usr/bin/env python3
"""Verify cross-guide shared-source transfer between two independent ModSync hosts."""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path


SHARED_URL = "https://deadlystream.com/files/file/999999-shared-cross-guide-test/?do=download&r=424242"


def make_zip(path: Path, payload: bytes) -> str:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("override/test_shared.txt", payload)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run_json(binary: Path, args: list[str]) -> dict:
    proc = subprocess.run(
        [str(binary), *args],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"command failed ({proc.returncode}): {' '.join(args)}\n"
            f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
        )
    return json.loads(proc.stdout)


def write_guide(path: Path, guid: str, name: str, action: str, url: str, filename: str) -> None:
    content = f"""SchemaVersion = 2
Title = "{name} Guide"

[[Components]]
Guid = "{guid}"
Name = "{name}"
Author = "Test"
IsSelected = true

[[Components.Instructions]]
Guid = "{guid[:-4]}0001"
Action = "{action}"
Source = ["<<modDirectory>>/{filename}"]
Destination = "<<kotorDirectory>>/override"

[Components.ResourceRegistry."{url}".Files]
"{filename}" = true
"""
    path.write_text(content, encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify cross-guide shared-source transfer")
    parser.add_argument("--binary", required=True, help="Path to modsync CLI binary")
    args = parser.parse_args()
    binary = Path(args.binary).resolve()
    if not binary.is_file():
        print(f"binary not found: {binary}", file=sys.stderr)
        return 2

    with tempfile.TemporaryDirectory(prefix="modsync-shared-source-") as td:
        root = Path(td)
        host_a_dir = root / "host_a"
        host_b_dir = root / "host_b"
        settings_a = root / "settings_a"
        settings_b = root / "settings_b"
        for d in (host_a_dir, host_b_dir, settings_a, settings_b):
            d.mkdir(parents=True, exist_ok=True)
            os.chmod(d, 0o700)

        archive_v1 = host_a_dir / "shared_mod_v1.zip"
        archive_v2 = host_a_dir / "shared_mod_v2.zip"
        sha_v1 = make_zip(archive_v1, b"shared-mod-payload-version-1-" * 2048)
        sha_v2 = make_zip(archive_v2, b"shared-mod-payload-version-2-" * 2048)

        # 1. Verify deterministic idempotent derivation for v1 and distinct hash for v2.
        d1a = run_json(binary, ["torrent-derive", "--archive", str(archive_v1), "--url", SHARED_URL, "--settings-dir", str(settings_a)])
        d1b = run_json(binary, ["torrent-derive", "--archive", str(archive_v1), "--url", SHARED_URL, "--settings-dir", str(settings_b)])
        d2 = run_json(binary, ["torrent-derive", "--archive", str(archive_v2), "--url", SHARED_URL])

        assert d1a["sha256"] == sha_v1, f"sha mismatch: {d1a['sha256']} != {sha_v1}"
        assert d1a["info_hash"] == d1b["info_hash"], "same archive must produce identical info_hash across hosts"
        assert d1a["magnet"] == d1b["magnet"], "same archive must produce identical magnet across hosts"
        assert d1a["info_hash"] != d2["info_hash"], "different archive versions must produce different info_hash"
        assert sha_v2 != sha_v1

        # 2. Write two completely different guides sharing ONLY the plain download URL
        # (no magnet or sha256 metadata authored in either guide).
        guide_a = root / "guide_alpha.toml"
        guide_b = root / "guide_beta.toml"
        write_guide(
            guide_a,
            "11111111-1111-4111-8111-111111111111",
            "Alpha Mod Pack",
            "CopyFile",
            SHARED_URL,
            archive_v1.name,
        )
        write_guide(
            guide_b,
            "22222222-2222-4222-8222-222222222222",
            "Beta Variant Build",
            "ExtractTo",
            SHARED_URL,
            archive_v1.name,
        )

        # 3. Start Host A seeding the archive on loopback.
        seeder = subprocess.Popen(
            [
                str(binary),
                "torrent-derive",
                "--archive", str(archive_v1),
                "--url", SHARED_URL,
                "--settings-dir", str(settings_a),
                "--no-proxy",
                "--seed",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        listen_addr = None
        seeder_lines: list[str] = []
        try:
            deadline = time.monotonic() + 30.0
            while time.monotonic() < deadline:
                line = seeder.stdout.readline()
                if not line:
                    if seeder.poll() is not None:
                        break
                    time.sleep(0.05)
                    continue
                seeder_lines.append(line.rstrip())
                if line.lstrip().startswith("{"):
                    try:
                        info = json.loads(line)
                        peer = info.get("peer") or ""
                        if ":" in peer:
                            port = int(peer.rsplit(":", 1)[1])
                            if port > 0:
                                listen_addr = f"127.0.0.1:{port}"
                                break
                    except (ValueError, TypeError):
                        pass
                m = re.search(r"((?:127\.0\.0\.1|0\.0\.0\.0|\[::\]):(\d+))", line)
                if m:
                    port = int(m.group(2))
                    if port > 0:
                        listen_addr = f"127.0.0.1:{port}"
                        break
            if not listen_addr:
                raise RuntimeError(
                    "Host A seeder did not report a listening port.\n" + "\n".join(seeder_lines[-20:])
                )

            # 4. Configure Host B with Guide B (different guide, different GUID/instructions,
            # shared URL) pointing at Host A's loopback peer via settings.json.
            (settings_b / "settings.json").write_text(
                json.dumps(
                    {
                        "peerSharing": True,
                        "peerKeepSharing": False,
                        "peerMode": "fallback",
                        "peerExtraPeers": [listen_addr],
                        "peerProxyListUrl": None,
                        "peerTrackerListUrl": None,
                    }
                ),
                encoding="utf-8",
            )
            leecher = subprocess.run(
                [
                    str(binary),
                    "fetch-downloads",
                    "--input", str(guide_b),
                    "--source-dir", str(host_b_dir),
                    "--settings-dir", str(settings_b),
                    "--peer-mode", "fallback",
                    "--plaintext",
                ],
                capture_output=True,
                text=True,
                timeout=90,
            )
            if leecher.returncode != 0:
                raise RuntimeError(
                    f"Host B fetch-downloads failed (exit {leecher.returncode}):\n"
                    f"stdout:\n{leecher.stdout}\nstderr:\n{leecher.stderr}"
                )

            received = host_b_dir / archive_v1.name
            if not received.is_file():
                raise RuntimeError(f"Host B did not produce {received}")
            got_sha = hashlib.sha256(received.read_bytes()).hexdigest()
            if got_sha != sha_v1:
                raise RuntimeError(f"Host B archive SHA-256 mismatch: {got_sha} != {sha_v1}")
            print(
                f"shared_source_gate: OK (Host A [Alpha] -> Host B [Beta] on {listen_addr}, "
                f"info_hash={d1a['info_hash'][:12]}, sha256={got_sha[:12]})"
            )
        finally:
            seeder.terminate()
            try:
                seeder.wait(timeout=10)
            except subprocess.TimeoutExpired:
                seeder.kill()
                seeder.wait(timeout=5)
    return 0


if __name__ == "__main__":
    sys.exit(main())
