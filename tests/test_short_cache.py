"""How long Claude Code keeps what it has read: shorter where nobody types, as a sub-agent of abc's, `abc -p` and a
job of the bridge's, and as Claude Code sets it itself in the window."""

import asyncio
from pathlib import Path

import pytest
from headless import headless

from agent_bridge.backends.claude import ClaudeRunner
from agent_bridge.chat import claude, cli
from agent_bridge.chat.agents import routes
from test_bridge_review_fixes import _request, _settings
from test_chat_claude_small_start import Claude

NAME = claude.SHORT_CACHE_ENV
SHORT = {NAME: claude.SHORT_CACHE}


@pytest.fixture(autouse=True)
def nothing_said(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.delenv("CLAUDECODE", raising=False)
    for name in (NAME, "ENABLE_PROMPT_CACHING_1H", "FORCE_PROMPT_CACHING_5M"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def child(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Claude:
    stand_in = Claude(tmp_path)
    stand_in.command[stand_in.command.index(claude.CONNECTORS_ENV)] = NAME  # the variable the stand-in writes down
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (stand_in.orchestrator(), None))
    headless(monkeypatch)
    return stand_in


@pytest.mark.parametrize(("argv", "given"), [
    (["-p", "hello"], SHORT),
    ([], {}),  # the window: the user may think for longer than five minutes
])
def test_print_mode_gets_the_short_cache_and_the_window_does_not(child: Claude, argv: list[str], given: dict) -> None:
    assert cli.main(argv) == 0
    assert child.connectors_env() == given


def test_print_mode_that_goes_on_with_a_conversation_keeps_the_long_one() -> None:
    options = [cli.session_options(cli.build_parser().parse_args([*argv, "-p", "hello"]))
               for argv in ([], ["--continue"], ["--resume", "s-1"])]
    assert [one.short_cache for one in options] == [True, False, False]


async def _helpers_child(child: Claude, tmp_path: Path) -> dict[str, str]:
    lead = cli.session_options(cli.build_parser().parse_args([]))
    options = routes.job_options(lead, route="claude", mode="read", cwd=str(tmp_path), model=None, effort=None,
                                 job_id="a1", settings=_settings(tmp_path))
    helper = child.orchestrator()
    await asyncio.wait_for(helper.start(options), 20)
    await helper.close()
    return child.connectors_env()


async def test_a_sub_agent_of_abc_s_gets_the_short_cache(child: Claude, tmp_path: Path) -> None:
    assert await _helpers_child(child, tmp_path) == SHORT


async def test_the_user_s_own_value_wins(child: Claude, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(NAME, "1h")
    assert await _helpers_child(child, tmp_path) == {NAME: "1h"}
    assert ClaudeRunner(_settings(tmp_path)).build_env(_request(tmp_path))[NAME] == "1h"


def test_a_claude_job_of_the_bridge_gets_it_unless_the_user_chose_otherwise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = ClaudeRunner(_settings(tmp_path))
    assert runner.build_env(_request(tmp_path))[NAME] == claude.SHORT_CACHE
    monkeypatch.setenv("ENABLE_PROMPT_CACHING_1H", "1")
    assert NAME not in runner.build_env(_request(tmp_path))
