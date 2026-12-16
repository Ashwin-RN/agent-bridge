"""abc's work record in the conversation behind abc's window (`session.py`): what it files of the owner's work, the
sub-agents and bridge jobs it files under the conversation when the record is shared (so that `abc recall` run there
answers from it), and the lines that say when the record goes to another provider. Against `ScriptedOrchestrator`,
with the real record in a temp state folder. These carry over what the old window's record, record-share, step 4 and
agy recall tests checked of this side."""

import asyncio
import dataclasses
import json
import sqlite3

import pytest

from agent_bridge.chat import carry, cli, record, record_cli
from agent_bridge.chat.contract import (
    Capabilities, Notice, SessionInfo, SessionOptions, SessionReady, StateChanged, TaskUpdated, TurnStarted)
from agent_bridge.chat.scripted import NEW, ScriptedOrchestrator
from agent_bridge.chat.session import Agent
from test_session import until_true
from test_session_fresh_start import (  # noqa: F401 - `state` and `project` are fixtures
    ASK, S1, S2, S3, carried_starter, conversation, entries, idle, notices, opened, project, said, seed_record, sends,
    settle, state)

CHILD = "55555555-5555-4555-8555-555555555555"  # a Codex sub-agent's thread
JOB = "neon-0ae36c54"  # a bridge job's id, in the shape the bridge makes
JOBS_OWN = "77777777-7777-4777-8777-777777777777"  # the session the job's own CLI gives its shell
QUESTION = "retry limit uploader"


@pytest.fixture(autouse=True)
def _no_neon_default(monkeypatch):
    monkeypatch.delenv("AGENT_BRIDGE_NEON_MODEL", raising=False)


def ready(session, project, route="claude", model="claude-haiku-5-5", **caps):
    return SessionReady(session_id=session, model=model, effort=None, mode="default", cwd=str(project),
                        capabilities=Capabilities(**caps), orchestrator=route)


class Recording:
    """The command line's side for one agent, with abc's work record as `cli.py` opens it."""

    def __init__(self, state, project, orchestrator, route, **given):
        self.state, self.cwd, self.names, self.chosen = state, str(project), ("claude", "codex", "agy"), True
        self.orchestrator, self.route, self.given = orchestrator, route, given

    def open(self, agent, **asked):
        options = SessionOptions(cwd=self.cwd, **self.given)
        return Agent(agent, self.orchestrator, options,
                     record=record.SessionRecord.open(self.state, route=self.route, options=options))

    def next_best(self, failed):
        return None


def recall(monkeypatch, capsys, **env):
    """`abc recall` in a shell with `env`: its exit code and what it printed."""
    for name in ("CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", record_cli.JOB_ENV, record_cli.SHARE_ENV):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    capsys.readouterr()
    code = cli.main(["recall", QUESTION])
    return code, capsys.readouterr().out


def filed(state):
    with sqlite3.connect(record.db_path(state)) as conn:
        return dict(conn.execute("SELECT session_id, parent_session FROM sessions").fetchall())


async def with_task(tmp_path, state, project, route, *tasks, share):
    """A conversation on `route` whose agent starts `tasks`, with the record shared or not; the record settled
    after. The lines the window was told."""
    agent = ScriptedOrchestrator(ready(S1, project, route), [])
    one, window = await opened(tmp_path, Recording(state, project, agent, route, resume=S1, record_share=share), route)
    agent.push(*tasks)
    await window.until(TaskUpdated, len(tasks))
    await one.close()
    settle(state)
    return notices(window)


def job(call, job_id, backend, state="started"):
    return TaskUpdated(call, state, kind="bridge", job_id=job_id, backend=backend, label="agent-bridge/run")


def explorer():
    return TaskUpdated(CHILD, "started", kind="agent", name="explorer")


# --- what is filed ---


