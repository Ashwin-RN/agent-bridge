"""abc's NVIDIA route, part 1: the Codex adapter with NVIDIA's provider preset, played against recordings.

`tests/rpc_standin.py` stands in for `codex app-server --stdio` and plays one recording of
`tests/fixtures/chat/nvidia/` (Codex 0.172.0 with the bridge's NVIDIA flags, sanitised). No test starts the real
CLI or calls NVIDIA. Every test passes `Settings` whose NVIDIA home and state folder are under `tmp_path`, or points
the bridge's variables there when `Settings.from_env()` is read, and a made-up key. The stand-in logs only the names
of its environment variables, so the values the launch gives Codex are checked on `launch` itself. A variant of a
recording is built in memory, as the Codex route's tests do, and each test says how.
"""

from __future__ import annotations

import asyncio
import copy
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from test_chat_codex import STANDIN, WAIT, Session, _activity, _of, until

from agent_bridge.backends.nvidia import nvidia_config_flags
from agent_bridge.chat import cli
from agent_bridge.chat.codex import NO_TOOL_SUGGEST
from agent_bridge.chat.contract import (
    ApprovalRequested,
    CallFailed,
    ImageAttachment,
    ModelChoice,
    Notice,
    SessionEnded,
    SessionOptions,
    SessionReady,
    TurnEnded,
    TurnStarted,
    Unsupported,
    UsageUpdated,
)
from agent_bridge.chat.nvidia import (
    BRIDGE_FAILED,
    MODEL_DESCRIPTION,
    NO_IMAGES,
    NO_KEY,
    NvidiaOrchestrator,
    bridge_server_config,
    launch,
)
from agent_bridge.config import Settings
from agent_bridge.install_cmd import default_command

FIXTURES = Path(__file__).parent / "fixtures" / "chat" / "nvidia"
THREAD = "00000000-0000-7000-8000-000000000002"
MODEL = "nvidia/nemotron-3-ultra-550b-a55b"
KEY = "nvapi-made-up-for-the-tests-0000"  # never a real key; it must appear nowhere abc writes
METADATA = ("Model metadata for `nvidia/nemotron-3-ultra-550b-a55b` not found. Defaulting to fallback metadata; "
            "this can degrade performance and cause issues.")
BRIDGE_ERROR = ("MCP client for `agent-bridge` failed to start: MCP startup failed: The system cannot find the file "
                "specified. (os error 2)")
HELLO = "Reply with the single word: hello. Use no tools."
USAGE = ("Call the `usage` tool of the `agent-bridge` MCP server once with no arguments, then reply with the single "
         "word: done.")
TOOLS = {name: {"approval_mode": "approve"} for name in ("run", "jobs", "cancel", "usage", "backends")}


