#!/usr/bin/env python3
"""Build a Windows PingStrike launcher ZIP using only standard libraries.

The generated executable is a small native launcher that starts the Python
server/client scripts. It does not bundle Python; players still need Python
3.10+ installed, preserving the project's frugal zero-dependency model.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
LAUNCHER_SOURCE = ROOT / "windows" / "PingStrikeLauncher.c"
LAUNCHER_EXE = DIST / "PingStrike.exe"


def run(command: list[str]) -> None:
    """Run one compiler command and raise with the captured failure context."""

    completed = subprocess.run(command, cwd=ROOT, check=False)
    if completed.returncode != 0:
        raise RuntimeError(f"command failed with exit code {completed.returncode}: {' '.join(command)}")


def build_launcher() -> Path:
    """Compile the native Windows launcher with the first available compiler."""

    DIST.mkdir(parents=True, exist_ok=True)
    gcc = shutil.which("gcc")
    if gcc:
        run([gcc, "-Os", "-Wall", "-Wextra", "-Werror", "-o", str(LAUNCHER_EXE), str(LAUNCHER_SOURCE)])
        return LAUNCHER_EXE

    cl = shutil.which("cl")
    if cl:
        run([cl, "/nologo", "/O2", "/Fe:" + str(LAUNCHER_EXE), str(LAUNCHER_SOURCE)])
        return LAUNCHER_EXE

    raise RuntimeError("no supported C compiler found; install MSVC Build Tools or MinGW gcc")


def create_zip() -> Path:
    """Create a player-ready ZIP containing the launcher and game scripts."""

    archive = DIST / "PingStrike-Windows.zip"
    files = [
        LAUNCHER_EXE,
        ROOT / "README.md",
        ROOT / "server.py",
        ROOT / "client.py",
        ROOT / "start_game.sh",
    ]
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as package:
        for path in files:
            package.write(path, arcname=path.name)
    return archive


def parse_args(argv: list[str]) -> argparse.Namespace:
    """Parse package command options."""

    parser = argparse.ArgumentParser(description="Build PingStrike.exe and PingStrike-Windows.zip.")
    parser.add_argument("--skip-zip", action="store_true", help="Only compile dist/PingStrike.exe.")
    return parser.parse_args(argv)


def main(argv: list[str]) -> int:
    """Program entry point.

    Returns:
        Process exit code.
    """

    args = parse_args(argv)
    try:
        exe = build_launcher()
        print(f"built {exe}")
        if not args.skip_zip:
            archive = create_zip()
            print(f"built {archive}")
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