async def test_the_owners_message_and_the_reply_are_filed(state, project, tmp_path):
    agent = ScriptedOrchestrator(ready(S1, project), [said("The limit is five.", "t1")])
    one, window = await opened(tmp_path, Recording(state, project, agent, "claude"))
    await one.submit("which limit")
    await idle(one, agent, 1)
    await one.close()
    settle(state)
    assert {"owner", "reply"} <= {row["kind"] for row in entries(state)}
    assert [row["text"] for row in entries(state) if row["kind"] == "owner"] == ["which limit"]


@pytest.mark.parametrize("how", ["clear", "reopened under a new id"])
async def test_a_new_session_in_the_window_goes_on_in_the_same_conversation(state, project, tmp_path, how):
    here = ready(S2, project, "codex", "m", sessions=True)
    there = dataclasses.replace(here, session_id=S3)
    if how == "clear":
        agent = ScriptedOrchestrator(here, [said("Reply 1.", "t1"), said("Reply 2.", "t2")], switches={NEW: [there]})
    else:
        seed_record(state, project, S1, route="codex")
        agent = ScriptedOrchestrator(here, [said("Back in the old one.", "t1")], switches={S1: [there]})
    one, window = await opened(tmp_path, Recording(state, project, agent, "codex"))
    if how == "clear":
        await one.submit("before the clear")
        await idle(one, agent, 1)
    await one.submit("/clear" if how == "clear" else f"/resume {S1}")
    await window.until(SessionReady, 2)
    await one.submit("after")
    await idle(one, agent, 2 if how == "clear" else 1)
    await one.close()
    settle(state)
    assert conversation(state, S3) == conversation(state, S2 if how == "clear" else S1)
    if how == "clear":
        assert {row["text"] for row in entries(state) if row["kind"] == "owner"} == {"before the clear", "after"}


# --- shared with sub-agents and bridge jobs ---


@pytest.mark.parametrize("share", [True, False])
async def test_a_codex_sub_agent_recalls_its_parents_conversation_only_when_shared(
        state, project, tmp_path, monkeypatch, capsys, share):
    seed_record(state, project, route="codex")
    await with_task(tmp_path, state, project, "codex", explorer(), share=share)
    assert (filed(state).get(CHILD) == S1) == share  # filed under the parent, as a sub-agent, only when shared
    code, out = recall(monkeypatch, capsys, CODEX_THREAD_ID=CHILD)
    if share:
        assert code == 0 and "retry limit of five" in out
    else:
        assert code == 1 and out.strip() == record_cli.NO_RECORD


@pytest.mark.parametrize("route", ["claude", "codex"])
async def test_a_bridge_job_recalls_the_conversation_that_started_it(state, project, tmp_path, monkeypatch, capsys,
                                                                      route):
    seed_record(state, project, route=route)
    await with_task(tmp_path, state, project, route, job("call-1", JOB, "neon"), share=True)
    assert filed(state).get(JOB) == S1
    for own in ("CODEX_THREAD_ID", "CLAUDE_CODE_SESSION_ID"):  # the job's own CLI gives its shell an id abc never saw
        code, out = recall(monkeypatch, capsys, **{record_cli.JOB_ENV: JOB, own: JOBS_OWN})
        assert code == 0 and "retry limit of five" in out


async def test_a_bridge_job_gets_nothing_when_the_record_is_not_shared(state, project, tmp_path, monkeypatch, capsys):
    seed_record(state, project)
    await with_task(tmp_path, state, project, "claude", job("call-1", JOB, "neon"), share=False)
    assert JOB not in filed(state)
    code, out = recall(monkeypatch, capsys, **{record_cli.JOB_ENV: JOB, "CODEX_THREAD_ID": JOBS_OWN})
    assert code == 1 and out.strip() == record_cli.NO_RECORD


