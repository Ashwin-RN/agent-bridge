"""abc's own record turned off by its setting (`tracing` in abc's settings file) or for one start (`--tracing off`):
nothing new is recorded on either route, no counts line from the hooks or the tool server, while the shortening
itself goes on; what was recorded is kept; `/usage` and `abc doctor` say it is off and how to turn it on. Each through
what abc really runs: `abc` on the stand-ins, the Codex hook and the `abc-tools` server as the CLIs start them.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from pathlib import Path
from typing import Any

import pytest
from test_chat_codex_big_results import _given, _run_hook
from test_chat_doctor import _doctor
from test_chat_tools_wiring import (  # noqa: F401 - `run` and `route_codex` are fixtures
    FIRST,
    _abc,
    _abc_codex,
    _big,
    _call,
    _codex_fixture,
    _settings,
    _shell,
    route_codex,
    run,
)

from agent_bridge.chat import big_results, cli, trace
from agent_bridge.toolsvc import launch
from agent_bridge.toolsvc import results as tool_results

EARLIER = str(uuid.uuid4())  # a session recorded before tracing was turned off


def _recorded_before(state: Path) -> list[trace.Row]:
    """The table made, and one earlier session's rows in it."""
    state.mkdir(parents=True, exist_ok=True)
    trace.apply_migrations(state)
    now = time.time()
    trace.write(state, [trace.Row("session", "start", {"resumed": 0, "run": 1}, session_id=EARLIER, route="claude",
                                  ts=now - 60),
                        trace.Row("usage", "turn", {"calls": 3, "new_input": 40}, session_id=EARLIER, route="claude",
                                  ts=now - 50),
                        trace.Row("session", "end", {"wall_s": 10, "turns": 1, "run": 1}, session_id=EARLIER,
                                  route="claude", ts=now - 40)])
    return trace.read_rows(state) or []


def _count_files(state: Path) -> list[str]:
    folder = state / big_results.RESULTS
    return sorted(name for name in (big_results.COUNTS, tool_results.COUNTS) if (folder / name).exists())


