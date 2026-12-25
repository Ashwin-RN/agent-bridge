"""The window's program in the package is the one of this source (`scripts/build_window.py`). Twice an install got an older window
than its code, and a checkout, which runs its own build, did not show it."""

from __future__ import annotations

import hashlib
import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).parents[1] / "scripts" / "build_window.py"
_spec = importlib.util.spec_from_file_location("build_window", SCRIPT)
build = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build)
AGAIN = "the window's source changed after its program was put into the package: run scripts/build_window.py"


def test_an_install_gets_the_window_of_this_source():
    said = dict(line.split() for line in build.NOTE.read_text(encoding="utf-8").splitlines())
    assert said["source"] == build.source(), AGAIN
    assert said["program"] == hashlib.sha256(build.PACKAGED.read_bytes()).hexdigest(), AGAIN


def test_the_packaged_window_names_no_folder_of_the_pc_it_was_built_on():
    assert b"\\Users\\" not in build.PACKAGED.read_bytes()


def test_a_changed_source_is_noticed_and_line_ends_are_not(tmp_path):
    for name, held in {"Cargo.toml": "a\n", "Cargo.lock": "b\n", "src/main.rs": "one\ntwo\n", "src/app/tests.rs": "t\n", "assets/x.bin": "1\r\n"}.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_bytes(held.encode())
    first = build.source(tmp_path)
    (tmp_path / "src/main.rs").write_bytes(b"one\r\ntwo\r\n")
    (tmp_path / "src/app/tests.rs").write_bytes(b"other\n")
    assert build.source(tmp_path) == first
    for name, held in {"src/main.rs": b"one\n", "assets/x.bin": b"1\n", "src/new.rs": b""}.items():
        before = build.source(tmp_path)
        (tmp_path / name).write_bytes(held)
        assert build.source(tmp_path) != before
