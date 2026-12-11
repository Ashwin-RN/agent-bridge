"""agy route: `read_limits()` (contract rule 15), read by running `agy usage --json` as a side process.

The ACP session is played by `tests/rpc_standin.py` over the recordings of agy 1.5.26 as in `test_chat_agy`; the
`usage --json` command is a small script each test writes (`usage_command`), which logs its arguments, its pid and
one marker of its environment, then answers as the test says: the JSON of the brief (made-up ids, names and times,
real keys), an exit with an error, junk, an envelope with no bucket, a sleep past the bound, or an answer held until
the test lets it go. No real agy is started.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import pytest
from test_chat_agy import AgySession, _prompt_steps, _prompt_text, _steps
from test_chat_codex import _of, until

from agent_bridge.chat.agy import (
    LIMITS_BUSY,
    LIMITS_ENDED,
    LIMITS_EXIT,
    LIMITS_NOT_RUN,
    LIMITS_DEFAULT_ACCOUNT,
    LIMITS_NO_WINDOW,
    LIMITS_UNANSWERED,
    LIMITS_UNREADABLE,
    NO_USAGE_READ,
)
from agent_bridge.chat.contract import (
    Busy,
    CallFailed,
    Notice,
    OrchestratorError,
    RateLimit,
    SessionEnded,
    SessionReady,
    Unsupported,
    UsageUpdated,
)
from agent_bridge.process_control import is_pid_alive

S2 = "00000000-0000-4000-8000-000000000002"
ANSWER = {
    "conversation_id": "", "status": "SUCCESS", "response": "...", "duration_seconds": 1, "num_turns": 0,
    "usage": {"input_tokens": 0, "output_tokens": 0, "thinking_tokens": 0, "cache_read_tokens": 0, "total_tokens": 0},
    "command": {"name": "usage", "data": {"description": "...", "groups": [
        {"name": "Gemini Models", "description": "...", "buckets": [
            {"id": "gemini-5h", "name": "Five Hour Limit Remaining", "description": "...", "window": "5h",
             "remaining_fraction": 0.82, "reset_time": "2027-01-15T08:00:00Z"},
            {"id": "gemini-weekly", "name": "Weekly Limit Remaining", "description": "...", "window": "weekly",
             "remaining_fraction": 0.4, "reset_time": "2027-01-18T03:57:38Z"}]},
        {"name": "Claude and GPT models", "description": "...", "buckets": [
            {"id": "3p-5h", "name": "Five Hour Limit Remaining", "description": "...", "window": "5h",
             "remaining_fraction": 1.0, "reset_time": "2027-01-15T07:45:55Z"}]}]}}}
# The names are agy 1.5.27's own, read by hand from `agy usage --json` (the figures and times are made up): both
# groups name their buckets alike, so a label is the group's name and the bucket's, without its "Remaining".
LIMITS = (
    RateLimit("gemini-5h", 18.0, "2027-01-15T08:00:00+00:00", label="Gemini Models: Five Hour Limit"),
    RateLimit("gemini-weekly", 60.0, "2027-01-18T03:57:38+00:00", label="Gemini Models: Weekly Limit"),
    RateLimit("3p-5h", 0.0, "2027-01-15T07:45:55+00:00", label="Claude and GPT models: Five Hour Limit"),
)
NO_BUCKET = {**ANSWER, "response": "", "command": {"name": "usage", "data": {"groups": [
    {"name": "Gemini Models", "buckets": []}]}}}
NO_GROUPS = {**ANSWER, "response": "", "command": {"name": "usage", "data": {"description": "..."}}}

USAGE_STANDIN = r'''
import json, os, sys, time
mode, log, gate, answer = sys.argv[1:5]
with open(log, "a", encoding="utf-8") as f:
    f.write(json.dumps({"argv": sys.argv[5:], "pid": os.getpid(), "mark": os.environ.get("CHAT_TEST_EXTRA")}) + "\n")
if mode == "answer":
    sys.stdout.write(open(answer, encoding="utf-8").read())
elif mode == "gate":
    while not os.path.exists(gate):
        time.sleep(0.02)
    sys.stdout.write(open(answer, encoding="utf-8").read())
elif mode == "fail":
    sys.stderr.write("\nError: not signed in to Antigravity\n  at usage.go:12\n  token abc123\n")
    sys.exit(2)
elif mode == "junk":
    sys.stdout.write("Usage limits\nGemini  82% left\n")
elif mode == "sleep":
    time.sleep(60)
'''


class Usage:
    """The `usage --json` stand-in of one test, and what it logged."""

    def __init__(self, tmp_path: Path, mode: str, answer: dict[str, Any] | None = None) -> None:
        tmp_path.mkdir(parents=True, exist_ok=True)
        script = tmp_path / "usage_standin.py"
        script.write_text(USAGE_STANDIN, encoding="utf-8")
        self.log, self.gate = tmp_path / "usage.log", tmp_path / "usage.gate"
        reply = tmp_path / "usage.json"
        reply.write_text(json.dumps(answer or ANSWER), encoding="utf-8")
        self.command = [sys.executable, str(script), mode, str(self.log), str(self.gate), str(reply)]

    def runs(self) -> list[dict[str, Any]]:
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines() if line.strip()]

    def release(self) -> None:
        self.gate.write_text("go", encoding="utf-8")


def _start() -> list[dict[str, Any]]:
    """`tools` up to its first `session/prompt`: the session started with the window's model and level."""
    steps = _steps("tools")
    return steps[:_prompt_steps(steps)[0]]


