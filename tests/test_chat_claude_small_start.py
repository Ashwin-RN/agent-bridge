"""The small start of Claude Code: what abc leaves out of the session it starts, and the switches that put each part
back, from the settings file and from the command line, on the screen and with `-p`.

Each test runs `abc` (`cli.main`) with Claude Code's route started on `tests/chat_standin.py` in place of `claude`,
behind a small wrapper that writes down the connectors variable as the child sees it, and checks what the stand-in
was given: its arguments and that variable. The screen is a stand-in that opens the session and closes it once it is
ready; `-p` runs as it does, one turn played from the `stream` fixture. Each test has its own state folder, so its
own settings file. No real CLI starts.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from agent_bridge.chat import app as app_module
from agent_bridge.chat import claude, cli, settings
from agent_bridge.chat.claude import ClaudeOrchestrator
from agent_bridge.chat.contract import SessionEnded, SessionOptions, SessionReady

FIXTURES = Path(__file__).parent / "fixtures" / "chat"
STANDIN = Path(__file__).parent / "chat_standin.py"
WAIT = 15.0
# Writes down the variable (in any case of its name) as the child has it, then plays the stand-in.
WRAPPER = """\
import json, os, runpy, sys
env_log, name, standin, *rest = sys.argv[1:]
with open(env_log, "a", encoding="utf-8") as fh:
    fh.write(json.dumps({key: value for key, value in os.environ.items() if key.upper() == name}) + "\\n")
sys.argv = [standin, *rest]
runpy.run_path(standin, run_name="__main__")
"""
ALL_TOOLS = [tool for names in claude.LEFT_OUT_TOOLS.values() for tool in names]


def _steps() -> list[dict[str, Any]]:
    """The `stream` fixture up to the end of its first turn: Claude Code's start and one answer."""
    lines = (FIXTURES / "stream.jsonl").read_text(encoding="utf-8").splitlines()
    steps = [json.loads(line) for line in lines]
    end = next(i for i, s in enumerate(steps) if s["dir"] == "in" and s["msg"].get("type") == "result")
    return steps[:end + 1]


class Claude:
    """Claude Code's route on the stand-in, as `load_orchestrator` hands it to `abc`, and what the child was given."""

    def __init__(self, tmp_path: Path) -> None:
        steps = _steps()
        fixture = tmp_path / "fixture.jsonl"
        fixture.write_text("".join(json.dumps(s) + "\n" for s in steps), encoding="utf-8")
        wrapper = tmp_path / "claude_env.py"
        wrapper.write_text(WRAPPER, encoding="utf-8")
        self.log, self.env_log = tmp_path / "standin.log", tmp_path / "env.log"
        session_id = next(s["msg"]["session_id"] for s in steps
                          if s["dir"] == "in" and s["msg"].get("subtype") == "init")
        self.command = [sys.executable, str(wrapper), str(self.env_log), claude.CONNECTORS_ENV, str(STANDIN),
                        str(fixture), str(self.log)]
        self.new_session_id = lambda: session_id

    def orchestrator(self, **kwargs: Any) -> ClaudeOrchestrator:
        return ClaudeOrchestrator(command=self.command, new_session_id=self.new_session_id, **kwargs)

    def argv(self) -> list[str]:
        rows = [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]
        starts = [r for r in rows if r["k"] == "start"]
        assert len(starts) == 1, starts
        return starts[0]["argv"]

    def connectors_env(self) -> dict[str, str]:
        rows = [json.loads(line) for line in self.env_log.read_text(encoding="utf-8").splitlines()]
        assert len(rows) == 1, rows
        return rows[0]

    def disallowed(self) -> list[list[str]]:
        """Each `--disallowedTools` the child was given (by either of its names), with the words it holds."""
        argv = self.argv()
        found: list[list[str]] = []
        for i, word in enumerate(argv):
            name, eq, value = word.partition("=")
            if name in claude.DISALLOWED_FLAGS:
                if eq:
                    found.append(value.split(","))  # a comma list, as Claude Code reads it
                    continue
                words: list[str] = []
                for after in argv[i + 1:]:
                    if after.startswith("-"):
                        break
                    words.append(after)
                found.append(words)
        return found

    def left_out(self) -> set[str]:
        """The parts the child was started without, as the child's arguments and environment show them."""
        tools = {tool for words in self.disallowed() for tool in words}
        parts = {part for part, names in claude.LEFT_OUT_TOOLS.items() if set(names) <= tools}
        if self.connectors_env() == {claude.CONNECTORS_ENV: claude.CONNECTORS_OFF}:
            parts.add("connectors")
        return parts


