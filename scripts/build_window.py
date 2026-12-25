"""Builds abc's window and puts it into the package, where an install takes it from: `uv run python scripts/build_window.py`.

A checkout runs its own build (`window.program`), so nothing there shows that the package still has an older window. The script
therefore writes down in `window/packaged.txt` which source the packaged program was built from, and a test compares the two
(`tests/test_window_package.py`). The program is built without the paths of the PC it is built on."""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WINDOW, NOTE = ROOT / "window", ROOT / "window" / "packaged.txt"
PACKAGED = ROOT / "src" / "agent_bridge" / "chat" / "abc-window.exe"


def source(window: Path = WINDOW) -> str:
    """A mark of all that goes into the program; line ends do not count, as Git changes them."""
    files = [window / "Cargo.toml", window / "Cargo.lock", *(p for part in ("src", "assets") for p in (window / part).rglob("*")
                                                             if p.is_file() and p.name != "tests.rs")]
    mark = hashlib.sha256()
    for path in sorted(files, key=lambda p: p.relative_to(window).as_posix()):
        held = path.read_bytes()
        mark.update(f"{path.relative_to(window).as_posix()}\n".encode() + hashlib.sha256(held if path.suffix == ".bin" else held.replace(b"\r\n", b"\n")).digest())
    return mark.hexdigest()


def main() -> int:
    homes = {Path(os.environ.get("CARGO_HOME") or Path.home() / ".cargo"): "cargo", ROOT: "abc"}
    flags = "\x1f".join(f"--remap-path-prefix={path}={name}" for path, name in homes.items())
    began = source()
    done = subprocess.run(["cargo", "build", "--release", *sys.argv[1:]], cwd=WINDOW, env={**os.environ, "CARGO_ENCODED_RUSTFLAGS": flags})
    if done.returncode:
        return done.returncode
    if source() != began:
        print("The source changed while it was built: run this again.", file=sys.stderr)
        return 1
    shutil.copyfile(WINDOW / "target" / "release" / PACKAGED.name, PACKAGED)
    NOTE.write_text(f"source {began}\nprogram {hashlib.sha256(PACKAGED.read_bytes()).hexdigest()}\n", encoding="utf-8", newline="\n")
    print(f"{PACKAGED.relative_to(ROOT)}: {PACKAGED.stat().st_size:,} bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