def _marked(event: Any) -> bool:
    return isinstance(event, UsageUpdated) and event.answers == "read_limits"


async def _read(tmp_path: Path, mode: str, steps: list[dict[str, Any]] | None = None, *, answer: Any = None,
                **kwargs: Any) -> tuple[AgySession, Usage]:
    usage = Usage(tmp_path / "usage", mode, answer)
    s = AgySession(tmp_path, steps or _start(), usage_command=usage.command, **kwargs)
    await s.ready()
    await s.orch.read_limits()
    return s, usage


async def test_the_read_runs_agy_usage_and_answers_with_one_window_per_bucket(tmp_path: Path) -> None:
    usage = Usage(tmp_path / "usage", "answer")
    s = AgySession(tmp_path, _start(), usage_command=usage.command)
    await s.ready(extra_args=("--extra-flag",), env={"CHAT_TEST_EXTRA": "added"})
    await s.orch.read_limits()
    got = await s.until(_marked)
    assert got and _marked(got[-1]), got
    assert got[-1].limits == LIMITS and got[-1].context_used is None
    assert [(run["argv"], run["mark"]) for run in usage.runs()] == [(["usage", "--json"], "added")]
    await until(lambda: not is_pid_alive(usage.runs()[0]["pid"]))
    await s.close()


async def test_a_non_zero_exit_fails_the_read_with_the_first_line_of_agys_error_only(tmp_path: Path) -> None:
    s, usage = await _read(tmp_path, "fail")
    got = await s.until(lambda e: isinstance(e, CallFailed))
    assert got[-1] == CallFailed("read_limits", LIMITS_EXIT.format(code=2, why=": Error: not signed in to Antigravity"))
    assert "abc123" not in repr(s.events) and "usage.go" not in repr(s.events)
    await s.close()


@pytest.mark.parametrize(("mode", "answer", "line"), [
    ("junk", None, LIMITS_UNREADABLE),
    ("answer", NO_GROUPS, LIMITS_NO_WINDOW),
], ids=["junk", "no_groups"])
async def test_output_abc_cannot_read_or_with_no_groups_fails_the_read(tmp_path: Path, mode: str, answer: Any,
                                                                       line: str) -> None:
    s, _ = await _read(tmp_path, mode, answer=answer)
    got = await s.until(lambda e: isinstance(e, CallFailed) or _marked(e))
    assert got[-1] == CallFailed("read_limits", line)
    await s.close()


