"""install.sh's tests once more under dash, a plain POSIX sh with no bash in it (Git for Windows ships one).

The tests of test_install_scripts.py and test_install_scripts_fixes.py are collected here again, for install.sh only,
with their sh pointed at dash; their bodies are the same functions. The stand-ins keep their #!/bin/sh, so only
install.sh itself runs under dash.
"""

from __future__ import annotations

import shutil
import types
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

import test_install_scripts as base
import test_install_scripts_fixes as fixes
from test_install_scripts import box, sh_box, tty_box  # noqa: F401
from test_install_scripts_fixes import rbox  # noqa: F401


def _find_dash() -> str | None:
    if base.SH:
        for candidate in (Path(base.SH).parent / "dash.exe", Path(base.SH).parent / "dash"):
            if candidate.is_file():
                return str(candidate)
    return shutil.which("dash")


DASH = _find_dash()

pytestmark = pytest.mark.skipif(DASH is None or base.SH is None, reason="no dash beside sh: install.sh ran under sh only")


@pytest.fixture(autouse=True)
def _sh_is_dash(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(base, "SH", DASH)


def _for_sh(func: Callable[..., Any]) -> Callable[..., Any]:
    """A copy of a test function, run with the sh kind of box only."""
    copy = types.FunctionType(func.__code__, func.__globals__, func.__name__, func.__defaults__, func.__closure__)
    copy.__dict__.update(func.__dict__)
    copy.__kwdefaults__ = func.__kwdefaults__
    copy.__annotations__ = func.__annotations__
    return pytest.mark.parametrize("box", ["sh"], indirect=True)(copy)


for _module in (base, fixes):
    for _name, _func in list(vars(_module).items()):
        if _name.startswith("test_") and callable(_func) and not _name.startswith("test_ps_") and "iex" not in _name:
            assert _name not in globals(), _name
            globals()[_name] = _for_sh(_func)


@pytest.mark.parametrize("box", ["sh"], indirect=True)
def test_the_tests_here_run_install_sh_under_dash(box: base.Box) -> None:  # noqa: F811
    assert Path(box.command([])[0]).stem == "dash"
    assert Path(box.command([])[0]).parent in box.path
