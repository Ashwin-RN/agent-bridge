"""The sub-agent adviser: by default abc asks every sub-agent of the Claude Code session it starts not to consult the
adviser unless its task says to, through a `SubagentStart` hook it registers in `initialize` and answers itself; the
`subagent-adviser` word of `claude_start` and `--claude-with`, and `all`, leave `initialize` as Claude Code gets it
without abc's hook.

Each test runs `abc` (`cli.main`) with Claude Code's route started on `tests/chat_standin.py` in place of `claude`, and
checks what the stand-in was sent: the `initialize` request, and abc's answer to each `hook_callback` the stand-in
sends in the middle of a turn, as Claude Code does when the model starts a sub-agent. No real CLI starts.
"""

from __future__ import annotations

import json
import sys
import threading
from pathlib import Path
from typing import Any

import pytest
from test_chat_claude_small_start import HOW, STANDIN, _abc, _save, _Screen, _steps

from agent_bridge.chat import app as app_module
from agent_bridge.chat import claude, cli, settings
from agent_bridge.chat.claude import ClaudeOrchestrator


def _hook_request(request_id: str, callback_id: str, event: str, **fields: Any) -> dict[str, Any]:
    """A `hook_callback` as Claude Code sends it, in the stand-in's fixture form."""
    hook_input = {"session_id": "00000000-0000-4000-8000-000000000001", "hook_event_name": event, **fields}
    return {"dir": "in", "msg": {"type": "control_request", "request_id": request_id,
                                 "request": {"subtype": "hook_callback", "callback_id": callback_id,
                                             "input": hook_input, "tool_use_id": None}}}


ANSWER = {"dir": "out", "msg": {"type": "control_response"}}


class Child:
    """The stand-in `claude`, playing the `stream` fixture's first turn with `hooks` sent right after abc's message."""

    def __init__(self, tmp_path: Path, hooks: list[dict[str, Any]]) -> None:
        steps = _steps()
        user = next(i for i, s in enumerate(steps) if s["dir"] == "out" and s["msg"].get("type") == "user")
        steps[user + 1:user + 1] = [step for hook in hooks for step in (hook, ANSWER)]
        fixture = tmp_path / "fixture.jsonl"
        fixture.write_text("".join(json.dumps(s) + "\n" for s in steps), encoding="utf-8")
        self.log = tmp_path / "standin.log"
        self.command = [sys.executable, str(STANDIN), str(fixture), str(self.log)]
        self.session_id = next(s["msg"]["session_id"] for s in steps
                               if s["dir"] == "in" and s["msg"].get("subtype") == "init")

    def orchestrator(self) -> ClaudeOrchestrator:
        return ClaudeOrchestrator(command=self.command, new_session_id=lambda: self.session_id)

    def written(self) -> list[dict[str, Any]]:
        rows = [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]
        return [r["msg"] for r in rows if r["k"] == "recv"]

    def initialize(self) -> dict[str, Any]:
        requests = [m["request"] for m in self.written()
                    if m.get("type") == "control_request" and m["request"].get("subtype") == "initialize"]
        assert len(requests) == 1, requests
        return requests[0]

    def answers(self) -> dict[str, dict[str, Any]]:
        """abc's answers to the stand-in's own requests, by request id."""
        return {m["response"]["request_id"]: m["response"] for m in self.written()
                if m.get("type") == "control_response"}