async def test_agys_answer_with_its_groups_and_no_bucket_is_an_answer_with_no_window(tmp_path: Path) -> None:
    """Contract rule 15: an agent that reports no window now answers with none, and the screen forgets the old."""
    s, _ = await _read(tmp_path, "answer", answer=NO_BUCKET)
    got = await s.until(lambda e: isinstance(e, CallFailed) or _marked(e))
    assert _marked(got[-1]) and got[-1].limits == ()
    await s.close()


async def test_no_read_starts_once_the_close_has_begun(tmp_path: Path) -> None:
    """A `/usage` typed while `close()` is ending the read that ran: refused, and no second process is started."""
    s, usage = await _read(tmp_path, "gate")
    await until(lambda: bool(usage.runs()))
    closing = asyncio.ensure_future(s.orch.close())
    while s.orch._limits is not None:  # until the close has taken the first read and is ending its process
        await asyncio.sleep(0)
    assert not closing.done()
    with pytest.raises(OrchestratorError) as refused:
        await s.orch.read_limits()
    assert not isinstance(refused.value, Busy)  # not "already reading": the session is closing
    await closing
    await s.until(lambda e: isinstance(e, SessionEnded))
    assert len(usage.runs()) == 1 and not is_pid_alive(usage.runs()[0]["pid"])
    ended = [e for e in s.events if isinstance(e, (CallFailed, SessionEnded))]
    assert ended[:1] == [CallFailed("read_limits", LIMITS_ENDED)] and isinstance(ended[-1], SessionEnded)
    assert len(ended) == 2


async def test_a_read_past_the_bound_ends_its_process_and_fails(tmp_path: Path) -> None:
    s, usage = await _read(tmp_path, "sleep", limits_seconds=5.0)  # time for the stand-in to start and log
    got = await s.until(lambda e: isinstance(e, CallFailed))
    assert got[-1] == CallFailed("read_limits", LIMITS_UNANSWERED.format(seconds=5))
    assert not is_pid_alive(usage.runs()[0]["pid"])
    await s.close()


async def test_close_ends_a_running_read_and_its_process_before_session_ended(tmp_path: Path) -> None:
    s, usage = await _read(tmp_path, "sleep")
    await until(lambda: bool(usage.runs()))
    rest = await s.close()
    assert [e for e in rest if isinstance(e, (CallFailed, SessionEnded)) or _marked(e)] == [
        CallFailed("read_limits", LIMITS_ENDED), rest[-1]] and isinstance(rest[-1], SessionEnded)
    assert not is_pid_alive(usage.runs()[0]["pid"])


async def test_agy_exiting_ends_a_running_read_before_session_ended(tmp_path: Path) -> None:
    # agy stays long enough for the usage stand-in to have started on a loaded machine: the test is about a read
    # that is running when agy exits, and reads that process's id from what it logged at its start.
    steps = _start() + [{"dir": "sleep", "s": 5.0}, {"dir": "exit", "code": 3}]
    s, usage = await _read(tmp_path, "sleep", steps)
    await until(lambda: bool(usage.runs()))
    got = await s.until(lambda e: isinstance(e, SessionEnded))
    assert [e for e in got if isinstance(e, (CallFailed, SessionEnded)) or _marked(e)] == [
        CallFailed("read_limits", LIMITS_ENDED), got[-1]]
    await s.close()
    assert not is_pid_alive(usage.runs()[0]["pid"])


async def test_a_second_read_while_one_runs_is_busy_and_starts_nothing(tmp_path: Path) -> None:
    s, usage = await _read(tmp_path, "gate")
    with pytest.raises(Busy, match=LIMITS_BUSY):
        await s.orch.read_limits()
    await until(lambda: bool(usage.runs()))
    usage.release()
    got = await s.until(_marked)
    assert got and got[-1].limits == LIMITS
    assert len(usage.runs()) == 1
    await s.close()