@pytest.mark.parametrize("case", ["unknown job", "job of another conversation", "shared before, off now"])
async def test_recall_from_a_sub_agent_fails_closed(state, project, tmp_path, monkeypatch, capsys, case):
    seed_record(state, project)
    seed_record(state, project, S2)  # another conversation, its own session
    await with_task(tmp_path, state, project, "claude", job("call-1", JOB, "neon"), share=True)
    env = {"unknown job": {record_cli.JOB_ENV: "88888888-8888-4888-8888-888888888888", "CODEX_THREAD_ID": JOBS_OWN},
           "job of another conversation": {record_cli.JOB_ENV: JOB, "CLAUDE_CODE_SESSION_ID": S2},
           "shared before, off now": {record_cli.JOB_ENV: JOB, record_cli.SHARE_ENV: "off"}}[case]
    code, out = recall(monkeypatch, capsys, **env)
    assert code == 1 and out.strip() == record_cli.NO_RECORD


@pytest.mark.parametrize("how", ["handed off", "saved off", '{"record": "off"}', '{"record_share": "maybe"}',
                                 '{"record_share": "off",', '{"record": "maybe"}'])
async def test_a_sub_agent_filed_while_shared_gets_nothing_once_the_settings_do_not_say_shared(
        state, project, tmp_path, monkeypatch, capsys, how):
    seed_record(state, project, route="codex")
    await with_task(tmp_path, state, project, "codex", explorer(), share=True)
    assert recall(monkeypatch, capsys, CODEX_THREAD_ID=CHILD)[0] == 0  # shared, with no settings file: it answers
    env = {"CODEX_THREAD_ID": CHILD}
    if how == "handed off":  # as abc hands it to the agent it starts with `--record-share off`
        env[record_cli.SHARE_ENV] = "off"
    else:  # no value handed: the settings file's
        (state / "chat").mkdir(exist_ok=True)
        saved = json.dumps({"record_share": "off"}) if how == "saved off" else how
        (state / "chat" / "config.json").write_text(saved, encoding="utf-8")
    code, out = recall(monkeypatch, capsys, **env)
    assert code == 1 and out.strip() == record_cli.NO_RECORD
    if how in ("handed off", "saved off"):
        code, _out = recall(monkeypatch, capsys, CODEX_THREAD_ID=S1,
                            **({record_cli.SHARE_ENV: "off"} if how == "handed off" else {}))
        assert code == 0  # the conversation's own session still reads it


async def test_a_bridge_job_id_corrected_by_the_wire_leaves_the_wrong_job_unfiled(
        state, project, tmp_path, monkeypatch, capsys):
    wrong, right = "codex-0aaaaaaa", "codex-0bbbbbbb"
    seed_record(state, project, route="codex")
    # the call's job found in the bridge's logs first (another window's job with the same arguments), then the job id
    # the call's reply gives
    await with_task(tmp_path, state, project, "codex", job("call-1", wrong, "codex"),
                    job("call-1", right, "codex", state="progress"), share=True)
    assert filed(state).get(right) == S1 and wrong not in filed(state)
    code, out = recall(monkeypatch, capsys, **{record_cli.JOB_ENV: wrong, "CODEX_THREAD_ID": S3})
    assert code == 1 and out.strip() == record_cli.NO_RECORD


# --- the record going to another provider ---


def shared_line(job_id, route, provider):
    return record.SHARED.format(who=record.SHARED_JOB.format(job=job_id, route=route), provider=provider)


async def test_a_bridge_job_first_given_the_record_on_another_provider_is_said_and_again_in_another_conversation(
        state, project, tmp_path):
    seed_record(state, project, S1, route="codex")
    seed_record(state, project, S2, route="codex")
    here = ready(S1, project, "codex", "gpt-6-luna", sessions=True)
    agent = ScriptedOrchestrator(here, [], switches={S2: [dataclasses.replace(here, session_id=S2)]})
    one, window = await opened(tmp_path, Recording(state, project, agent, "codex", resume=S1))
    told = [shared_line(j, "neon", "Google") for j in ("neon-0000000a", "neon-0000000b")]
    agent.push(job("call-1", "neon-0000000a", "neon"), job("call-1", "neon-0000000a", "neon", state="finished"))
    await window.until(Notice(told[0]))
    await one.submit(f"/resume {S2}")
    await window.until(SessionReady, 2)
    agent.push(job("call-2", "neon-0000000b", "neon"))
    await window.until(Notice(told[1]))
    await one.close()