def _steps(name: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (FIXTURES / f"{name}.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()]


def _settings(tmp_path: Path, **overrides: Any) -> Settings:
    base: dict[str, Any] = dict(
        default_neon_model="neon-high",
        default_codex_model="gpt-6.2-sol",
        default_codex_effort="high",
        default_timeout_seconds=60,
        max_concurrent_jobs=4,
        max_stored_jobs=50,
        models_cache_ttl_seconds=900.0,
        quota_cache_ttl_seconds=120.0,
        owner_stale_seconds=30.0,
        state_dir=tmp_path / "state",
        agy_bin=str(tmp_path / "missing-agy.exe"),
        codex_bin=str(tmp_path / "missing-codex.exe"),
        claude_bin=str(tmp_path / "missing-claude.exe"),
        default_cwd=tmp_path,
        default_nvidia_model=MODEL,
        default_nvidia_effort="high",
        nvidia_codex_home=tmp_path / "codex-nvidia",
    )
    base.update(overrides)
    return Settings(**base)


def _clean_env() -> dict[str, str]:
    """This process's environment without anything of the bridge's, Codex's home or an NVIDIA key, so nothing of
    the machine's own reaches what a test expects."""
    return {name: value for name, value in os.environ.items()
            if not name.upper().startswith("AGENT_BRIDGE_") and name.upper() not in {"CODEX_HOME", "NVIDIA_API_KEY"}}


def _base_env(tmp_path: Path, **extra: str) -> dict[str, str]:
    env = _clean_env()
    env.update({"NVIDIA_API_KEY": KEY, "AGENT_BRIDGE_STATE_DIR": str(tmp_path / "state")})
    env.update(extra)
    return env


class NvSession(Session):
    """`Session` of the Codex route's tests, driving `NvidiaOrchestrator` through a recording of this folder."""

    def __init__(self, tmp_path: Path, fixture: str | list[dict[str, Any]], **kwargs: Any) -> None:
        steps = _steps(fixture) if isinstance(fixture, str) else fixture
        tmp_path.mkdir(parents=True, exist_ok=True)
        path = tmp_path / "fixture.jsonl"
        path.write_text("".join(json.dumps(s, ensure_ascii=False) + "\n" for s in steps), encoding="utf-8")
        self.tmp_path = tmp_path
        self.log = tmp_path / "standin.log"
        self.wire: list[tuple[str, dict[str, Any]]] = []
        kwargs.setdefault("command", [sys.executable, str(STANDIN), str(path), str(self.log)])
        kwargs.setdefault("wire_log", lambda direction, obj: self.wire.append((direction, obj)))
        kwargs.setdefault("settings", _settings(tmp_path))
        kwargs.setdefault("base_env", _base_env(tmp_path))
        kwargs.setdefault("bridge_command", [str(tmp_path / "bridge.exe"), "-m", "agent_bridge"])
        self.orch = NvidiaOrchestrator(**kwargs)
        self.events: list[Any] = []
        self._queue: asyncio.Queue[Any] = asyncio.Queue()
        self._pump: asyncio.Task[None] | None = None

    def everything(self) -> str:
        """All abc wrote or showed: the stand-in's log, the wire both ways, every event."""
        log = self.log.read_text(encoding="utf-8") if self.log.exists() else ""
        return log + json.dumps(self.wire) + repr(self.events)


def _notices(events: list[Any]) -> list[str]:
    return [e.text for e in _activity(events, "notice")]


def _at(steps: list[dict[str, Any]], method: str, n: int = 0) -> int:
    hits = [i for i, st in enumerate(steps) if isinstance(st.get("msg"), dict) and st["msg"].get("method") == method]
    return hits[n]


async def _ended(s: Session) -> SessionEnded:
    got = await s.until(lambda e: isinstance(e, SessionEnded))
    assert got and isinstance(got[-1], SessionEnded), got
    await asyncio.wait_for(s._pump, WAIT)  # type: ignore[arg-type]
    return got[-1]


# --- 1. settings, and nothing done at construction ----------------------------------------------------------------


async def test_nothing_is_read_or_made_at_construction_and_a_settings_failure_ends_the_start(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home-from-env"
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("AGENT_BRIDGE_NVIDIA_CODEX_HOME", str(home))
    monkeypatch.setenv("AGENT_BRIDGE_CLAUDE_AUTH", "bogus")  # Settings.from_env() refuses it
    log = tmp_path / "standin.log"
    orch = NvidiaOrchestrator(command=[sys.executable, str(STANDIN), str(tmp_path / "none.jsonl"), str(log)],
                              base_env=_base_env(tmp_path))
    assert not home.exists() and not (tmp_path / "state").exists()
    await orch.start(SessionOptions(cwd=str(tmp_path)))
    events = [e async for e in orch.events()]
    assert events == [SessionEnded("failed_to_start", None,
                                   "Unknown AGENT_BRIDGE_CLAUDE_AUTH 'bogus'. Expected 'plan' or 'inherit'.")]
    assert not log.exists() and not home.exists()  # no process, no home
    await orch.close()


# --- 2. the key, before anything starts ---------------------------------------------------------------------------


async def test_no_key_ends_the_start_with_one_line_and_starts_nothing(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    s = NvSession(tmp_path / "missing", "turns", base_env=_clean_env())
    await s.start()
    assert await _ended(s) == SessionEnded("failed_to_start", None, NO_KEY.format(name="NVIDIA_API_KEY"))
    assert not s.log.exists() and not (tmp_path / "missing" / "codex-nvidia").exists()
    await s.orch.close()

    # A key variable name that is not a name ends it the same way, with that error's text and no value in it.
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("AGENT_BRIDGE_NVIDIA_CODEX_HOME", str(tmp_path / "bad" / "home"))
    monkeypatch.setenv("AGENT_BRIDGE_NVIDIA_KEY_ENV", KEY)
    bad = NvSession(tmp_path / "bad", "turns", settings=None)
    await bad.start()
    ended = await _ended(bad)
    assert ended.reason == "failed_to_start" and ended.error is not None
    assert ended.error.startswith("Invalid AGENT_BRIDGE_NVIDIA_KEY_ENV: must be an environment variable name")
    assert KEY not in ended.error and not bad.log.exists() and not (tmp_path / "bad" / "home").exists()
    await bad.orch.close()


# --- 3. the launch ------------------------------------------------------------------------------------------------


async def test_codex_is_launched_with_its_own_home_and_the_provider_flags_and_no_key(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    home = str(tmp_path / "codex-nvidia")
    stale = "codex_home" if os.name == "nt" else "CODEX_HOME"  # replaced whatever its case on Windows
    argv, env = launch(settings, ["codex"], environ={stale: "elsewhere", "NVIDIA_API_KEY": KEY, "KEEP": "kept"},
                       config_overrides=["extra=1"], extra_args=("--flag",), is_windows=True)
    assert env == {"CODEX_HOME": home, "NVIDIA_API_KEY": KEY, "KEEP": "kept"}  # the values: the stand-in logs names
    assert not any("mcp_servers" in part for part in argv)

    # Through the stand-in: the argv it was started with, the home made at start, the key nowhere abc writes.
    s = NvSession(tmp_path, "turns", config_overrides=["extra=1"])
    assert not (tmp_path / "codex-nvidia").exists()  # not at construction
    await s.ready(extra_args=("--flag",))
    flags = [f for f in nvidia_config_flags(key_env="NVIDIA_API_KEY") if f != "-c"]
    expected = ["app-server", "--stdio", *(p for v in [*flags, "suppress_unstable_features_warning=true", NO_TOOL_SUGGEST, "extra=1"]
                                          for p in ("-c", v)), "--flag"]
    assert s.records("start")[0]["argv"] == expected
    assert "CODEX_HOME" in {n.upper() for n in s.records("start")[0]["env_names"]}
    assert (tmp_path / "codex-nvidia").is_dir()
    await s.turn(HELLO)
    await s.close()
    assert KEY not in s.everything()


# --- 4. the bridge, handed over whole -----------------------------------------------------------------------------


async def test_every_thread_carries_the_whole_bridge_and_its_tools_run_unasked(tmp_path: Path) -> None:
    base = _base_env(tmp_path, AGENT_BRIDGE_PARENT_JOB="codex-1", AGENT_BRIDGE_PARENT_OWNER="owner",
                     AGENT_BRIDGE_NVIDIA_CODEX_HOME=str(tmp_path / "codex-nvidia"), CHAT_TEST_KEEP="kept")
    bridge = [str(tmp_path / "bridge.exe"), "-m", "agent_bridge"]
    config = {"mcp_servers": {"agent-bridge": {
        "command": bridge[0], "args": ["-m", "agent_bridge"],
        "env": {"AGENT_BRIDGE_STATE_DIR": str(tmp_path / "state"),
                "AGENT_BRIDGE_NVIDIA_CODEX_HOME": str(tmp_path / "codex-nvidia"),
                "AGENT_BRIDGE_HOST_LIMIT_SECONDS": "600", "ABC_MARK": "thread"},
        "env_vars": ["NVIDIA_API_KEY"], "tool_timeout_sec": 600, "tools": TOOLS}}}
    s = NvSession(tmp_path / "new", "turns", base_env=base, bridge_command=bridge, bridge_env={"ABC_MARK": "thread"})
    await s.ready(cwd=str(tmp_path))
    assert s.params("thread/start") == [{"cwd": str(tmp_path), "approvalPolicy": "never", "sandbox": "workspace-write",
                                         "model": MODEL, "config": config}]
    await s.turn(HELLO)
    events = await s.turn(USAGE)
    calls = [(e.kind, e.tool, e.status) for e in _activity(events) if e.kind in {"tool_call", "tool_result"}]
    assert calls == [("tool_call", "agent-bridge.usage", "inProgress"), ("tool_result", "agent-bridge.usage", "completed")]
    assert not _of(s.events, ApprovalRequested) and not s.params("thread/start")[1:]
    await s.close()

    reopened = NvSession(tmp_path / "resume", "resume", base_env=base, bridge_command=bridge,
                         bridge_env={"ABC_MARK": "thread"})
    await reopened.ready(cwd=str(tmp_path), resume=THREAD)
    assert [p["config"] for p in reopened.params("thread/resume")] == [config]
    await reopened.close()

    # With no command given, the bridge's own: this interpreter with -m agent_bridge.
    own = NvSession(tmp_path / "own", "bridge_failed", bridge_command=None)
    await own.ready()
    exe, args = default_command()
    server = own.params("thread/start")[0]["config"]["mcp_servers"]["agent-bridge"]
    assert (server["command"], server["args"]) == (exe, args)
    await own.close()
    for each in (s, reopened, own):
        assert each.records("mismatch") == []


def test_the_key_and_the_job_markers_stay_out_of_the_handed_bridge_whatever_names_them(tmp_path: Path) -> None:
    # Taken out after `bridge_env` is added, so a caller's extra variables cannot put the key's value in the config.
    config = bridge_server_config(_settings(tmp_path), command=["bridge.exe"], environ={},
                                  bridge_env={"NVIDIA_API_KEY": KEY, "AGENT_BRIDGE_PARENT_JOB": "codex-1",
                                              "AGENT_BRIDGE_PARENT_OWNER": "owner", "ABC_MARK": "kept"})
    env = config["mcp_servers"]["agent-bridge"]["env"]
    assert {n.upper() for n in env} >= {"ABC_MARK"}
    assert not {n.upper() for n in env} & {"NVIDIA_API_KEY", "AGENT_BRIDGE_PARENT_JOB", "AGENT_BRIDGE_PARENT_OWNER"}
    assert KEY not in json.dumps(config)
    assert config["mcp_servers"]["agent-bridge"]["env_vars"] == ["NVIDIA_API_KEY"]


STATE, LIMIT = "AGENT_BRIDGE_STATE_DIR", "AGENT_BRIDGE_HOST_LIMIT_SECONDS"
# What the environment says, what abc adds (`bridge_env`), and what the handed bridge is told of the state folder
# ("settings": the settings' folder; "rel-state": that folder made absolute against the session's) and of its tool
# limit. The bridge reads a blank folder as unset and falls back to `~/.agent-bridge`, so a blank one is not handed.
# The limit is the one abc gives Codex (`tool_timeout_sec`), since the bridge cannot read the NVIDIA home's config.
HANDED = [
    ({"PATH": "x"}, None, "settings", "600"),
    ({LIMIT: "60"}, None, "settings", "600"),
    ({LIMIT: "60"}, {LIMIT: "1200"}, "settings", "1200"),
    *(({name: blank, "PATH": "x"}, None, "settings", "600")
      for name in ([STATE, STATE.lower()] if os.name == "nt" else [STATE]) for blank in ("", "  ", "\t")),
    ({STATE: "rel-state", "PATH": "x"}, None, "rel-state", "600"),
    *([({LIMIT.lower(): "60"}, None, "settings", "600")] if os.name == "nt" else []),  # one variable whatever its case
]


@pytest.mark.parametrize(("environ", "bridge_env", "folder", "limit"), HANDED)
def test_the_handed_bridge_is_told_the_state_folder_abc_reads_and_the_tool_limit_codex_is_given(
        tmp_path: Path, environ: dict[str, str], bridge_env: dict[str, str] | None, folder: str, limit: str) -> None:
    session = tmp_path / "project"
    config = bridge_server_config(_settings(tmp_path), command=["bridge.exe"], environ=environ, bridge_env=bridge_env,
                                  cwd=str(session))
    server = config["mcp_servers"]["agent-bridge"]
    state = str(tmp_path / "state") if folder == "settings" else str((session / folder).resolve())
    assert server["env"] == {STATE: state, LIMIT: limit} and server["tool_timeout_sec"] == 600


def _link(link: Path, target: Path) -> None:
    """A folder link: a junction on Windows (no privilege needed), else a symbolic link."""
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(target, link, target_is_directory=True)


def test_a_relative_state_folder_with_dotdot_is_the_folder_a_process_in_a_linked_session_folder_makes(
        tmp_path: Path) -> None:
    """The session's folder is a link to a folder two levels down. The handed folder is the one a process started in
    the session's folder (as Codex starts the bridge) makes from the relative value, whatever the system makes of
    `..` after a link (POSIX follows the link; Windows reads `..` by name)."""
    real = tmp_path / "deep" / "real"
    real.mkdir(parents=True)
    session = tmp_path / "project"
    _link(session, real)
    relative = os.path.join("..", "state")
    config = bridge_server_config(_settings(tmp_path), command=["bridge.exe"],
                                  environ={STATE: relative, "PATH": "x"}, cwd=str(session))
    handed = Path(config["mcp_servers"]["agent-bridge"]["env"][STATE])
    subprocess.run([sys.executable, "-c", f"import os; os.makedirs({relative!r})"], cwd=session, check=True)
    assert handed.is_dir() and handed.is_absolute()


@pytest.mark.parametrize(("value", "handed"), [("  ", "settings"), ("rel-state", "rel-state")])
async def test_abc_watches_the_bridges_jobs_in_the_folder_it_hands_that_bridge(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str, handed: str) -> None:
    """abc runs in another folder than the session's and was told another folder for the bridge's jobs: the bridge is
    handed the settings' folder (for a blank value) or the relative one made absolute against the session's folder,
    and abc watches the jobs there."""
    elsewhere = tmp_path / "abc-cwd"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    s = NvSession(tmp_path, "turns", base_env=_base_env(tmp_path, **{STATE: value}),
                  bridge_state_dir=tmp_path / "told")
    await s.ready()  # the session's folder is tmp_path
    told = s.params("thread/start")[0]["config"]["mcp_servers"]["agent-bridge"]["env"][STATE]
    assert told == (str(tmp_path / "state") if handed == "settings" else str((tmp_path / handed).resolve()))
    assert s.orch._bridge.state_dir == Path(told)
    assert s.records("mismatch") == []
    await s.close()


# --- 5. no silent retry -------------------------------------------------------------------------------------------


async def test_a_refused_config_is_not_sent_again_without_it(tmp_path: Path) -> None:
    s = NvSession(tmp_path, "config_refused")
    await s.start()
    ended = await _ended(s)
    assert ended == SessionEnded("failed_to_start", None, "Codex refused thread/start: failed to load configuration: "
                                                          "invalid transport\nin `mcp_servers.agent-bridge`\n")
    started_ = s.params("thread/start")
    assert len(started_) == 1 and "command" in started_[0]["config"]["mcp_servers"]["agent-bridge"]


# --- 6. a bridge that does not start ------------------------------------------------------------------------------


async def test_a_bridge_that_does_not_start_is_one_line_outside_any_turn(tmp_path: Path) -> None:
    line = Notice(BRIDGE_FAILED.format(error=BRIDGE_ERROR))
    s = NvSession(tmp_path / "after", "bridge_failed", bridge_command=[str(tmp_path / "no_such_bridge.exe")])
    await s.ready()
    await s.until(lambda e: isinstance(e, Notice))
    await s.until(lambda e: False, timeout=0.5)
    assert _of(s.events, Notice) == [line] and not _of(s.events, TurnStarted)
    assert s.events[-1] == line and s.events[-2].mcp_servers[0].status == "failed"  # the repeated SessionReady first
    await s.close()

    # Variant: the two status lines moved before the thread/start reply, so the failure is known before the first
    # SessionReady. The line comes right after it.
    steps = _steps("bridge_failed")
    statuses = [st for st in steps if st.get("msg", {}).get("method") == "mcpServer/startupStatus/updated"]
    steps = [st for st in steps if st not in statuses]
    reply = next(i for i, st in enumerate(steps) if st["dir"] == "in" and "thread" in st["msg"].get("result", {}))
    steps[reply:reply] = statuses
    early = NvSession(tmp_path / "before", steps)
    await early.start()
    await early.until(lambda e: isinstance(e, Notice))
    await early.until(lambda e: False, timeout=0.5)
    assert [type(e) for e in early.events] == [SessionReady, Notice] and early.events[1] == line
    await early.close()


# --- 7. the model list --------------------------------------------------------------------------------------------


async def test_the_model_list_is_the_configured_model_with_the_bridges_efforts(tmp_path: Path) -> None:
    s = NvSession(tmp_path, "turns")
    ready = await s.ready()
    assert ready.capabilities.models == (
        ModelChoice(MODEL, MODEL, MODEL_DESCRIPTION, ("low", "medium", "high", "xhigh"), "high"),)
    with pytest.raises(Unsupported):
        await s.orch.set_effort("max")  # Codex's own lists offer it; the bridge's efforts do not
    assert not s.params("thread/settings/update")
    await s.close()


async def test_the_start_writes_the_model_list_call_and_does_not_wait_for_its_reply(tmp_path: Path) -> None:
    """`turns` with the `model/list` reply moved after the `thread/start` reply: the list is OpenAI's and none of it
    is offered, so the session is ready without it, and the late reply changes nothing."""
    steps = _steps("turns")
    listed = next(st for st in steps if st["dir"] == "in" and st["msg"].get("id") == steps[_at(steps, "model/list")]
                  ["msg"]["id"] and "method" not in st["msg"])
    steps.remove(listed)
    started = _at(steps, "thread/start")
    reply = next(i for i in range(started, len(steps)) if steps[i]["dir"] == "in" and "method" not in steps[i]["msg"])
    steps.insert(reply + 1, listed)
    s = NvSession(tmp_path, steps)
    await s.start()
    got = await s.until(lambda e: isinstance(e, (SessionReady, SessionEnded)), timeout=3.0)
    assert got and isinstance(got[-1], SessionReady), "no SessionReady before the model list's reply"
    ready = got[-1]
    assert [m.get("method") for m in s.written()][:5] == ["initialize", "initialized", "account/read", "model/list",
                                                           "thread/start"]
    assert ready.capabilities.models == (
        ModelChoice(MODEL, MODEL, MODEL_DESCRIPTION, ("low", "medium", "high", "xhigh"), "high"),)
    events = await s.turn("Reply with the single word: hello. Use no tools.")
    assert _of(events, TurnEnded)[-1].status == "completed"
    assert not _of(s.events, CallFailed) and not _of(s.events, SessionEnded)
    assert {e.capabilities.models for e in _of(s.events, SessionReady)} == {ready.capabilities.models}
    assert s.records("mismatch") == []
    await s.close()


# --- 8. defaults only on a new session ----------------------------------------------------------------------------


async def test_the_configured_model_and_effort_go_to_a_new_session_only(tmp_path: Path) -> None:
    s = NvSession(tmp_path / "new", "turns")
    ready = await s.ready()
    assert s.params("thread/start")[0]["model"] == MODEL and (ready.model, ready.effort) == (MODEL, "high")
    await s.turn(HELLO)
    assert s.params("turn/start")[0]["effort"] == "high"
    await s.close()

    asked = NvSession(tmp_path / "asked", "turns")
    ready = await asked.ready(model="nvidia/other-model", effort="low")
    assert asked.params("thread/start")[0]["model"] == "nvidia/other-model" and ready.effort == "low"
    await asked.turn(HELLO)
    assert asked.params("turn/start")[0]["effort"] == "low"
    await asked.close()

    # Reopened: no model on thread/resume and no effort on turn/start; it comes back with its own.
    reopened = NvSession(tmp_path / "resume", "resume")
    ready = await reopened.ready(resume=THREAD)
    assert "model" not in reopened.params("thread/resume")[0]
    assert (ready.model, ready.effort) == (MODEL, "high")
    await reopened.turn("Which single word did you reply with first in this conversation? One word. Use no tools.")
    assert "effort" not in reopened.params("turn/start")[0]
    await reopened.close()
    for each in (s, asked, reopened):
        assert each.records("mismatch") == []


# --- 9. the metadata warning once ---------------------------------------------------------------------------------


async def test_the_metadata_warning_is_shown_once_in_a_session(tmp_path: Path) -> None:
    s = NvSession(tmp_path / "turns", "turns")
    await s.ready()
    first = await s.turn(HELLO)
    second = await s.turn(USAGE)
    assert _notices(first) == [METADATA] and _notices(second) == []
    await s.close()

    # Variant: a copy of the warning comes before the first turn, with no turn open. It is dropped and does not use
    # up the one showing: the first turn still shows it.
    steps = _steps("turns")
    early = copy.deepcopy(steps[_at(steps, "warning")])
    steps.insert(_at(steps, "mcpServer/startupStatus/updated", 1) + 1, early)
    v = NvSession(tmp_path / "early", steps)
    await v.ready()
    await until(lambda: any(way == "in" and msg.get("method") == "warning" for way, msg in v.wire))  # read
    first = await v.turn(HELLO)
    second = await v.turn(USAGE)
    assert _notices(first) == [METADATA] and _notices(second) == []
    await v.close()


# --- 10. no images ------------------------------------------------------------------------------------------------


async def test_images_are_not_offered_and_a_message_with_one_is_refused(tmp_path: Path) -> None:
    s = NvSession(tmp_path, "turns")
    ready = await s.ready()
    caps = ready.capabilities
    assert not caps.images
    assert caps.steer and caps.sessions and caps.run_command and caps.stop_task and caps.context_meter and caps.resume
    picture = ImageAttachment(data=b"\x89PNG\r\n", media_type="image/png")
    with pytest.raises(Unsupported) as refused:
        await s.orch.send("What is in this picture?", [picture])
    assert str(refused.value) == NO_IMAGES
    with pytest.raises(Unsupported):
        await s.orch.steer("m1", "And this one?", [picture])
    assert not s.params("turn/start") and not s.params("turn/steer") and not _of(s.events, TurnStarted)
    await s.turn(HELLO)  # a message with no image goes as before
    assert s.params("turn/start")[0]["input"] == [{"type": "text", "text": HELLO}]
    await s.close()


# --- 11. rate limits ----------------------------------------------------------------------------------------------


async def test_the_null_rate_limits_show_none_and_a_refresh_gives_the_context_meter_only(tmp_path: Path) -> None:
    s = NvSession(tmp_path, "turns")
    await s.ready()
    await s.turn(HELLO)
    await s.turn(USAGE)
    assert all(not e.limits for e in _of(s.events, UsageUpdated))
    seen = len(s.events)
    await s.orch.refresh_usage()
    got = await s.until(lambda e: isinstance(e, (UsageUpdated, CallFailed)))
    assert got == [UsageUpdated(context_used=13666, context_size=258400, limits=())]
    await s.until(lambda e: False, timeout=0.3)
    assert not _of(s.events[seen:], CallFailed)
    await s.close()


# --- 12. cli ------------------------------------------------------------------------------------------------------


async def test_abc_offers_the_route_and_builds_it_reading_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("AGENT_BRIDGE_NVIDIA_CODEX_HOME", str(tmp_path / "home"))
    assert cli.build_parser().parse_args(["--orchestrator", "nvidia"]).orchestrator == "nvidia"
    orch, problem = cli.load_orchestrator("nvidia")
    assert problem is None and isinstance(orch, NvidiaOrchestrator) and orch.name == "nvidia"
    assert orch._bridge_state_dir == tmp_path / "state"
    assert not (tmp_path / "state").exists() and not (tmp_path / "home").exists()
    assert cli.reopen_line("nvidia", THREAD) == f"To reopen this session: abc --orchestrator nvidia --resume {THREAD}"