async def test_a_switch_of_session_leaves_the_read_running_and_its_answer_comes(tmp_path: Path) -> None:
    steps = _steps("new_session")
    s, usage = await _read(tmp_path, "gate", steps)
    await s.turn(_prompt_text(steps, _prompt_steps(steps)[0]))
    await s.orch.new_session()
    switched = await s.until(lambda e: isinstance(e, SessionReady) and e.session_id == S2)
    assert switched and not [e for e in switched if _marked(e) or isinstance(e, CallFailed)]
    usage.release()
    got = await s.until(_marked)
    assert got and got[-1].limits == LIMITS and not _of(got, CallFailed)
    await s.close()


async def test_nothing_but_read_limits_runs_agy_usage(tmp_path: Path) -> None:
    steps = _steps("new_session")
    usage = Usage(tmp_path / "usage", "answer")
    s = AgySession(tmp_path, steps[:_prompt_steps(steps)[1]], usage_command=usage.command)
    await s.ready()
    await s.turn(_prompt_text(steps, _prompt_steps(steps)[0]))
    with pytest.raises(Unsupported, match=NO_USAGE_READ):
        await s.orch.refresh_usage()
    rest = await s.close()
    assert usage.runs() == [] and not [e for e in s.events if isinstance(e, CallFailed)]
    assert isinstance(rest[-1], SessionEnded)


async def test_by_default_the_read_runs_the_program_the_session_started_with_and_none_of_its_arguments(
        tmp_path: Path) -> None:
    """No `usage_command`: the ACP stand-in, started again as agy usage, logs its start; with nothing on its input it
    prints no JSON, so the read fails (the line does not matter here)."""
    s = AgySession(tmp_path, _start(), agy_args=["--gemini-dir", str(tmp_path / "gemini")])
    await s.ready(extra_args=("--extra-flag",), env={"CHAT_TEST_EXTRA": "added"})
    await s.orch.read_limits()
    got = await s.until(lambda e: isinstance(e, CallFailed) or _marked(e))
    assert got and isinstance(got[-1], CallFailed), got
    session, usage = s.records("start")
    assert session["argv"][:2] == ["acp", "--disable-telemetry"] and usage["argv"] == ["usage", "--json"]
    assert usage["env_names"] == session["env_names"]
    await s.close()


async def test_a_usage_program_that_cannot_be_started_fails_the_read_in_plain_words(tmp_path: Path) -> None:
    missing = str(tmp_path / "missing-agy.exe")
    s = AgySession(tmp_path, _start(), usage_command=[missing])
    await s.ready()
    await s.orch.read_limits()
    got = await s.until(lambda e: isinstance(e, CallFailed) or _marked(e))
    assert isinstance(got[-1], CallFailed) and got[-1].call == "read_limits"
    assert got[-1].message.startswith(LIMITS_NOT_RUN.format(error="")) and "FileNotFoundError" not in got[-1].message
    assert "[WinError" not in got[-1].message and len(got[-1].message) > len(LIMITS_NOT_RUN.format(error=""))
    await s.close()


async def test_a_session_in_an_agy_folder_of_its_own_is_told_whose_limits_these_are(tmp_path: Path) -> None:
    """`agy usage` takes no folder: the figures are the default account's, and one line before them says so."""
    s, usage = await _read(tmp_path, "answer", agy_args=("--gemini-dir", str(tmp_path / "home")))
    got = await s.until(_marked)
    notes = [e for e in got if isinstance(e, Notice)]
    assert [n.text for n in notes] == [LIMITS_DEFAULT_ACCOUNT] and got.index(notes[0]) == len(got) - 2
    assert "--gemini-dir" not in usage.runs()[0]["argv"]
    await s.close()


async def test_a_session_in_agys_own_folder_gets_no_such_line(tmp_path: Path) -> None:
    s, _ = await _read(tmp_path, "answer")
    got = await s.until(_marked)
    assert not [e for e in got if isinstance(e, Notice)]
    await s.close()
