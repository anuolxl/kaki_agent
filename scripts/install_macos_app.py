"""Install the real native Kaki bundle for an already installed Python environment."""

from __future__ import annotations

import argparse
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from kaki.macos_app import install_bundle


def default_executable():
    # uv run prepends the project venv to PATH; resolve the installed tool directory first.
    uv = shutil.which("uv")
    if not uv:
        return Path(shutil.which("kaki-app") or Path.home() / ".local/bin/kaki-app")
    try:
        result = subprocess.run([uv, "tool", "dir", "--bin"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        raise SystemExit("Cannot locate the uv tool entry; pass --executable explicitly") from None
    directory = result.stdout.strip()
    if result.returncode or not directory or not Path(directory).is_absolute():
        raise SystemExit("Cannot locate the uv tool entry; pass --executable explicitly")
    return Path(directory) / "kaki-app"


def install(destination: Path, executable: Path):
    if not executable.is_file():
        raise SystemExit("Install kaki-agent with uv tool install first")
    with executable.open("rb") as stream:
        first = stream.readline(4096).decode(errors="replace").strip()
    interpreter = shlex.split(first[2:])[0] if first.startswith("#!") else str(executable)
    if not Path(interpreter).is_file() or "python" not in Path(interpreter).name.lower():
        raise SystemExit("Use the uv-installed kaki-app entry or its Python interpreter")
    # 用入口本身的解释器生成bundle，避免Finder绑定到一次性的开发环境。
    if Path(interpreter).absolute() != Path(sys.executable).absolute():
        code = "from pathlib import Path;from kaki.macos_app import install_bundle;import sys;print(install_bundle(Path(sys.argv[1])))"
        subprocess.run([interpreter, "-c", code, str(destination)], check=True)
    else:
        print(install_bundle(destination))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--destination", type=Path, default=Path.home() / "Applications/Kaki.app")
    parser.add_argument(
        "--executable",
        type=Path,
        help="Installed kaki-app entry; defaults to the uv tool bin directory",
    )
    args = parser.parse_args()
    executable = args.executable if args.executable is not None else default_executable()
    install(args.destination.expanduser().absolute(), executable.expanduser().absolute())


if __name__ == "__main__":
    main()
