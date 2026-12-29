"""Admit a digest-bound full-stock template bundle, with optional exact extraction."""
import argparse
import hashlib
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path


def pinned_hex(value, length):
    return isinstance(value, str) and re.fullmatch(f"[0-9a-f]{{{length}}}", value)


def digest(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Expected a regular bundle file: {path.name}")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verify_file(path, metadata):
    if not pinned_hex(metadata.get("sha256"), 64) or digest(path) != metadata["sha256"]:
        raise ValueError(f"Bundle checksum mismatch: {path.name}")
    if "bytes" in metadata and path.stat().st_size != metadata["bytes"]:
        raise ValueError(f"Bundle size mismatch: {path.name}")


def decode_layout(path, metadata, output):
    limit = metadata.get("decoded_bytes")
    if (type(limit) is not int or limit < 1 or
            not pinned_hex(metadata.get("decoded_sha256"), 64)):
        raise ValueError(f"Invalid decoded file identity: {path.name}")
    hash_state = hashlib.sha256()
    size = 0
    with subprocess.Popen(["zstd", "--quiet", "--decompress", "--stdout", "--", path],
                          stdout=subprocess.PIPE) as unpack:
        try:
            for block in iter(lambda: unpack.stdout.read(1024 * 1024), b""):
                size += len(block)
                if size > limit:
                    raise ValueError(f"Decoded layout exceeds its recorded length: {path.name}")
                hash_state.update(block)
                if output is not None:
                    output.write(block)
            if unpack.wait() != 0:
                raise ValueError(f"Layout decompression failed: {path.name}")
        except BaseException:
            if unpack.poll() is None:
                unpack.kill()
            unpack.wait()
            raise
    if size != limit or hash_state.hexdigest() != metadata["decoded_sha256"]:
        raise ValueError(f"Decoded layout identity mismatch: {path.name}")


def admit(bundle, manifest_sha, consumer, generator, game, output):
    manifest_path = bundle / "manifest.json"
    if not pinned_hex(manifest_sha, 64) or digest(manifest_path) != manifest_sha:
        raise ValueError("The reviewed bundle manifest checksum does not match")
    manifest = json.loads(manifest_path.read_text())
    if manifest.get("schema_version") != 1:
        raise ValueError("Unsupported bundle schema")
    for label, expected in (("consumer_source", consumer), ("generator_source", generator)):
        if not pinned_hex(expected, 40) or manifest.get(label) != expected:
            raise ValueError(f"Bundle does not identify the requested {label}")
    layout = bundle / f"{game}-stock-layout.json.zst"
    authored = bundle / "authored-inventory.json"
    layout_metadata = manifest["editions"][game]
    authored_metadata = manifest["authored_inventory"]
    if layout_metadata["file"] != layout.name or authored_metadata["file"] != authored.name:
        raise ValueError("Bundle manifest contains an unexpected file name")
    verify_file(layout, layout_metadata)
    verify_file(authored, authored_metadata)
    authored_edition = json.loads(authored.read_text())["editions"][game]
    if not isinstance(authored_edition.get("resource_cardinalities"), dict):
        raise ValueError("Authored structured inventory is incomplete")
    if output is None:
        decode_layout(layout, layout_metadata, None)
    else:
        if output.exists():
            raise ValueError("Use a new admitted output directory")
        with tempfile.TemporaryDirectory(prefix=".stock-input-", dir=output.parent) as staging:
            complete = Path(staging) / "inputs"
            complete.mkdir(mode=0o700)
            with (complete / "stock-layout.json").open("xb") as destination:
                decode_layout(layout, layout_metadata, destination)
            shutil.copyfile(authored, complete / "authored-inventory.json")
            if digest(complete / "authored-inventory.json") != authored_metadata["sha256"]:
                raise ValueError("Authored inventory changed during extraction")
            complete.rename(output)
    return {"game": game, "manifest_sha256": manifest_sha,
            "stock_layout_sha256": layout_metadata["decoded_sha256"],
            "authored_inventory_sha256": authored_metadata["sha256"],
            "consumer_source": consumer, "generator_source": generator}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--consumer", required=True)
    parser.add_argument("--generator", required=True)
    parser.add_argument("--game", choices=("k1", "k2"), required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(admit(args.bundle, args.manifest_sha256, args.consumer,
                               args.generator, args.game, args.output), sort_keys=True))
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"Stock template inputs rejected: {error}\n")


if __name__ == "__main__":
    main()
