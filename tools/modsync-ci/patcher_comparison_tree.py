#!/usr/bin/env python3
"""Game-tree scanning, canonical JSON I/O, and canonical tree diffing."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat

from kotor_canonical import SCHEMA as CANONICAL_DIGESTS_SCHEMA


LIMIT = 128 * 1024 * 1024
NON_GAME_ARTIFACTS = frozenset({"unins000.dat", "override/nwscript.nss"})
CANONICAL_KEY_RE = re.compile(r"^\.[a-z0-9]+:[0-9a-f]{64}$")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("utf-8")


def value_hash(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def file_hash(path):
    with regular(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def regular(path):
    path = Path(path)
    require(stat.S_ISREG(path.lstat().st_mode), "Expected a regular nonsymlink file")
    return path


def load(path):
    path = regular(path)
    require(path.stat().st_size <= LIMIT, "JSON document exceeds 128 MiB")

    def unique(pairs):
        result = {}
        for key, value in pairs:
            require(key not in result, "Duplicate JSON key")
            result[key] = value
        return result

    return json.loads(path.read_bytes(), object_pairs_hook=unique,
                      parse_constant=lambda _: require(False, "Nonfinite JSON value"))


def write(path, value):
    body = canonical(value) + b"\n"
    require(len(body) <= LIMIT, "Export document exceeds 128 MiB")
    # An existing export is never overwritten, including through a link.
    with Path(path).open("xb") as stream:
        os.chmod(path, 0o600)
        stream.write(body)


def sha(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def retained(root, name, checksum):
    require(isinstance(name, str) and Path(name).name == name, "Unsafe retained document path")
    path = root / name
    require(file_hash(path) == checksum, "Retained document digest differs")
    return load(path)


def tree_valid(tree):
    require(set(tree) == {"rootMode", "entries"}, "Unexpected tree schema")
    modes = [tree["rootMode"]]
    require(isinstance(tree["entries"], dict), "Missing tree entries")
    for name, entry in tree["entries"].items():
        path = PurePosixPath(name)
        require(name and not path.is_absolute() and "\\" not in name
                and all(part not in ("", ".", "..") for part in name.split("/")),
                "Nonportable game path")
        expected = {"kind", "mode", "sha256", "size"} if entry.get("kind") == "file" else {"kind", "mode"}
        require(set(entry) == expected and entry["kind"] in ("file", "directory"),
                "Unsupported game tree entry")
        if entry["kind"] == "file":
            require(sha(entry["sha256"]) and type(entry["size"]) is int and entry["size"] >= 0,
                    "Invalid file identity")
        modes.append(entry["mode"])
    for mode in modes:
        require(set(mode) == {"readonly", "unix"} and type(mode["readonly"]) is bool
                and (mode["unix"] is None or type(mode["unix"]) is int), "Invalid game mode")


def _tree_mode(st):
    return {"readonly": (st.st_mode & 0o222) == 0, "unix": stat.S_IMODE(st.st_mode)}


def scan_game_tree(game_dir, *, max_workers=None):
    """Scan an installed game directory without checkpoints, hashing every regular file."""
    game_dir = Path(game_dir)
    root_stat = game_dir.lstat()
    require(stat.S_ISDIR(root_stat.st_mode), "Game directory must be a regular directory")
    entries = {}
    files = []
    for current, dirnames, filenames in os.walk(game_dir, followlinks=False):
        current_path = Path(current)
        dirnames.sort()
        filenames.sort()
        for dname in dirnames:
            full = current_path / dname
            st = full.lstat()
            require(stat.S_ISDIR(st.st_mode), "Symlinks or special files are forbidden in game directory")
            rel = full.relative_to(game_dir).as_posix()
            entries[rel] = {"kind": "directory", "mode": _tree_mode(st)}
        for fname in filenames:
            full = current_path / fname
            st = full.lstat()
            require(stat.S_ISREG(st.st_mode), "Symlinks or special files are forbidden in game directory")
            rel = full.relative_to(game_dir).as_posix()
            files.append((rel, full, _tree_mode(st), st.st_size))
    workers = min(8, (os.cpu_count() or 4) * 2) if max_workers is None else max_workers
    if len(files) >= 32 and workers > 1:
        files.sort(key=lambda item: (-item[3], item[0]))
        with ThreadPoolExecutor(max_workers=min(workers, len(files))) as pool:
            digests = list(pool.map(file_hash, (full for _, full, _, _ in files)))
    else:
        digests = [file_hash(full) for _, full, _, _ in files]
    for (rel, _, mode, size), digest in zip(files, digests):
        entries[rel] = {
            "kind": "file",
            "mode": mode,
            "sha256": digest,
            "size": size,
        }
    tree = {"rootMode": _tree_mode(root_stat), "entries": dict(sorted(entries.items()))}
    tree_valid(tree)
    return tree


def validate_canonical_digests(doc):
    require(isinstance(doc, dict) and doc.get("schema") == CANONICAL_DIGESTS_SCHEMA,
            "Unsupported canonical digests schema")
    objects = doc.get("objects")
    require(isinstance(objects, dict), "Missing canonical digests object map")
    for key, value in objects.items():
        require(isinstance(key, str) and CANONICAL_KEY_RE.fullmatch(key) is not None,
                "Invalid canonical digest key")
        require(isinstance(value, dict) and set(value) == {"format", "strict", "cross_backend"},
                "Invalid canonical digest value schema")
        require(isinstance(value["format"], str) and bool(value["format"])
                and sha(value["strict"]) and sha(value["cross_backend"]),
                "Invalid canonical digest entry")
    return objects


def _fold_tree(tree):
    folded = {}
    for path, entry in tree["entries"].items():
        low = path.lower()
        if low in NON_GAME_ARTIFACTS:
            continue
        require(low not in folded, f"Case collision within one lane: {low}")
        folded[low] = entry
    return folded


def _effective_identity(low_path, entry, canonical_objects, cross_backend):
    kind = entry["kind"]
    if kind != "file":
        return (kind,)
    raw_sha = entry["sha256"]
    ext = PurePosixPath(low_path).suffix
    if canonical_objects is not None:
        canon = canonical_objects.get(f"{ext}:{raw_sha}")
        if canon is not None:
            return ("file", canon["cross_backend" if cross_backend else "strict"])
    return ("file", raw_sha)


def differences(left, right, *, left_canonical=None, right_canonical=None, cross_backend=False):
    tree_valid(left)
    tree_valid(right)
    left_folded = _fold_tree(left)
    right_folded = _fold_tree(right)
    changes = []
    for path in sorted(left_folded.keys() | right_folded.keys()):
        before, after = left_folded.get(path), right_folded.get(path)
        left_id = None if before is None else _effective_identity(path, before, left_canonical, cross_backend)
        right_id = None if after is None else _effective_identity(path, after, right_canonical, cross_backend)
        if left_id != right_id:
            changes.append({"path": path, "change": "added" if before is None else "removed" if after is None else "changed",
                            "before": before, "after": after})
    return changes
