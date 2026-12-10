"""`abc` start-up: arguments, the missing-Textual line and lazy loading of an orchestrator."""

from __future__ import annotations

import subprocess
import sys

import pytest

from agent_bridge.chat import cli


def test_abc_without_textual_prints_one_install_line_and_exits_1() -> None:
    code = (
        "import sys\n"
        "sys.modules['textual'] = None\n"  # makes `import textual` fail, as if the extra were not installed
        "from agent_bridge.chat.cli import main\n"
        "sys.exit(main(['--demo']))\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert done.returncode == 1
    lines = done.stderr.strip().splitlines()
    assert len(lines) == 1 and "agent-bridge[chat]" in lines[0]
    assert done.stdout == ""


def test_cli_module_imports_without_textual() -> None:
    code = "import sys\nsys.modules['textual'] = None\nimport agent_bridge.chat.cli\nprint('ok')\n"
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0 and done.stdout.strip() == "ok"


def test_missing_orchestrator_is_one_line(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(cli, "ORCHESTRATORS", {"claude": "agent_bridge.chat.not_built_here:Missing"})
    assert cli.main(["--orchestrator", "claude"]) == 1
    err = capsys.readouterr().err.strip().splitlines()
    assert len(err) == 1 and "claude orchestrator is not in this install" in err[0]


def test_orchestrator_is_loaded_by_name_only_when_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "ORCHESTRATORS", {"probe": "collections:OrderedDict"})
    made, problem = cli.load_orchestrator("probe")
    assert problem is None and type(made).__name__ == "OrderedDict"
    made, problem = cli.load_orchestrator("nope")
    assert made is None and "no orchestrator called 'nope'" in (problem or "")


def test_every_flag_reaches_the_session_options() -> None:
    args = cli.build_parser().parse_args([
        "--orchestrator", "claude", "--model", "big", "--effort", "high", "--mode", "plan", "--continue",
        "--resume", "abc123", "--dangerously-skip-permissions", "--chrome",
    ])
    options = cli.session_options(args, cwd="/somewhere")
    assert (options.cwd, options.model, options.effort, options.mode) == ("/somewhere", "big", "high", "plan")
    assert options.continue_last and options.skip_permissions and options.chrome
    assert options.resume == "abc123"
    assert cli.build_parser().parse_args(["--demo"]).demo


def test_help_names_abc_doctor() -> None:
    from agent_bridge.chat import cli

    help_text = " ".join(cli.build_parser().format_help().split())
    assert ("To check what abc needs: abc doctor. It writes nothing itself (Codex, asked for its version and "
            "sign-in, keeps its own helper files under its home, as any codex command does).") in help_text


def test_the_install_hint_offers_no_install_by_a_package_index_name() -> None:
    import re

    from agent_bridge.chat import cli

    hint = cli.INSTALL_HINT
    for word in ("pip install", "pipx", "uvx", "uv pip"):
        assert word not in hint, word
    assert re.findall(r'"agent-bridge\[chat\]([^"]*)"', hint) == [" @ git+https://github.com/Ashwin-RN/agent-bridge"]
    assert "https://github.com/Ashwin-RN/agent-bridge/blob/main/docs/install.md#install-abc-with-one-line" in hint
