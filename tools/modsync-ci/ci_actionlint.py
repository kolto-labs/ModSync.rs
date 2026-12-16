#!/usr/bin/env python3
"""Run the pinned Linux x64 Actionlint with ShellCheck and Pyflakes enabled."""

import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile


def download(url: str, checksum: str, target: Path) -> None:
    subprocess.run([
        "curl", "--fail", "--location", "--silent", "--show-error",
        "--retry", "3", "--retry-all-errors", "--max-time", "20",
        "--output", str(target), url,
    ], check=True)
    if hashlib.sha256(target.read_bytes()).hexdigest() != checksum:
        raise SystemExit(f"Checksum mismatch for {target.name}")


def main() -> None:
    if shutil.which("shellcheck") is None:
        raise SystemExit("ShellCheck is required on the hosted Linux runner")
    with tempfile.TemporaryDirectory(prefix="modsync-actionlint-") as directory:
        tools = Path(directory)
        archive = tools / "actionlint.tar.gz"
        wheel = tools / "pyflakes.whl"
        download(
            "https://github.com/rhysd/actionlint/releases/download/v1.7.12/"
            "actionlint_1.7.12_linux_amd64.tar.gz",
            "8aca8db96f1b94770f1b0d72b6dddcb1ebb8123cb3712530b08cc387b349a3d8",
            archive,
        )
        download(
            "https://files.pythonhosted.org/packages/c2/2f/"
            "81d580a0fb83baeb066698975cb14a618bdbed7720678566f1b046a95fe8/"
            "pyflakes-3.4.0-py2.py3-none-any.whl",
            "f742a7dbd0d9cb9ea41e9a24a918996e8170c799fa528688d40dd582c8265f4f",
            wheel,
        )
        actionlint = tools / "actionlint"
        with tarfile.open(archive, "r:gz") as package:
            with package.extractfile("actionlint") as binary:
                actionlint.write_bytes(binary.read())
        actionlint.chmod(0o700)
        pyflakes = tools / "pyflakes"
        pyflakes.write_text('#!/bin/sh\nexec python3 -m pyflakes "$@"\n', encoding="utf-8")
        pyflakes.chmod(0o700)
        subprocess.run(
            [str(actionlint), "-color", "-config-file", ".github/actionlint.yaml",
             "-pyflakes", str(pyflakes)],
            env=dict(os.environ, PYTHONPATH=str(wheel), GOMAXPROCS="2"),
            check=True,
        )


if __name__ == "__main__":
    main()