@pytest.fixture
def run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Makes the stand-in that `abc` will start, sending `hooks` in its turn."""
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(app_module, "ChatApp", _Screen)
    monkeypatch.setattr(cli, "textual_available", lambda: True)

    def make(*hooks: dict[str, Any]) -> Child:
        child = Child(tmp_path, list(hooks))
        monkeypatch.setattr(cli, "load_orchestrator", lambda name: (child.orchestrator(), None))
        return child

    return make


@HOW
def test_by_default_abc_registers_one_subagent_start_hook_for_every_agent_type(run: Any, how: str) -> None:
    child = run()
    assert _abc(how) == 0
    hooks = child.initialize()["hooks"]
    assert [name for name in hooks if name != "PostToolUse"] == ["SubagentStart"]  # nothing else for the main conversation
    [group] = hooks["SubagentStart"]
    assert "matcher" not in group and group["hookCallbackIds"] == [claude.SUBAGENT_HOOK]


def test_each_subagent_start_is_answered_with_the_instruction(run: Any, capsys: pytest.CaptureFixture[str]) -> None:
    child = run(_hook_request("cc_1", claude.SUBAGENT_HOOK, "SubagentStart", agent_id="a1", agent_type="Explore"),
                _hook_request("cc_2", claude.SUBAGENT_HOOK, "SubagentStart", agent_id="a2",
                              agent_type="my-plugin:reviewer"),
                _hook_request("cc_3", claude.SUBAGENT_HOOK, "SubagentStart", agent_id="a1", agent_type="Explore"))
    assert _abc("print") == 0
    told = {"hookSpecificOutput": {"hookEventName": "SubagentStart", "additionalContext": claude.SUBAGENT_NOTE}}
    answers = child.answers()
    assert {rid: (a["subtype"], a["response"]) for rid, a in answers.items()} == {
        rid: ("success", told) for rid in ("cc_1", "cc_2", "cc_3")}
    assert sum(claude.SUBAGENT_NOTE in json.dumps(m) for m in child.written()) == 3  # in the answers only
    assert "Walnut trees" in capsys.readouterr().out  # the run went on to its answer


@HOW
@pytest.mark.parametrize("word", [settings.CLAUDE_SUBAGENT_ADVISER, settings.CLAUDE_ALL])
@pytest.mark.parametrize("where", ["settings", "flag"])
def test_the_switch_leaves_initialize_as_claude_code_gets_it_without_abc(run: Any, how: str, word: str,
                                                                         where: str) -> None:
    child = run()
    if where == "settings":
        _save({word: True})
        assert _abc(how, "--claude-results", "whole") == 0
    else:
        assert _abc(how, "--claude-with", word, "--claude-results", "whole") == 0
    assert child.initialize() == {"subtype": "initialize", "hooks": None}


def test_a_callback_id_abc_did_not_register_gets_the_not_handled_error_and_the_session_goes_on(
        run: Any, capsys: pytest.CaptureFixture[str]) -> None:
    child = run(_hook_request("cc_1", "someone_else", "PreToolUse", tool_name="Bash", tool_input={"command": "ls"}),
                _hook_request("cc_2", claude.SUBAGENT_HOOK, "Stop"))
    assert _abc("print") == 0
    answers = child.answers()
    assert answers["cc_1"] == {"subtype": "error", "request_id": "cc_1",
                               "error": "This chat host does not handle 'hook_callback' requests."}
    assert (answers["cc_2"]["subtype"], answers["cc_2"]["response"]) == ("success", {})  # its own id, another event
    assert "Walnut trees" in capsys.readouterr().out


@pytest.mark.parametrize("where", ["settings", "flag"])
def test_with_the_switch_on_even_abcs_own_callback_id_is_not_handled(run: Any, where: str) -> None:
    child = run(_hook_request("cc_1", claude.SUBAGENT_HOOK, "SubagentStart", agent_id="a1", agent_type="Explore"))
    if where == "settings":
        _save({settings.CLAUDE_SUBAGENT_ADVISER: True})
        assert _abc("print") == 0
    else:
        assert _abc("print", "--claude-with", settings.CLAUDE_SUBAGENT_ADVISER) == 0
    assert child.answers()["cc_1"]["subtype"] == "error"


@pytest.mark.parametrize("callback_id", [[claude.SUBAGENT_HOOK], {"id": claude.SUBAGENT_HOOK}, 7, None])
def test_a_callback_id_that_is_not_text_gets_the_not_handled_error_and_the_session_goes_on(
        run: Any, capsys: pytest.CaptureFixture[str], callback_id: Any) -> None:
    child = run(_hook_request("cc_1", callback_id, "SubagentStart", agent_id="a1", agent_type="Explore"))
    codes: list[int] = []  # run with a bound: a request left unanswered would keep the stand-in waiting for ever
    runner = threading.Thread(target=lambda: codes.append(_abc("print")), daemon=True)
    runner.start()
    runner.join(30)
    assert codes == [0], "abc did not answer the request, and the run never ended"
    assert child.answers()["cc_1"] == {"subtype": "error", "request_id": "cc_1",
                                       "error": "This chat host does not handle 'hook_callback' requests."}
    assert "Walnut trees" in capsys.readouterr().out