class _Screen:
    """Stands in for `ChatApp`: opens the session, waits until it is ready, and closes it."""

    def __init__(self, orchestrator: Any, options: SessionOptions, **asks: Any) -> None:
        self.orchestrator, self.options = orchestrator, options
        self.return_code = 0

    def run(self) -> None:
        asyncio.run(self._open_and_close())

    async def _open_and_close(self) -> None:
        ready = asyncio.Event()

        async def pump() -> None:
            async for event in self.orchestrator.events():
                if isinstance(event, (SessionReady, SessionEnded)):
                    ready.set()

        task = asyncio.create_task(pump())
        await self.orchestrator.start(self.options)
        await asyncio.wait_for(ready.wait(), WAIT)
        await self.orchestrator.close()
        await asyncio.wait_for(task, WAIT)

    def session_to_reopen(self) -> str | None:
        return None


@pytest.fixture
def child(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Claude:
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.delenv(claude.CONNECTORS_ENV, raising=False)
    stand_in = Claude(tmp_path)
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (stand_in.orchestrator(), None))
    monkeypatch.setattr(app_module, "ChatApp", _Screen)
    monkeypatch.setattr(cli, "textual_available", lambda: True)
    return stand_in


def _save(claude_start: Any) -> None:
    path = settings.default_settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"claude_start": claude_start}), encoding="utf-8")


def _abc(how: str, *flags: str) -> int:
    """`abc` on the screen, or `abc -p` with one message."""
    argv = [*flags, "-p", "hello"] if how == "print" else list(flags)
    return cli.main(argv)


HOW = pytest.mark.parametrize("how", ["screen", "print"])


@HOW
def test_by_default_claude_starts_without_the_connectors_and_the_three_tool_groups(child: Claude, how: str) -> None:
    assert _abc(how) == 0
    assert child.connectors_env() == {claude.CONNECTORS_ENV: claude.CONNECTORS_OFF}
    assert child.disallowed() == [ALL_TOOLS]
    assert child.left_out() == set(settings.CLAUDE_PARTS)


@HOW
@pytest.mark.parametrize("part", settings.CLAUDE_PARTS)
def test_each_part_saved_on_in_the_settings_file_is_put_back(child: Claude, how: str, part: str) -> None:
    _save({part: True})
    assert _abc(how) == 0
    assert child.left_out() == set(settings.CLAUDE_PARTS) - {part}


@HOW
@pytest.mark.parametrize("part", settings.CLAUDE_PARTS)
def test_each_part_given_on_the_command_line_is_put_back(child: Claude, how: str, part: str) -> None:
    assert _abc(how, "--claude-with", part) == 0
    assert child.left_out() == set(settings.CLAUDE_PARTS) - {part}


@HOW
def test_a_comma_list_on_the_command_line_puts_back_each_part_it_names(child: Claude, how: str) -> None:
    first, *_, last = settings.CLAUDE_PARTS
    assert _abc(how, "--claude-with", f"{first},{last}") == 0
    assert child.left_out() == set(settings.CLAUDE_PARTS) - {first, last}


@HOW
def test_all_from_the_settings_file_starts_claude_as_it_starts_by_itself(child: Claude, how: str) -> None:
    _save({settings.CLAUDE_ALL: True})
    assert _abc(how) == 0
    assert child.disallowed() == [] and child.connectors_env() == {}


@HOW
def test_all_on_the_command_line_starts_claude_as_it_starts_by_itself(child: Claude, how: str) -> None:
    assert _abc(how, "--claude-with", settings.CLAUDE_ALL) == 0
    assert child.disallowed() == [] and child.connectors_env() == {}


def test_the_command_line_wins_over_the_settings_file(child: Claude) -> None:
    _save({settings.CLAUDE_ALL: True})
    assert _abc("print", "--claude-with", cli.CLAUDE_NONE) == 0
    assert child.left_out() == set(settings.CLAUDE_PARTS)


