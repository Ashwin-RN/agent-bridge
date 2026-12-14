"""A plain `abc recall` runs without asking on Claude Code, in the modes that ask; anything more is still asked about.

No real CLI starts: the stand-in `claude` of `test_chat_tools_wiring` plays a turn in which Claude Code asks about each
command, and abc's answers are read from what it wrote back. In print mode a command abc has to ask about is refused,
so "allow" is the lookup let through and "deny" is everything else.
"""

from __future__ import annotations

from typing import Any

import pytest
from test_chat_tools_wiring import _abc, places, run  # noqa: F401

from agent_bridge.chat import cli

PLAIN = ['abc recall "which files did the fix change?"', "abc recall 'what was K (first) & now?'", "abc recall --id 12"]
MORE = [
    'abc recall "x"; del notes.txt',
    'abc recall "x" && rm notes.txt',
    'abc recall "x" | sh',
    'abc recall "x" > notes.txt',
    'abc recall "$(rm notes.txt)"',
    'abc recall "`rm notes.txt`"',
    'abc recall "a\\" ; rm notes.txt ; \\"b"',
    'abc recall "a\u201d ; del notes.txt ; \u201cb"',
    'abc recall "x"\nrm notes.txt',
    'HOME=/tmp abc recall "x"',
    'abc recall "x" "y"',
    "abc recall --id 3; rm notes.txt",
    "abc recall x",
    'abc record delete --all --yes',
    './abc recall "x"',
]


def asks(commands: list[str], tool: str = "Bash") -> list[dict[str, Any]]:
    return [{"dir": "in", "msg": {"type": "control_request", "request_id": f"perm_{n}",
                                  "request": {"subtype": "can_use_tool", "tool_name": tool,
                                              "input": {"command": command, "description": "look it up"},
                                              "tool_use_id": f"toolu_{n}"}}}
            for n, command in enumerate(commands)]


def answered(child: Any, commands: list[str]) -> list[dict[str, Any]]:
    answers = child.answers()
    return [answers[f"perm_{n}"]["response"] for n in range(len(commands))]


def test_a_plain_recall_is_let_through_once_and_no_rule_is_saved(run: Any) -> None:  # noqa: F811
    assert cli.main(["migrate", "--apply"]) == 0  # the work record is there, so the model can reach `abc recall`
    child = run(*asks(PLAIN))
    assert _abc("print", "--mode", "default") == 0
    assert answered(child, PLAIN) == [
        {"behavior": "allow", "updatedInput": {"command": command, "description": "look it up"}} for command in PLAIN]


def test_a_recall_with_anything_more_is_still_asked_about(run: Any) -> None:  # noqa: F811
    assert cli.main(["migrate", "--apply"]) == 0
    child = run(*asks(MORE))
    assert _abc("print", "--mode", "default") == 0
    assert [answer["behavior"] for answer in answered(child, MORE)] == ["deny"] * len(MORE)


def test_a_recall_through_another_shell_tool_is_still_asked_about(run: Any) -> None:  # noqa: F811
    assert cli.main(["migrate", "--apply"]) == 0
    child = run(*asks(PLAIN, tool="PowerShell"))
    assert _abc("print", "--mode", "default") == 0
    assert [answer["behavior"] for answer in answered(child, PLAIN)] == ["deny"] * len(PLAIN)


@pytest.mark.parametrize("flags", [(), ("--record", "off")])
def test_with_no_work_record_a_recall_is_asked_about_like_any_command(run: Any, flags: tuple[str, ...]) -> None:  # noqa: F811
    if flags:
        assert cli.main(["migrate", "--apply"]) == 0  # made, and turned off for this start
    child = run(*asks(PLAIN))
    assert _abc("print", "--mode", "default", *flags) == 0
    assert [answer["behavior"] for answer in answered(child, PLAIN)] == ["deny"] * len(PLAIN)