def anthropic(window):
    return [line for line in notices(window) if "record goes to another provider" in line
            and line.endswith("goes to Anthropic.")]


@pytest.mark.parametrize("how", ["StateChanged", "SessionReady again"])
async def test_a_model_switch_on_agy_to_another_maker_says_so_once(state, project, tmp_path, how):
    conn = record.open_rw(state)
    try:
        record.write_batch(conn, record.Batch(S1, "agy", "gemini-4-neon", str(project), [
            record.Entry("owner", "Look at the uploader.", "owner", turn=1, ts=1.0),
            record.Entry("reply", "The uploader retries three times.", "model", turn=1, ts=2.0)]))
    finally:
        conn.close()
    agent = ScriptedOrchestrator(ready(S1, project, "agy", "gemini-4-neon"), [])
    one, window = await opened(tmp_path, Recording(state, project, agent, "agy", resume=S1), "claude")

    def to(model):  # agy says a switch that leaves no thinking level with SessionReady again (`agy.py`)
        return StateChanged(model=model) if how == "StateChanged" else ready(S1, project, "agy", model)

    agent.push(to("claude-opus-high"))
    await until_true(lambda: len(anthropic(window)) == 1)
    assert "claude-opus-high" in anthropic(window)[0]
    agent.push(to("gemini-4-neon"), to("claude-sonnet-high"))
    await until_true(lambda: one.agent.ready.model == "claude-sonnet-high")
    assert one.agent.record.writer.flush(5)
    await asyncio.sleep(0.2)
    assert len(anthropic(window)) == 1  # Anthropic has had it in this conversation already
    await one.close()


def agy_target(project, model):
    return ScriptedOrchestrator(ready(S3, project, "agy", model), [said("done", "t1")])


async def test_a_conversation_carried_on_to_agy_with_no_model_named_counts_agys_model_as_new(
        state, project, tmp_path, monkeypatch):
    conv = seed_record(state, project, route="claude")
    agent = agy_target(project, "gemini-4-neon")
    starter = carried_starter(monkeypatch, agent, ["--orchestrator", "agy", "--carry-on", conv])
    one, window = await opened(tmp_path, starter, "agy")
    await window.until(Notice(carry.CROSS.format(provider=f"Google and {record.UNKNOWN_MAKER}")))
    await one.close()


@pytest.mark.parametrize("case", ["agy started on another model", "switched before the first message"])
async def test_the_maker_of_the_model_agy_really_runs_is_named_when_the_handover_goes(
        state, project, tmp_path, monkeypatch, case):
    conv = seed_record(state, project, S1, route="codex")
    agent = agy_target(project, "claude-opus-high" if case == "agy started on another model" else "gemini-4-neon")
    starter = carried_starter(monkeypatch, agent, ["--orchestrator", "agy", "--model", "gemini-4-neon",
                                                   "--carry-on", conv])
    one, window = await opened(tmp_path, starter, "agy")
    line = carry.CROSS.format(provider="Anthropic")
    await window.until(Notice(carry.CROSS.format(provider="Google")))  # the start's line, at the model asked for
    if case == "switched before the first message":
        agent.push(StateChanged(model="claude-opus-high"))
        await until_true(lambda: one.agent.ready.model == "claude-opus-high")
    await one.submit(ASK)
    await until_true(lambda: len(sends(agent)) == 1)
    assert notices(window).count(line) == 1  # said by the time the handover went, once
    await one.close()