def test_a_part_saved_off_stays_out(child: Claude) -> None:
    _save({part: False for part in settings.CLAUDE_PARTS})
    assert _abc("print") == 0
    assert child.left_out() == set(settings.CLAUDE_PARTS)


@HOW
def test_the_users_own_connectors_value_wins(child: Claude, how: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(claude.CONNECTORS_ENV, "true")
    assert _abc(how) == 0
    assert list(child.connectors_env().values()) == ["true"]
    assert child.disallowed() == [ALL_TOOLS]


def test_a_word_the_flag_does_not_take_is_refused(child: Claude, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as done:
        cli.main(["--claude-with", "workflow,everything", "-p", "hello"])
    assert done.value.code == 2
    assert "--claude-with" in capsys.readouterr().err
    assert not child.log.exists()


def test_a_value_of_the_wrong_type_is_left_out_with_one_line(child: Claude, capsys: pytest.CaptureFixture[str]) -> None:
    part = settings.CLAUDE_PARTS[1]
    _save({part: "yes"})
    assert _abc("print") == 0
    err = capsys.readouterr().err
    assert f"claude_start.{part}" in err and str(settings.default_settings_path()) in err
    assert child.left_out() == set(settings.CLAUDE_PARTS)


def test_a_key_this_abc_does_not_know_is_no_problem_and_survives_a_save(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"claude_start": {"later_part": True, settings.CLAUDE_PARTS[0]: True}}),
                    encoding="utf-8")
    loaded = settings.load_settings(path)
    assert loaded.problem is None and loaded.claude_start == {settings.CLAUDE_PARTS[0]: True}
    assert loaded.save(("vim",), True) is None
    assert json.loads(path.read_text(encoding="utf-8"))["claude_start"] == {"later_part": True,
                                                                            settings.CLAUDE_PARTS[0]: True}


# --- the user's own --disallowedTools ---------------------------------------------------------------------------


async def _start_and_close(child: Claude, options: SessionOptions) -> None:
    await _Screen(child.orchestrator(), options)._open_and_close()


async def test_the_users_own_disallowed_tools_are_kept_beside_abcs(tmp_path: Path,
                                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(claude.CONNECTORS_ENV, raising=False)
    child = Claude(tmp_path)
    theirs = ("--disallowedTools", "Bash(rm:*)", "WebFetch", "--strict-mcp-config", "--disallowed-tools=NotebookEdit")
    await _start_and_close(child, SessionOptions(cwd=str(tmp_path), extra_args=theirs,
                                                 left_out=frozenset(settings.CLAUDE_PARTS)))
    assert child.disallowed() == [[*ALL_TOOLS, "Bash(rm:*)", "WebFetch", "NotebookEdit"]]
    assert "--strict-mcp-config" in child.argv()


async def test_with_nothing_left_out_the_users_own_flags_go_as_they_were_given(tmp_path: Path,
                                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(claude.CONNECTORS_ENV, raising=False)
    child = Claude(tmp_path)
    theirs = ("--disallowed-tools", "WebFetch", "--strict-mcp-config")
    await _start_and_close(child, SessionOptions(cwd=str(tmp_path), extra_args=theirs))
    assert child.argv()[-len(theirs):] == list(theirs)
    assert child.disallowed() == [["WebFetch"]] and child.connectors_env() == {}


async def test_no_value_of_the_users_flag_becomes_an_argument_of_its_own(tmp_path: Path,
                                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(claude.CONNECTORS_ENV, raising=False)
    child = Claude(tmp_path)
    theirs = ("--disallowedTools=--dangerously-skip-permissions", "--disallowed-tools", "Bash(rm:*)")
    await _start_and_close(child, SessionOptions(cwd=str(tmp_path), extra_args=theirs,
                                                 left_out=frozenset(settings.CLAUDE_PARTS)))
    argv = child.argv()
    assert "--dangerously-skip-permissions" not in argv
    words = [word for word in argv if word.partition("=")[0] in claude.DISALLOWED_FLAGS]
    assert words == [f"--disallowedTools={','.join([*ALL_TOOLS, '--dangerously-skip-permissions', 'Bash(rm:*)'])}"]
