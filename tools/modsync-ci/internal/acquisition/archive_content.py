"""Exercise archive classification through the production CLI over loopback HTTPS."""

import argparse
import gzip
import hashlib
import http.server
import io
import json
import ssl
import subprocess
import tarfile
import threading
import zipfile
from pathlib import Path

from test_torrent_identity import ROOT, _make_loopback_ca

payload = bytes(512) + b"original mod data\x00" + bytes(range(255)) * 4
payload_member = b"Original archive content.\n"
tar_bytes = io.BytesIO()
with tarfile.open(fileobj=tar_bytes, mode="w", format=tarfile.USTAR_FORMAT) as tar:
    member = tarfile.TarInfo("member.bin")
    member.size = len(payload_member)
    tar.addfile(member, io.BytesIO(payload_member))
tar_bytes = tar_bytes.getvalue()
zip_bytes = io.BytesIO()
with zipfile.ZipFile(zip_bytes, "w") as archive:
    archive.writestr("member.bin", payload_member)
zip_bytes = zip_bytes.getvalue()
corrupt_header = bytearray(tar_bytes)
corrupt_header[0] ^= 1
BODIES = {
    "plain.bin.gz": gzip.compress(payload, mtime=0),
    "scene.cache": tar_bytes,
    "outer.gz": gzip.compress(tar_bytes, mtime=0),
    "ordinary.dat": b"PK is just a title here.\n",
    "misnamed.dat": zip_bytes[:-22],
    "broken.zip": zip_bytes[:-22],
    "broken.7z": b"7z\xbc\xaf\x27\x1c",
    "good.rar": (ROOT / "tests/fixtures/version.rar").read_bytes(),
    "broken.rar": b"Rar!\x1a\x07\x00",
    "broken-rar5.rar": b"Rar!\x1a\x07\x01\x00",
    "broken.tar.gz": gzip.compress(bytes(corrupt_header), mtime=0),
    "broken-trailer.tar.gz": gzip.compress(tar_bytes, mtime=0)[:-3],
    "declared.tar.gz": gzip.compress(payload, mtime=0),
    "broken-ustar.dat": bytes(corrupt_header),
}


class FixtureServer(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        key = self.path.removeprefix("/")
        if key not in BODIES:
            self.send_error(404)
            return
        body = BODIES[key]
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Disposition", f'attachment; filename="{key}"')
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


def run(binary, *args, expected=0):
    result = subprocess.run(
        [str(binary), *map(str, args)],
        text=True,
        capture_output=True,
        timeout=90,
        check=False,
    )
    if expected is None:
        assert result.returncode != 0, (args, result.stdout, result.stderr)
    else:
        assert result.returncode == expected, (args, result.stdout, result.stderr)
    return result


def sha(content):
    return hashlib.sha256(content).hexdigest()


def guide(work, name, url, instructions):
    path = work / "guide.json"
    path.write_text(
        json.dumps(
            {
                "thisMod": [
                    {
                        "Guid": "9e6f7e1d-cb01-43b1-b140-7e2f60ea04c0",
                        "Name": "Archive content fixture",
                        "IsSelected": True,
                        "ResourceRegistry": {
                            url: {
                                "Files": {name: True},
                                "ContentHashSHA256": sha(BODIES[name]),
                            }
                        },
                        "Instructions": instructions,
                    }
                ]
            }
        )
    )
    return path


def tree(root):
    return {
        f.relative_to(root).as_posix(): sha(f.read_bytes())
        for f in root.rglob("*")
        if f.is_file()
    }


def verify(binary, kq, evidence):
    settings = evidence / "settings"
    settings.mkdir(mode=0o700)
    scratch = evidence / "scratch"
    scratch.mkdir(mode=0o700)
    tls = evidence / "tls"
    tls.mkdir(mode=0o700)
    ca, cert, key = _make_loopback_ca(tls)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FixtureServer)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    results = {}
    try:
        positives = (
            "plain.bin.gz",
            "scene.cache",
            "outer.gz",
            "ordinary.dat",
            "good.rar",
        )
        for n, name in enumerate(BODIES):
            work = evidence / f"case-{n}"
            work.mkdir(mode=0o700)
            mods = work / "mods"
            mods.mkdir()
            url = f"https://127.0.0.1:{server.server_port}/{name}"
            args = [
                "fetch-downloads",
                "--input",
                guide(work, name, url, []),
                "--source-dir",
                mods,
                "--settings-dir",
                settings,
                "--scratch-dir",
                scratch,
                "--extra-ca-file",
                ca,
                "--peer-mode",
                "off",
                "--workers",
                "1",
                "--non-interactive",
            ]
            result = run(binary, *args, expected=0 if name in positives else None)
            (work / "fetch.log").write_text(result.stdout + result.stderr)
            if name not in positives:
                assert not (mods / name).exists(), name
                assert not [
                    p
                    for p in mods.iterdir()
                    if p.is_file() and not p.name.startswith(".modsync-")
                ], name
                results[name] = {"acquisition": "refused"}
                continue
            assert (mods / name).read_bytes() == BODIES[name]
            results[name] = {"acquisition": "passed", "sha256": sha(BODIES[name])}
            first = tree(mods)
            run(binary, *args)
            assert first == tree(mods)
            if name in {"ordinary.dat", "good.rar"}:
                continue
            for game in ("k1", "k2"):
                game_root = work / game
                subprocess.run(
                    [str(kq), "init-game", "--game", game, "--output", str(game_root)],
                    check=True,
                    capture_output=True,
                )
                nested = Path(name).stem
                member = "plain.bin" if name == "plain.bin.gz" else "member.bin"
                instructions = [
                    {"Action": "Extract", "Source": [f"<<modDirectory>>/{name}"]},
                    {
                        "Action": "Copy",
                        "Source": [f"<<modDirectory>>/{nested}/{member}"],
                        "Destination": "<<gameDirectory>>/override",
                    },
                ]
                expected = payload if name == "plain.bin.gz" else payload_member
                before = tree(game_root)
                installed = run(
                    binary,
                    "install",
                    "--input",
                    guide(work, name, url, instructions),
                    "--game-dir",
                    game_root,
                    "--source-dir",
                    mods,
                    "--settings-dir",
                    settings,
                    "--scratch-dir",
                    scratch,
                    "--non-interactive",
                    "--component-checkpoints",
                )
                (work / f"{game}-install.log").write_text(
                    installed.stdout + installed.stderr
                )
                after = tree(game_root)
                copy = game_root / "override" / member
                assert copy.read_bytes() == expected
                assert after == {**before, f"override/{member}": sha(expected)}
                results[name][game] = {
                    "installed_bytes": len(expected),
                    "sha256": sha(expected),
                }
    finally:
        server.shutdown()
        server.server_close()
    (evidence / "receipt.json").write_text(json.dumps(results, indent=2) + "\n")
    print(json.dumps(results, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--modsync", required=True, type=Path)
    parser.add_argument("--kq", required=True, type=Path)
    parser.add_argument(
        "--evidence",
        required=True,
        type=Path,
        help="A new directory for fixture outputs",
    )
    args = parser.parse_args()
    evidence = args.evidence.resolve()
    evidence.mkdir(mode=0o700)
    verify(args.modsync.resolve(strict=True), args.kq.resolve(strict=True), evidence)


if __name__ == "__main__":
    main()