async def test_the_maker_of_the_model_agy_runs_is_said_as_soon_as_the_carried_session_is_filed(
        state, project, tmp_path, monkeypatch):
    conv = seed_record(state, project, S1, route="claude")
    agent = agy_target(project, "gpt-oss")
    starter = carried_starter(monkeypatch, agent, ["--orchestrator", "agy", "--model", "gemini-4-neon",
                                                   "--carry-on", conv])
    one, window = await opened(tmp_path, starter, "agy")
    openai = carry.CROSS.format(provider="OpenAI")
    await window.until(Notice(openai), seconds=5)
    assert sends(agent) == [] and carry.CROSS.format(provider="Google") in notices(window)
    assert notices(window).count(openai) == 1
    await one.close()


# --- the queue across a switch ---


@pytest.mark.parametrize("switch", ["/resume", "/clear"])
async def test_a_queued_message_on_its_way_never_goes_into_a_session_switched_to(state, project, tmp_path, switch):
    from agent_bridge.chat.contract import GivenBack, TurnEnded

    here = ready(S1, project, "codex", "m", sessions=True)
    other = dataclasses.replace(here, session_id=S2)
    agent = ScriptedOrchestrator(here, [[TurnStarted("t1")], [TurnStarted("q")]],
                                 sessions=[[SessionInfo(S2, name="other")]], switches={S2: [other], NEW: [other]})
    one, window = await opened(tmp_path, Recording(state, project, agent, "codex"))
    await one.submit("first")
    await window.until(TurnStarted)
    await one.submit("queued")
    assert one.queue == ["queued"]
    agent.push(TurnEnded("t1"))  # the turn's end sends it on its way ...
    await window.until(TurnEnded)
    try:  # ... and the owner switches before it has gone
        await one.submit(f"/resume {S2}" if switch == "/resume" else "/clear")
    except Exception:  # noqa: BLE001 - refused while the message goes: what matters is where it went
        pass
    await until_true(lambda: not one.switching and ("queued" in sends(agent) or GivenBack("queued") in window.told
                                                     or one.queue == ["queued"]))
    names = [call.name for call in agent.calls]
    if "queued" in sends(agent):  # it went first, to the session it was queued in
        went = len(names) - 1 - names[::-1].index("send")
        assert all(went < i for i, n in enumerate(names) if n in ("open_session", "new_session"))
    await one.close()


@pytest.mark.parametrize(("saved", "argv"), [('{"record_share": "maybe"}', []),
                                             ('{"record_share": "off",', ["--record", "on"])])
async def test_a_start_whose_settings_do_not_say_the_record_is_shared_shares_nothing(
        state, project, tmp_path, monkeypatch, capsys, saved, argv):
    from test_chat_codex import Session as CodexStandIn

    seed_record(state, project, route="codex")
    await with_task(tmp_path, state, project, "codex", explorer(), share=True)  # a child filed while shared
    (state / "chat").mkdir(parents=True, exist_ok=True)
    (state / "chat" / "config.json").write_text(saved, encoding="utf-8")
    args = cli.build_parser().parse_args(["--orchestrator", "codex", *argv])
    options = cli.record_reach(cli.session_options(args, saved=cli.load_saved()), "codex")
    # what the agent's shell and its sub-agents get from this start
    code, out = recall(monkeypatch, capsys, CODEX_THREAD_ID=CHILD, **{
        name: value for name, value in (options.env or {}).items() if name == record_cli.SHARE_ENV})
    assert code == 1 and out.strip() == record_cli.NO_RECORD
    s = CodexStandIn(tmp_path / "run", "stream", **cli._orchestrator_options("codex"))
    await s.ready(env=dict(options.env or {}), share_note=options.share_note, record=options.record,
                  record_share=options.record_share)
    assert s.params("config/read") == [] and "developerInstructions" not in s.params("thread/start")[0]
    await s.close()
