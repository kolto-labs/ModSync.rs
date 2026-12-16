"""Install the original Sky Study camera mod and inspect its effective in-game table."""

import argparse
import hashlib
import json
import subprocess
import sys
import zipfile
from pathlib import Path

TABLE = "camerastyle.2da"
ARCHIVE = "sky-study-camera"
CHANGES = """[Settings]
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


def make_mod(work: Path) -> tuple[Path, Path]:
    mods = work / "mods"
    mods.mkdir()
    archive = mods / (ARCHIVE + ".zip")
    # Fix ZIP timestamps and permissions so the same source produces the same archive.
    with zipfile.ZipFile(archive, "x") as bundle:
        entry = zipfile.ZipInfo("tslpatchdata/changes.ini")
        entry.create_system = 3
        entry.external_attr = 0o100644 << 16
        bundle.writestr(entry, CHANGES.encode("ascii"))

    guide = work / "guide.json"
    save_json(
        guide,
        {
            "thisMod": [
                {
                    "Guid": "9e6f7e1d-cb01-43b1-b140-7e2f60ea04c0",
                    "Name": "Sky Study camera distance",
                    "IsSelected": True,
                    "Instructions": [
                        {
                            "Action": "Extract",
                            "Source": ["<<modDirectory>>/" + archive.name],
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
            "--patcher-engine",
            args.patcher_engine,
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
    guide, archive = make_mod(work)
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
        completion = "Built-in OdyPatcher: 1 configured, 1 completed, 0 skipped, 0 failed; 0 warnings, 0 errors"
    else:
        completion = (
            "[Result] action=install status=success exit_code=0 configured=1 "
            "completed=1 skipped=0 failed=0 warnings=0 errors=0"
        )
    if completion not in transcript:
        raise ValueError(f"unexpected patcher execution in {log}")
    after_hash = digest(table)
    if before_hash == after_hash or camera_table(args.kq, game) != expected:
        raise ValueError(
            "expected only the original camera distance to change from 5 to 7"
        )
    installed = game_manifest(game)
    if installed != {**manifest, "override/" + TABLE: after_hash}:
        raise ValueError("unexpected file changes outside the single camera resource")
    save_json(work / "installed-manifest.json", installed)
    receipt = {
        "schema_version": 2,
        "mode": args.mode,
        "game": args.game,
        "patcher_engine": args.patcher_engine,
        "status": "installed",
        "guide_sha256": digest(guide),
        "archive_sha256": digest(archive),
        "kq_sha256": digest(args.kq),
        "modsync_sha256": digest(args.modsync),
        "baseline_manifest_sha256": digest(work / "baseline-manifest.json"),
        "installed_manifest_sha256": digest(work / "installed-manifest.json"),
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
    if args.mode == "gui" and args.patcher_engine != "ody-patcher":
        parser.error("the GUI template lane requires the built-in OdyPatcher")
    args.kq = args.kq.resolve(strict=True)
    args.modsync = args.modsync.resolve(strict=True)
    if args.patcher is not None:
        args.patcher = args.patcher.resolve(strict=True)
    install(args)


if __name__ == "__main__":
    main()
