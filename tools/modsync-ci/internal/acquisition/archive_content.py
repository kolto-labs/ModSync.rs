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
from urllib.parse import parse_qs, urlsplit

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
PINNED = frozenset(BODIES)
TGA = bytes.fromhex("00000200000000000000000001000100182033ccff")
TABLE = b"2DA V2.0\n\nvalue\n0 original\n"
LOOSE = {
    "loose.tga": ("Copy", "loose.tga", TGA),
    "loose.2da": ("Move", "loose.2da", TABLE),
    "rename.2da": ("Rename", "renamed.2da", TABLE),
}
BODIES.update({name: body for name, (_, _, body) in LOOSE.items()})
BODIES.update(
    {
        "unreferenced.tga": TGA,
        "archive-expected.2da": TABLE,
        "nested-only.tga": TGA,
        "restricted.tga": TGA,
        "loose-misnamed.tga": zip_bytes[:-22],
    }
)


class FixtureServer(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        url = urlsplit(self.path)
        if url.path == "/files/file/4242-archive-and-loose/":
            self.provider_page(url)
            return
        key = self.path.removeprefix("/")
        if key not in BODIES:
            self.send_error(404)
            return
        self.send_body(BODIES[key], "application/octet-stream", key)

    def provider_page(self, url):
        query = parse_qs(url.query)
        files = {
            "11": ("companion.zip", zip_bytes),
            "12": ("loose.tga", TGA),
            "13": ("sample.tga", TGA),
        }
        if release := query.get("r"):
            name, body = files[release[0]]
            self.send_body(body, "application/octet-stream", name)
        elif "csrfKey" in query:
            links = "".join(
                f'<a href="{url.path}?do=download&amp;r={release}" data-action="download">Download</a>'
                for release in files
            )
            self.send_body(f"<html><body>{links}</body></html>".encode(), "text/html")
        else:
            self.send_body(
                b'<html><body><input type="hidden" name="csrfKey" value="fixture_1"></body></html>',
                "text/html",
            )

    def do_HEAD(self):
        self.do_GET()

    def send_body(self, body, content_type, name=None):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        if name is not None:
            self.send_header("Content-Disposition", f'attachment; filename="{name}"')
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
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


def guide(work, name, url, instructions, *, pinned=True, name_by_registry=True):
    path = work / "guide.json"
    # Exercise both a registry filename and one revealed by Content-Disposition.
    entry = {"Files": {name: True}} if name_by_registry else {}
    if pinned:
        entry["ContentHashSHA256"] = sha(BODIES[name])
    path.write_text(
        json.dumps(
            {
                "thisMod": [
                    {
                        "Guid": "9e6f7e1d-cb01-43b1-b140-7e2f60ea04c0",
                        "Name": "Archive content fixture",
                        "IsSelected": True,
                        "ResourceRegistry": {url: entry},
                        "Instructions": instructions,
                    }
                ]
            }
        )
    )
    return path


def copy(source, action="Copy"):
    return {
        "Action": action,
        "Source": [f"<<modDirectory>>/{source}"],
        "Destination": "<<gameDirectory>>/override",
    }


def loose_instructions(name):
    if name == "unreferenced.tga":
        return []
    if name == "archive-expected.2da":
        return [
            copy(name),
            {"Action": "Extract", "Source": ["<<modDirectory>>/archive-*.2da"]},
        ]
    if name == "nested-only.tga":
        return [copy(f"extracted/{name}")]
    if name == "restricted.tga":
        return [dict(copy(name), Dependencies=["337e22db-3932-4d97-a880-7976a3ba47d7"])]
    if name in LOOSE:
        action, final, _ = LOOSE[name]
        if action == "Rename":
            return [
                {
                    "Action": action,
                    "Source": [f"<<modDirectory>>/{name}"],
                    "Destination": final,
                },
                copy(final),
            ]
        return [copy(name, action)]
    return [copy(name)]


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
        archive_positives = (
            "plain.bin.gz",
            "scene.cache",
            "outer.gz",
            "ordinary.dat",
            "good.rar",
        )
        positives = (*archive_positives, *LOOSE)
        for n, name in enumerate(BODIES):
            work = evidence / f"case-{n}"
            work.mkdir(mode=0o700)
            mods = work / "mods"
            mods.mkdir()
            url = f"https://127.0.0.1:{server.server_port}/{name}"
            pinned = name in PINNED
            instructions = [] if pinned else loose_instructions(name)
            args = [
                "fetch-downloads",
                "--input",
                guide(
                    work,
                    name,
                    url,
                    instructions,
                    pinned=pinned,
                    name_by_registry=name != "rename.2da",
                ),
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
            if not pinned:
                wrong = b"Different local bytes.\n"
                (mods / name).write_bytes(wrong)
                run(binary, *args, expected=None)
                assert (mods / name).read_bytes() == wrong
                (mods / name).write_bytes(BODIES[name])
            if name in {"ordinary.dat", "good.rar"}:
                continue
            for game in ("k1", "k2"):
                game_root = work / game
                install_mods = mods
                subprocess.run(
                    [str(kq), "init-game", "--game", game, "--output", str(game_root)],
                    check=True,
                    capture_output=True,
                )
                if pinned:
                    nested = Path(name).stem
                    member = "plain.bin" if name == "plain.bin.gz" else "member.bin"
                    instructions = [
                        {"Action": "Extract", "Source": [f"<<modDirectory>>/{name}"]},
                        copy(f"{nested}/{member}"),
                    ]
                    expected = payload if name == "plain.bin.gz" else payload_member
                else:
                    _, member, expected = LOOSE[name]
                    # Move and Rename consume their acquired source during install.
                    install_mods = work / f"{game}-mods"
                    install_mods.mkdir()
                    (install_mods / name).write_bytes((mods / name).read_bytes())
                before = tree(game_root)
                installed = run(
                    binary,
                    "install",
                    "--input",
                    guide(work, name, url, instructions, pinned=pinned),
                    "--game-dir",
                    game_root,
                    "--source-dir",
                    install_mods,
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
                installed_member = game_root / "override" / member
                assert installed_member.read_bytes() == expected
                assert after == {**before, f"override/{member}": sha(expected)}
                results[name][game] = {
                    "installed_bytes": len(expected),
                    "sha256": sha(expected),
                }
        provider_work = evidence / "provider-mixed-page"
        provider_work.mkdir()
        provider_mods = provider_work / "mods"
        provider_mods.mkdir()
        provider_guide = guide(
            provider_work,
            "loose.tga",
            "https://deadlystream.com/files/file/4242-archive-and-loose/",
            [
                copy("loose.tga"),
                {"Action": "Extract", "Source": ["<<modDirectory>>/companion.zip"]},
            ],
            pinned=False,
            name_by_registry=False,
        )
        fetched = run(
            binary,
            "fetch-downloads",
            "--input",
            provider_guide,
            "--source-dir",
            provider_mods,
            "--settings-dir",
            settings,
            "--scratch-dir",
            scratch,
            "--extra-ca-file",
            ca,
            "--deadlystream-base",
            f"https://127.0.0.1:{server.server_port}",
            "--peer-mode",
            "off",
            "--workers",
            "1",
            "--non-interactive",
        )
        (provider_work / "fetch.log").write_text(fetched.stdout + fetched.stderr)
        assert (provider_mods / "loose.tga").read_bytes() == TGA
        assert (provider_mods / "companion.zip").read_bytes() == zip_bytes
        assert not (provider_mods / "sample.tga").exists()
        results["provider-mixed-page"] = {"picked": ["companion.zip", "loose.tga"]}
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
