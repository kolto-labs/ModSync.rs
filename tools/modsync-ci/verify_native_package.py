"""Verify an unpublished ModSync release lane and stage its shipped executable."""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath, PureWindowsPath
import shutil
import subprocess
import tarfile
import zipfile


def require(condition, reason):
    if not condition:
        raise SystemExit(reason)


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def only(paths, description):
    paths = list(paths)
    require(len(paths) == 1, f"Expected one {description}, found {paths}")
    return paths[0]


def extract_zip(archive, output):
    with zipfile.ZipFile(archive) as source:
        for entry in source.infolist():
            path = PurePosixPath(entry.filename)
            require(path.parts and not path.is_absolute()
                    and not PureWindowsPath(entry.filename).drive
                    and not {"..", "."}.intersection(path.parts)
                    and "\\" not in entry.filename,
                    f"Unsafe package member {entry.filename!r}")
            require(entry.external_attr >> 28 != 0xA, f"Symlink in package: {entry.filename}")
        source.extractall(output)


def verify_version(args, lane, package, build):
    if args.legacy_package_version is None:
        version = lane.get("version")
        require(isinstance(version, str) and version
                and package.get("version") == version and build.get("version") == version,
                "Lane, package and build must record the same version")
        return version

    # The older Windows release job recorded the requested version in its
    # command, native smoke test, and build-bound Windows resource receipt.
    version = args.legacy_package_version
    require("windows" in args.target and all("version" not in r for r in (lane, package, build)),
            "The alternate version check only admits the older Windows receipt shape")
    command = lane.get("packageCommand", [])
    versions = [value for flag, value in zip(command, command[1:]) if flag == "--version"]
    require(versions == [version]
            and lane.get("smokeTest", {}).get("output") == f"modsync {version}",
            "Older package command or native smoke version does not match")
    resource_path = args.artifact / "produced/resources.obj.json"
    resource = read(resource_path)
    require(resource.get("schemaVersion") == 1 and resource.get("target") == args.target
            and resource.get("version") == f"{version}.0"
            and digest(resource_path) == build["windowsResources"]["receiptSha256"],
            "Build-bound Windows resource version does not match")
    return version


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact", type=Path, required=True)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--receipt", type=Path, required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--target", required=True)
    parser.add_argument("--run", required=True)
    parser.add_argument("--attempt", required=True)
    parser.add_argument("--legacy-package-version")
    args = parser.parse_args()

    lane_path = args.artifact / "lane.json"
    package_path = only((args.artifact / "packages").glob("*.receipt.json"), "package receipt")
    build_path = args.artifact / "produced/build-receipt.json"
    lane, package, build = (read(path) for path in (lane_path, package_path, build_path))
    version = verify_version(args, lane, package, build)
    for name, record in (("lane", lane), ("package", package), ("build", build)):
        require(record["schemaVersion"] == 1 and record["sourceCommit"] == args.commit
                and record["target"] == args.target and record["publication"] is False, f"Wrong {name} identity")
    require(str(lane["runId"]) == args.run and str(lane["runAttempt"]) == args.attempt
            and lane["status"] == "packaged-smoke-tested", "Wrong or incomplete package run")
    lock_file = subprocess.check_output(
        ["git", "-C", str(args.source), "show", f"{args.commit}:Cargo.lock"]
    )
    lock_hashes = {hashlib.sha256(lock_file).hexdigest()}
    if "windows" in args.target and b"\r\n" not in lock_file:
        # The package producer hashes the runner's working-tree bytes.
        lock_hashes.add(hashlib.sha256(lock_file.replace(b"\n", b"\r\n")).hexdigest())
    lock = build["cargoLockSha256"]
    require(build["status"] == "built" and lock in lock_hashes
            and digest(build_path) == package["buildReceiptSha256"], "Build receipt mismatch")
    leaf = package["archive"]
    require(leaf == Path(leaf).name and "/" not in leaf and "\\" not in leaf,
            "Invalid package filename")
    archive = package_path.with_name(leaf)
    require(digest(archive) == package["sha256"], "Package archive digest mismatch")

    args.output.mkdir(parents=True)
    try:
        if archive.name.endswith(".zip"):
            extract_zip(archive, args.output)
        elif archive.name.endswith(".tar.gz"):
            with tarfile.open(archive) as tar:
                tar.extractall(args.output, filter="data")
        else:
            raise SystemExit(f"Unsupported package archive {archive.name}")

        manifest_path = only(args.output.rglob("modsync-package.json"), "package manifest")
        manifest = read(manifest_path)
        require(digest(manifest_path) == package["manifestSha256"]
                and manifest["sourceCommit"] == args.commit and manifest["target"] == args.target
                and manifest["version"] == version and manifest["publication"] is False
                and manifest["cargoLockSha256"] == lock, "Package manifest mismatch")
        mac = args.target.endswith("apple-darwin")
        windows = "windows" in args.target
        root = manifest_path.parents[2] if mac else manifest_path.parent
        filename = "modsync.exe" if windows else "modsync"
        relative = f"Contents/MacOS/{filename}" if mac else filename
        binary = root / relative
        for record in manifest["files"]:
            path = root / record["path"]
            require(path.is_relative_to(root) and path.resolve().is_relative_to(root.resolve())
                    and path.is_file() and path.stat().st_size == record["size"]
                    and digest(path) == record["sha256"], f"Package file mismatch: {path}")
        internal_build = manifest_path.parent / "build-receipt.json" if mac else root / "Resources/build-receipt.json"
        require(digest(internal_build) == digest(build_path), "Embedded build receipt differs")
        binary_sha = digest(binary)
        require(binary_sha == build["binaries"]["modsync"], "Shipped executable differs from build receipt")
        launcher_sha = None
        if windows:
            launcher_sha = digest(root / "modsync-gui.exe")
            require(launcher_sha == build["binaries"]["modsync-gui"],
                    "Shipped GUI launcher differs from build receipt")
        args.receipt.write_text(json.dumps({
            "sourceCommit": args.commit, "target": args.target, "runId": args.run,
            "runAttempt": args.attempt, "version": version, "publication": False,
            "archiveSha256": package["sha256"], "buildReceiptSha256": digest(build_path),
            "manifestSha256": digest(manifest_path), "binarySha256": binary_sha,
            "binaryPath": str(binary.resolve()),
            **({"launcherSha256": launcher_sha} if launcher_sha else {}),
        }, indent=2) + "\n", encoding="utf-8")
    except BaseException:
        shutil.rmtree(args.output)
        raise


if __name__ == "__main__":
    main()
