"""Install and verify the original Sky Study mod on a fresh K1 or K2 root."""

import argparse
import hashlib
import json
import subprocess
import sys
import zipfile
from pathlib import Path

TABLE = "camerastyle.2da"
MODULE = "modules/study.mod"
AREA = "atrium.are"
AREA_COMMENT = "Sky Study patched area"
ARCHIVE = "sky-study"
LOOSE_NAME = "studyloose.txt"
LOOSE_BYTES = b"Original Sky Study loose-file notice.\n"
NOTICES = (
    ("Copy", "studycopy.txt", b"Original Sky Study reference notice.\n"),
    ("Move", "studymove.txt", b"Original Sky Study installation note.\n"),
)
CHANGES = rf"""[Settings]
FileExists=1
InstallerMode=1
PlaintextLog=1

[TLKList]

[InstallList]

[2DAList]
Table0=camerastyle.2da

[camerastyle.2da]
ChangeRow0=study_camera

[study_camera]
RowLabel=1
distance=7

[GFFList]
File0={AREA}

[{AREA}]
!Destination=modules\study.mod
Comments={AREA_COMMENT}

[CompileList]

[SSFList]
"""


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def save_json(path: Path, value: object) -> None:
    path.write_text(
        json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def game_manifest(game: Path) -> dict[str, str]:
    return {
        path.relative_to(game).as_posix(): digest(path)
        for path in game.rglob("*")
        if path.is_file()
    }


def make_mod(work: Path, original_area: bytes) -> tuple[Path, Path]:
    mods = work / "mods"
    mods.mkdir()
    archive = mods / (ARCHIVE + ".zip")
    members = {
        "tslpatchdata/changes.ini": CHANGES.encode("ascii"),
        "tslpatchdata/" + AREA: original_area,
        **{"notices/" + name: data for _, name, data in NOTICES},
    }
    # Fix ZIP timestamps and permissions so the same source produces the same archive.
    with zipfile.ZipFile(archive, "x") as bundle:
        for name, data in members.items():
            entry = zipfile.ZipInfo(name)
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            bundle.writestr(entry, data)

    loose = mods / LOOSE_NAME
    loose.write_bytes(LOOSE_BYTES)
    guide = work / "guide.json"
    save_json(
        guide,
        {
            "thisMod": [
                {
                    "Guid": "9e6f7e1d-cb01-43b1-b140-7e2f60ea04c0",
                    "Name": "Sky Study camera and area",
                    "IsSelected": True,
                    "ResourceRegistry": {
                        f"https://example.invalid/{LOOSE_NAME}": {
                            "Files": {LOOSE_NAME: True},
                            "ContentHashSHA256": digest(loose),
                        }
                    },
                    "Instructions": [
                        {
                            "Action": "Extract",
                            "Source": ["<<modDirectory>>/" + archive.name],
                        },
                        *(
                            {
                                "Action": action,
                                "Source": [f"<<modDirectory>>/{ARCHIVE}/notices/{name}"],
                                "Destination": "<<gameDirectory>>/override",
                            }
                            for action, name, _ in NOTICES
                        ),
                        {
                            "Action": "Copy",
                            "Source": [f"<<modDirectory>>/{LOOSE_NAME}"],
                            "Destination": "<<gameDirectory>>/override",
                        },
                        {
                            "Action": "Patcher",
                            "Source": ["<<modDirectory>>/" + ARCHIVE],
                            "Destination": "<<gameDirectory>>",
                        },
                    ],
                }
            ]
        },
    )
    return guide, archive


def camera_table(kq: Path, game: Path) -> list[dict]:
    result = subprocess.check_output(
        [kq, "--no-cache", "--install", game, "cat", TABLE], text=True
    )
    resource = json.loads(result)
    if resource["path"].casefold() != "override/" + TABLE:
        raise ValueError("kq did not load the generated camera table from Override")
    return resource["content"]



def unpack_module(kq: Path, module: Path, output: Path) -> None:
    subprocess.run(
        [kq, "unpack", module, "-o", output], check=True, capture_output=True
    )


def area_document(kq: Path, path: Path) -> dict:
    return json.loads(
        subprocess.check_output([kq, "--no-cache", "export", path], text=True)
    )


def module_content_hash(module: Path) -> str:
    data = module.read_bytes()
    if len(data) < 160 or not data.startswith(b"MOD V1.0"):
        raise ValueError("expected the patched Odyssey MOD V1.0 capsule")
    # Build year and day are the only backend-specific bytes in this fixture.
    return hashlib.sha256(data[:32] + bytes(8) + data[40:]).hexdigest()


def run_logged(command: list, log: Path) -> str:
    with log.open("x", encoding="utf-8") as stream:
        result = subprocess.run(
            command, stdout=stream, stderr=subprocess.STDOUT, check=False
        )
    transcript = log.read_text(encoding="utf-8", errors="replace")
    if result.returncode:
        raise RuntimeError(
            f"{Path(command[0]).name} exited {result.returncode}\n{transcript[-3500:]}"
        )
    return transcript


def install_cli(args, work, game, guide, archive, log):
    (work / "settings").mkdir(mode=0o700)
    (work / "scratch").mkdir(mode=0o700)
    command = [
        args.modsync,
        "install",
        "--input",
        guide,
        "--game-dir",
        game,
        "--source-dir",
        archive.parent,
        "--settings-dir",
        work / "settings",
        "--scratch-dir",
        work / "scratch",
        "--component-checkpoints",
        "--patcher-engine",
        args.patcher_engine,
        "--non-interactive",
    ]
    if args.patcher is not None:
        command += ["--patcher", args.patcher, "--allow-processes"]
    return run_logged(command, log)


def install_gui(args, work, game, guide, archive, log):
    toml_guide = work / "guide.toml"
    run_logged([args.modsync, "convert", guide, toml_guide], work / "convert.log")
    report = work / "gui-report.json"
    backend = ["--patcher-engine", args.patcher_engine]
    if args.patcher is not None:
        backend += ["--patcher", args.patcher]
    run_logged(
        [
            sys.executable,
            Path(__file__).with_name("gui_rust.py"),
            "--binary",
            args.modsync,
            "--input",
            toml_guide,
            "--game-dir",
            game,
            "--archives",
            archive.parent,
            "--work-dir",
            work / "gui",
            "--report",
            report,
            "--complete-guide",
            "--timeout",
            "180",
            *backend,
        ],
        log,
    )
    result = json.loads(report.read_text(encoding="utf-8"))
    if (
        result["status"] != "installed"
        or not result["ui_completed"]
        or not result["complete_guide"]
    ):
        raise ValueError(f"desktop guide did not finish. See {report}")
    desktop = Path(result["evidence_directory"]) / "desktop.log"
    return desktop, result["receipt_sha256"]


def install(args: argparse.Namespace) -> None:
    work = args.work_dir.resolve()
    work.mkdir(mode=0o700, parents=True, exist_ok=False)
    game = work / "game"
    generated = json.loads(
        subprocess.check_output(
            [args.kq, "init-game", "--game", args.game, "--output", game], text=True
        )
    )
    if (
        generated["game"] != args.game
        or generated["entry_module"] != "study"
        or generated["dry_run"]
    ):
        raise ValueError("kq did not create the requested Sky Study root")
    manifest = game_manifest(game)
    save_json(work / "baseline-manifest.json", manifest)

    before = camera_table(args.kq, game)
    target = next((row for row in before if row["_row"] == "1"), None)
    if target is None or target["distance"] != "5" or target["name"] != "Default":
        raise ValueError("expected original Sky Study camera row 1 with distance 5")
    table = game / "override" / TABLE
    before_hash = manifest["override/" + TABLE]
    expected = [dict(row, distance="7") if row is target else row for row in before]
    module = game / MODULE
    before_module = work / "before-module"
    unpack_module(args.kq, module, before_module)
    expected_area = area_document(args.kq, before_module / AREA)
    comments = [field for field in expected_area["fields"] if field["label"] == "Comments"]
    if comments != [{"label": "Comments", "type": "ExoString", "value": ""}]:
        raise ValueError("expected an empty Comments field in the original area")
    comments[0]["value"] = AREA_COMMENT
    guide, archive = make_mod(work, (before_module / AREA).read_bytes())
    log = work / "install.log"
    desktop_receipt = None
    if args.mode == "gui":
        log, desktop_receipt = install_gui(args, work, game, guide, archive, log)
        transcript = log.read_text(encoding="utf-8", errors="replace")
    else:
        transcript = install_cli(args, work, game, guide, archive, log)
    if "Patcher install log " not in transcript:
        raise ValueError(f"no completed Patcher instruction in {log}")
    if args.patcher_engine == "ody-patcher":
        completion = "Built-in OdyPatcher: 2 configured, 2 completed, 0 skipped, 0 failed; 0 warnings, 0 errors"
    else:
        completion = (
            "[Result] action=install status=success exit_code=0 configured=2 "
            "completed=2 skipped=0 failed=0 warnings=0 errors=0"
        )
    if completion not in transcript:
        raise ValueError(f"unexpected patcher execution in {log}")
    after_hash = digest(table)
    if before_hash == after_hash or camera_table(args.kq, game) != expected:
        raise ValueError(
            "expected only the original camera distance to change from 5 to 7"
        )
    after_module = work / "after-module"
    unpack_module(args.kq, module, after_module)
    installed_area = after_module / AREA
    if area_document(args.kq, installed_area) != expected_area:
        raise ValueError("expected only the original area's Comments field to change")
    if game_manifest(after_module) != {
        **game_manifest(before_module),
        AREA: digest(installed_area),
    }:
        raise ValueError("unexpected module member changes outside the patched area")
    for action, name, data in NOTICES:
        extracted = archive.parent / ARCHIVE / "notices" / name
        if (game / "override" / name).read_bytes() != data:
            raise ValueError(f"{action} installed unexpected bytes for {name}")
        if extracted.is_file() != (action == "Copy"):
            raise ValueError(f"{action} left unexpected source state for {name}")
    if any(path.read_bytes() != LOOSE_BYTES for path in (
            archive.parent / LOOSE_NAME, game / "override" / LOOSE_NAME)):
        raise ValueError("copy of the pinned top-level loose file changed its contents")
    installed = game_manifest(game)
    expected_files = {
        **manifest,
        "override/" + TABLE: after_hash,
        MODULE: digest(module),
        "override/" + LOOSE_NAME: hashlib.sha256(LOOSE_BYTES).hexdigest(),
        **{"override/" + name: hashlib.sha256(data).hexdigest() for _, name, data in NOTICES},
    }
    if installed != expected_files:
        raise ValueError("unexpected game tree changes outside the camera, area and notices")
    save_json(work / "installed-manifest.json", installed)
    save_json(
        work / "comparison-manifest.json",
        {**installed, MODULE: module_content_hash(module)},
    )
    receipt = {
        "schema_version": 4,
        "mode": args.mode,
        "game": args.game,
        "patcher_engine": args.patcher_engine,
        "status": "installed",
        "guide_sha256": digest(guide),
        "archive_sha256": digest(archive),
        "loose_source_sha256": digest(archive.parent / LOOSE_NAME),
        "kq_sha256": digest(args.kq),
        "modsync_sha256": digest(args.modsync),
        "baseline_manifest_sha256": digest(work / "baseline-manifest.json"),
        "installed_manifest_sha256": digest(work / "installed-manifest.json"),
        "installed_comparison_sha256": digest(work / "comparison-manifest.json"),
        "area_comments": AREA_COMMENT,
        "install_log_sha256": digest(log),
        "backend_completion": completion,
        "resource": "override/" + TABLE,
        "row_label": "1",
        "column": "distance",
        "before": "5",
        "after": "7",
        "before_sha256": before_hash,
        "after_sha256": after_hash,
    }
    if desktop_receipt is not None:
        receipt["desktop_completion_receipt_sha256"] = desktop_receipt
    save_json(work / "receipt.json", receipt)
    print(json.dumps(receipt, sort_keys=True))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kq", required=True, type=Path)
    parser.add_argument("--modsync", required=True, type=Path)
    parser.add_argument("--game", required=True, choices=("k1", "k2"))
    parser.add_argument("--mode", choices=("cli", "gui"), default="cli")
    parser.add_argument("--work-dir", required=True, type=Path)
    parser.add_argument(
        "--patcher-engine", required=True, choices=("ody-patcher", "holo-patcher")
    )
    parser.add_argument("--patcher", type=Path, help="pinned HoloPatcher resources")
    args = parser.parse_args()
    if (args.patcher is not None) != (args.patcher_engine == "holo-patcher"):
        parser.error("--patcher must be supplied exactly for the holo-patcher backend")
    args.kq = args.kq.resolve(strict=True)
    args.modsync = args.modsync.resolve(strict=True)
    if args.patcher is not None:
        args.patcher = args.patcher.resolve(strict=True)
    install(args)


if __name__ == "__main__":
    main()