@pytest.fixture
def traces(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Every `SessionTrace` abc makes (the writer thread, the folds and the limits readings are all its own)."""
    made: list[Any] = []
    real = trace.SessionTrace.__init__

    def init(self: Any, *args: Any, **kwargs: Any) -> None:
        made.append(self)
        real(self, *args, **kwargs)

    monkeypatch.setattr(trace.SessionTrace, "__init__", init)
    return made


# --- off: nothing new is recorded, the shortening goes on -----------------------------------------------------------


@pytest.mark.parametrize("how", ["screen", "print"])
@pytest.mark.parametrize("where", ["settings", "flag"])
def test_off_records_nothing_on_claude_while_big_results_are_still_shortened(
        run: Any, tmp_path: Path, traces: list[Any], how: str, where: str) -> None:
    state = tmp_path / "state"
    before = _recorded_before(state)
    child = run(_shell("cc_big", _big()))
    if where == "settings":
        _settings(tracing="off", claude_tools="on")
        assert _abc(how) == 0
    else:
        _settings(tracing="on")
        assert _abc(how, "--tracing", "off") == 0
    if how == "print":  # on the screen the stand-in sends no message, so no turn and no shell result
        short = child.answers()["cc_big"]["response"]["hookSpecificOutput"]["updatedToolOutput"]["stdout"]
        assert "[abc left out" in short  # the shortening itself goes on
    server = child.server() or {}
    assert server["env"].get(launch.TOOLS_COUNTS_ENV) == launch.COUNTS_OFF
    (tmp_path / "project" / "module.py").write_text("x = 1\n" * 50, encoding="utf-8")
    back = asyncio.run(_call(server, tmp_path / "project", "inspect", {"requests": [{"path": "module.py"}]},
                             session=FIRST))
    assert "x = 1" in back  # the server answers as before
    assert _count_files(state) == []  # no counts line from the hook or the server
    assert traces == []  # no record: no writer thread, no fold, no limits reading for it
    trace.fold(state)
    assert trace.read_rows(state) == before  # what was recorded is kept as it was, and nothing added


@pytest.mark.parametrize("where", ["settings", "flag"])
def test_off_records_nothing_on_codex_while_big_results_are_still_shortened(
        route_codex: Any, tmp_path: Path, traces: list[Any], monkeypatch: pytest.MonkeyPatch, where: str) -> None:
    state = tmp_path / "state"
    before = _recorded_before(state)
    codex = route_codex(_codex_fixture(None))
    if where == "settings":
        _settings(default_agent="codex", tracing="off", codex_results="whole")
        assert _abc_codex("print", "--codex-tools", "on") == 0
    else:
        _settings(default_agent="codex", tracing="on", codex_results="whole")
        assert _abc_codex("print", "--codex-tools", "on", "--tracing", "off") == 0
    assert launch.COUNTS_ENV in codex.env_names()  # Codex, and so its hook, is told
    [params] = [m["params"] for m in codex.written() if m.get("method") == "thread/start"]
    server = params["config"]["mcp_servers"]["abc-tools"]
    assert server["env"].get(launch.TOOLS_COUNTS_ENV) == launch.COUNTS_OFF
    # The hook as Codex runs it, in Codex's environment: still shortens, writes no counts line.
    monkeypatch.setenv(launch.COUNTS_ENV, launch.COUNTS_OFF)
    done = _run_hook(tmp_path, _given("".join(f"line {n} of the output\n" for n in range(400))))
    assert json.loads(done.stdout)["decision"] == "block"
    work = tmp_path / "project"
    (work / "module.py").write_text("y = 2\n" * 50, encoding="utf-8")
    back = asyncio.run(_call(server, work, "inspect", {"requests": [{"path": "module.py"}]}, session=str(uuid.uuid4())))
    assert "y = 2" in back
    assert _count_files(state) == []
    assert traces == []
    trace.fold(state)
    assert trace.read_rows(state) == before


def test_the_flag_turns_it_on_for_one_start_over_the_settings_file(run: Any, tmp_path: Path,
                                                                    traces: list[Any]) -> None:
    state = tmp_path / "state"
    _recorded_before(state)
    run(_shell("cc_big", _big()))
    _settings(tracing="off")
    saved = cli.load_saved().path.read_bytes()
    assert _abc("print", "--tracing", "on") == 0
    assert len(traces) == 1
    trace.fold(state)
    assert FIRST in {r.session_id for r in trace.read_rows(state) or []}
    assert big_results.COUNTS in _count_files(state)
    assert cli.load_saved().path.read_bytes() == saved  # for this start only: the file is as it was


def test_a_value_that_is_not_on_or_off_is_reported_and_tracing_stays_on(run: Any, tmp_path: Path,
                                                                         capsys: pytest.CaptureFixture[str],
                                                                         traces: list[Any]) -> None:
    state = tmp_path / "state"
    _recorded_before(state)
    run(_shell("cc_big", _big()))
    _settings(tracing="sometimes")
    assert _abc("print") == 0
    err = capsys.readouterr().err
    assert "abc left out what it could not read in its settings file" in err and "tracing" in err
    assert len(traces) == 1  # abc's default, on
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["--tracing", "sometimes"])
    assert "invalid choice: 'sometimes'" in capsys.readouterr().err


# --- what /usage and doctor say ---------------------------------------------------------------------------------


async def test_usage_says_tracing_is_off_by_its_setting_and_how_to_turn_it_on(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The screen as abc opens it with tracing off: /usage has one line about the record, that it is off and how to
    turn it on, and no figure of it."""
    from test_chat_app import SIZE, rows, started, wait_until
    from test_chat_tools_wiring import Child, _init

    from agent_bridge.chat import app as app_module
    from agent_bridge.chat.contract import SessionOptions
    from agent_bridge.chat.transcript import UsageRow

    state = tmp_path / "state"
    _recorded_before(state)
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(state))
    work = tmp_path / "project"
    work.mkdir()
    child = Child(tmp_path, [_init(FIRST)])
    orchestrator = child.orchestrator()
    options = SessionOptions(cwd=str(work), tracing=False)
    app = app_module.ChatApp(orchestrator, options, tick=0.02)
    app.trace = cli.session_trace(orchestrator, "claude", options)
    app.trace_off = cli.trace_off_line(options) if app.trace is None else None
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"/usage", "enter")
        await wait_until(pilot, lambda: bool(rows(app, UsageRow)))
        await asyncio.sleep(0.3)
        lines = rows(app, UsageRow)[-1].text.splitlines()
    tracing = [line for line in lines if "Tracing" in line]
    assert len(tracing) == 1
    assert "off" in tracing[0] and "--tracing on" in tracing[0] and '"tracing": "on"' in tracing[0]
    assert not any("Model calls" in line or "nothing counted" in line or "not recording" in line for line in lines)


@pytest.mark.parametrize("recorded", [True, False])
def test_doctor_says_tracing_is_off_by_its_setting_and_shows_what_was_recorded(tmp_path: Path, recorded: bool) -> None:
    state = tmp_path / "state"
    if recorded:
        _recorded_before(state)
    else:
        state.mkdir()
    (state / "chat").mkdir()
    (state / "chat" / "config.json").write_text(json.dumps({"tracing": "off"}), encoding="utf-8")
    code, lines = _doctor(tmp_path, json_out=False)
    text = " ".join(" ".join(lines).split())
    assert 'Tracing: off by the setting "tracing"' in text and "`--tracing on`" in text
    assert "not recording" not in text  # not the line for a table not made yet
    assert ("Recorded before it was turned off:" in text) == recorded
    assert ("1 session recorded since" in text and "Model calls: 3" in text) == recorded  # kept, and shown
    (state / "chat" / "config.json").write_text(json.dumps({"tracing": "on"}), encoding="utf-8")
    code, lines = _doctor(tmp_path, json_out=False)
    text = " ".join(" ".join(lines).split())
    assert "off by the setting" not in text
    assert ("not recording" in text) == (not recorded)
