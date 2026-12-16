#!/usr/bin/env python3
"""Acquire a base KOTOR 1 or KOTOR 2 installation directly via SteamCMD."""
import argparse
import base64
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

APP_IDS = {
    "k1": "32370",
    "k2": "208580",
}
STEAMCMD_URL = "https://steamcdn-a.akamaihd.net/client/installer/steamcmd_linux.tar.gz"
CHECK_FILE = "chitin.key"


def app_id_for(game: str) -> str:
    key = (game or "").strip().lower()
    if key not in APP_IDS:
        raise ValueError(f"unsupported game: {game!r}")
    return APP_IDS[key]


def _bootstrap_steamcmd(work_dir: Path) -> Path:
    steamcmd_dir = work_dir / "steamcmd"
    steamcmd_dir.mkdir(parents=True, exist_ok=True)
    steamcmd = steamcmd_dir / "steamcmd.sh"
    if not steamcmd.is_file():
        archive = work_dir / "steamcmd_linux.tar.gz"
        subprocess.run(
            ["curl", "-fsSL", "--retry", "3", "--max-time", "120", "-o", str(archive), STEAMCMD_URL],
            check=True,
        )
        subprocess.run(["tar", "-xzf", str(archive), "-C", str(steamcmd_dir)], check=True)
        archive.unlink(missing_ok=True)
    subprocess.run(
        [str(steamcmd), "+quit"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
        timeout=300,
    )
    return steamcmd


def _run_attempt(cmd: list[str], log_path: Path, stdin_text: str | None = None) -> tuple[int, str]:
    proc = subprocess.run(
        cmd,
        input=stdin_text,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        timeout=2400,
    )
    output = proc.stdout or ""
    log_path.write_text(output, encoding="utf-8")
    return proc.returncode, output


def _quote_script_arg(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _write_runscript(
    work: Path,
    game_dir: Path,
    app_id: str,
    username: str,
    password: str | None = None,
    guard_code: str | None = None,
    no_prompt: bool = False,
) -> Path:
    lines = [
        "@ShutdownOnFailedCommand 1",
        "@sSteamCmdForcePlatformType windows",
    ]
    if no_prompt:
        lines.append("@NoPromptForPassword 1")
    lines.append(f"force_install_dir {_quote_script_arg(str(game_dir))}")
    login_parts = ["login", _quote_script_arg(username)]
    if password:
        login_parts.append(_quote_script_arg(password))
    if guard_code:
        login_parts.append(_quote_script_arg(guard_code))
    lines.append(" ".join(login_parts))
    lines.append(f"app_update {app_id} validate")
    lines.append("quit")
    script = work / "steamcmd-run.txt"
    fd = os.open(script, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")
    return script


def _strip_unneeded_files(game_dir: Path) -> None:
    steamapps = game_dir / "steamapps"
    if steamapps.is_dir():
        shutil.rmtree(steamapps, ignore_errors=True)
    for root, _, files in os.walk(game_dir):
        for name in files:
            if name.lower().endswith(".bik"):
                Path(root, name).unlink(missing_ok=True)


def _is_installed(rc: int, output: str, app_id: str, game_dir: Path) -> bool:
    return (
        rc == 0
        and (game_dir / CHECK_FILE).is_file()
        and f"Success! App '{app_id}' fully installed" in output
    )


def acquire(game: str, game_dir: Path, environ: dict[str, str], stagger_seconds: int = 0) -> None:
    app_id = app_id_for(game)
    username = environ.get("STEAM_USERNAME", "").strip()
    password = environ.get("STEAM_PASSWORD", "")
    config_vdf_b64 = environ.get("STEAM_CONFIG_VDF", "").strip()
    recovery = environ.get("STEAM_RECOVERY_CODE", "").strip()
    guard_codes = environ.get("STEAM_GUARD_CODES", "").strip()

    if not username or (not password and not config_vdf_b64):
        raise ValueError("STEAM_USERNAME and STEAM_PASSWORD (or STEAM_CONFIG_VDF) are required")

    if stagger_seconds > 0:
        time.sleep(stagger_seconds)

    game_dir = Path(game_dir).resolve()
    game_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="steamcmd-work-") as tmp:
        work = Path(tmp)
        steamcmd = _bootstrap_steamcmd(work)
        log_path = work / "steamcmd-attempt.log"

        def run_script_attempt(
            pw: str | None = None,
            code: str | None = None,
            no_prompt: bool = False,
        ) -> tuple[int, str]:
            script = _write_runscript(
                work, game_dir, app_id, username,
                password=pw, guard_code=code, no_prompt=no_prompt,
            )
            try:
                return _run_attempt([str(steamcmd), "+runscript", str(script)], log_path, stdin_text="")
            finally:
                script.unlink(missing_ok=True)

        rc, out = 1, ""
        if config_vdf_b64:
            cfg_dir = Path.home() / "Steam" / "config"
            cfg_dir.mkdir(parents=True, exist_ok=True)
            cfg_path = cfg_dir / "config.vdf"
            cfg_path.write_bytes(base64.b64decode(config_vdf_b64))
            os.chmod(cfg_path, 0o600)
            rc, out = run_script_attempt(no_prompt=True)
            if _is_installed(rc, out, app_id, game_dir):
                _strip_unneeded_files(game_dir)
                print(f"steam_game: installed {game} (AppID {app_id}) via saved session", flush=True)
                return

        if "Rate Limit Exceeded" not in out and password:
            rc, out = run_script_attempt(pw=password)
            if _is_installed(rc, out, app_id, game_dir):
                _strip_unneeded_files(game_dir)
                print(f"steam_game: installed {game} (AppID {app_id})", flush=True)
                return

        codes = [c for c in f"{recovery} {guard_codes}".split() if c]
        for idx, code in enumerate(codes, 1):
            if "Rate Limit Exceeded" in out:
                break
            rc, out = run_script_attempt(pw=password, code=code)
            if _is_installed(rc, out, app_id, game_dir):
                _strip_unneeded_files(game_dir)
                print(f"steam_game: installed {game} (AppID {app_id}) with guard code {idx}", flush=True)
                return

        if "Rate Limit Exceeded" in out:
            raise RuntimeError("SteamCMD rate limit exceeded; retry later")
        tail = " | ".join(line.strip() for line in out.splitlines()[-5:] if line.strip())
        raise RuntimeError(f"SteamCMD failed to install {game} (AppID {app_id}, exit {rc}): {tail[:240]}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Acquire base game files via SteamCMD")
    sub = parser.add_subparsers(dest="command", required=True)
    acq = sub.add_parser("acquire")
    acq.add_argument("--game", required=True, choices=sorted(APP_IDS))
    acq.add_argument("--game-dir", required=True)
    acq.add_argument("--stagger-seconds", type=int, default=0)
    args = parser.parse_args(argv)
    if args.command == "acquire":
        acquire(args.game, Path(args.game_dir), dict(os.environ), stagger_seconds=args.stagger_seconds)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"::error::steam_game: {exc}", flush=True)
        sys.exit(1)
