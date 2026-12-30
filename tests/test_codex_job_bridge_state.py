"""A bridge given a state folder (`AGENT_BRIDGE_STATE_DIR`) hands it, with the CLI paths named beside it, to the
bridge server a Codex job starts from the user's Codex config (`backends.codex.bridge_env_flags`). Codex gives an MCP
server only the variables its config names, so without this that server opened the usual `~/.agent-bridge`. Codex
refuses to start when such a flag names a server its config does not have, or one reached by URL, so then nothing is
added. The stand-in Codex reads each `-c mcp_servers.agent-bridge.env.NAME=VALUE` it is started with as TOML, as Codex
does, and says what the bridge server would be given."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from agent_bridge.backends.codex import CodexRunner, build_codex_args
from agent_bridge.backends.nvidia import NvidiaRunner
from agent_bridge.config import Settings
from agent_bridge.jobs import JobManager
from agent_bridge.models import RunRequest
from agent_bridge.nesting import NOT_NESTED
from agent_bridge.server import create_server

STAND_IN = r'''
import json, os, sys, tomllib

args = sys.argv[1:]
if args and args[-1] == "-":
    sys.stdin.read()
prefix = "mcp_servers.agent-bridge.env."
handed = {}
other_bridge_words = []
for i, word in enumerate(args):
    if word.startswith(prefix) and i and args[i - 1] == "-c":
        name, _, value = word[len(prefix):].partition("=")
        handed[name] = tomllib.loads("v = " + value)["v"]
    elif "mcp_servers" in word:
        other_bridge_words.append(word)
payload = {"argv": args, "handed": handed, "other": other_bridge_words, "codex_home": os.environ.get("CODEX_HOME")}
tid = args[-2] if len(args) > 2 and args[1] == "resume" else "thread-1"
print(json.dumps({"type": "thread.started", "thread_id": tid}), flush=True)
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(payload)}}), flush=True)
print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}}), flush=True)
'''

BRIDGE_OFF = 'mcp_servers={ "agent-bridge" = { command = "off", enabled = false } }'  # every Codex job's servers are off
BRIDGE_BY_COMMAND = '[mcp_servers.agent-bridge]\ncommand = "python"\nargs = ["-m", "agent_bridge"]\n'


class _StandInCodex(CodexRunner):
    def __init__(self, settings: Settings, script: Path) -> None:
        self._script = script
        super().__init__(settings)

    def resolve_command(self) -> list[str]:
        return [sys.executable, str(self._script)]


class _StandInNvidia(NvidiaRunner):
    def __init__(self, settings: Settings, script: Path) -> None:
        self._script = script
        super().__init__(settings)

    def resolve_command(self) -> list[str]:
        return [sys.executable, str(self._script)]


def _stand_in(tmp_path: Path) -> Path:
    script = tmp_path / "stand_in_codex.py"
    script.write_text(STAND_IN, encoding="utf-8")
    return script


def _codex_home(tmp_path: Path, config: str | None, name: str = "codex-home") -> Path:
    home = tmp_path / name
    home.mkdir(parents=True, exist_ok=True)
    if config is not None:
        (home / "config.toml").write_text(config, encoding="utf-8")
    return home


def _bridge_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, state: str | None) -> dict[str, str]:
    """The bridge's environment: the state folder (or none) and every CLI path pointed at a file that does not
    exist. Returns the CLI paths."""
    if state is None:
        monkeypatch.delenv("AGENT_BRIDGE_STATE_DIR", raising=False)
    else:
        monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", state)
    bins = {name: str(tmp_path / f"no-such-{name.lower()}.exe")
            for name in ("AGENT_BRIDGE_AGY_BIN", "AGENT_BRIDGE_CODEX_BIN", "AGENT_BRIDGE_CLAUDE_BIN")}
    for name, value in bins.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("AGENT_BRIDGE_NVIDIA_CODEX_HOME", raising=False)
    return bins


async def _seen(runner: CodexRunner | NvidiaRunner, request: RunRequest) -> dict:
    result = await runner.run(request)
    assert result.status == "completed", result.error
    return json.loads(result.response)


async def test_a_codex_job_of_a_bridge_given_a_state_folder_hands_it_to_the_bridge_server_codex_starts(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state = tmp_path / "state folder é"
    bins = _bridge_env(monkeypatch, tmp_path, str(state))
    monkeypatch.setenv("CODEX_HOME", str(_codex_home(tmp_path, BRIDGE_BY_COMMAND + 'env = { KEEP = "yes" }\n')))
    settings = Settings.from_env()
    runner = _StandInCodex(settings, _stand_in(tmp_path))
    want = {"AGENT_BRIDGE_STATE_DIR": str(state), **bins}

    # A new job, as the bridge's `run` tool starts it.
    manager = JobManager(settings, codex_runner=runner)
    mcp, _ = create_server(settings=settings, manager=manager, nesting=NOT_NESTED)
    try:
        raw = await mcp.call_tool("run", {"backend": "codex", "prompt": "hi", "cwd": str(tmp_path),
                                          "wait_seconds": 30})
        out = raw.structured_content if hasattr(raw, "structured_content") else json.loads(raw[0].text)
        assert out["status"] == "completed", out
        assert json.loads(out["response"])["handed"] == want
    finally:
        await manager.shutdown()

    # A resumed session and a built-in review are handed the same.
    for request in (RunRequest(backend="codex", prompt="next", cwd=str(tmp_path), session_id="sid-1"),
                    RunRequest(backend="codex", prompt="", cwd=str(tmp_path), review_scope="uncommitted")):
        assert (await _seen(runner, request))["handed"] == want


async def test_a_relative_state_folder_is_handed_as_the_absolute_folder_the_bridge_uses(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    _bridge_env(monkeypatch, tmp_path, "relative-state")
    monkeypatch.setenv("CODEX_HOME", str(_codex_home(tmp_path, BRIDGE_BY_COMMAND)))
    runner = _StandInCodex(Settings.from_env(), _stand_in(tmp_path))
    seen = await _seen(runner, RunRequest(backend="codex", prompt="hi", cwd=str(tmp_path)))
    assert seen["handed"]["AGENT_BRIDGE_STATE_DIR"] == str(tmp_path / "relative-state")


async def test_with_no_state_folder_given_a_codex_job_is_started_as_before(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _bridge_env(monkeypatch, tmp_path, None)
    monkeypatch.setenv("CODEX_HOME", str(_codex_home(tmp_path, BRIDGE_BY_COMMAND)))
    settings = Settings.from_env()
    runner = _StandInCodex(settings, _stand_in(tmp_path))
    request = RunRequest(backend="codex", prompt="hi", cwd=str(tmp_path))
    seen = await _seen(runner, request)
    model, effort = runner._effective_model(None), runner._effective_effort(None)
    plain, _ = build_codex_args(request, base=[], effective_model=model, effective_effort=effort,
                                extra_config_flags=["-c", BRIDGE_OFF])
    assert seen["handed"] == {} and seen["argv"] == plain


@pytest.mark.parametrize(("config", "off"), [
    (None, []),  # no config.toml at all
    ('[mcp_servers.other]\ncommand = "python"\n',  # no bridge server
     ['mcp_servers={ "other" = { command = "off", enabled = false } }']),
    ('[mcp_servers.agent-bridge]\nurl = "http://127.0.0.1:9/mcp"\n',  # the bridge reached by URL
     ['mcp_servers={ "agent-bridge" = { url = "http://127.0.0.1/off", enabled = false } }']),
    ("[mcp_servers.agent-bridge\ncommand = ", []),  # a config that does not parse
], ids=["no-config", "no-bridge-server", "bridge-by-url", "unreadable"])
async def test_a_codex_config_with_no_bridge_server_started_by_command_gets_no_bridge_flags(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, config: str | None, off: list[str]) -> None:
    """Codex refuses to start on an env flag for a server it does not have ("invalid transport") or one reached by
    URL ("env is not supported for streamable_http")."""
    _bridge_env(monkeypatch, tmp_path, str(tmp_path / "state"))
    monkeypatch.setenv("CODEX_HOME", str(_codex_home(tmp_path, config)))
    runner = _StandInCodex(Settings.from_env(), _stand_in(tmp_path))
    seen = await _seen(runner, RunRequest(backend="codex", prompt="hi", cwd=str(tmp_path)))
    assert seen["handed"] == {} and seen["other"] == off


async def test_an_nvidia_job_hands_the_state_folder_when_the_nvidia_home_names_the_bridge_server(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state = tmp_path / "state"
    bins = _bridge_env(monkeypatch, tmp_path, str(state))
    monkeypatch.setenv("NVIDIA_API_KEY", "nvapi-test-not-real")
    nvidia_home = _codex_home(tmp_path, BRIDGE_BY_COMMAND, name="nvidia-home")
    monkeypatch.setenv("AGENT_BRIDGE_NVIDIA_CODEX_HOME", str(nvidia_home))
    monkeypatch.setenv("CODEX_HOME", str(_codex_home(tmp_path, None)))  # the user's own home names no bridge
    settings = Settings.from_env()
    seen = await _seen(_StandInNvidia(settings, _stand_in(tmp_path)),
                       RunRequest(backend="nvidia", prompt="hi", cwd=str(tmp_path)))
    assert seen["codex_home"] == str(nvidia_home)
    assert seen["handed"] == {"AGENT_BRIDGE_STATE_DIR": str(state), **bins,
                              "AGENT_BRIDGE_NVIDIA_CODEX_HOME": str(nvidia_home)}

    # An NVIDIA home whose config names no bridge server gets none.
    (nvidia_home / "config.toml").unlink()
    seen = await _seen(_StandInNvidia(Settings.from_env(), _stand_in(tmp_path)),
                       RunRequest(backend="nvidia", prompt="hi", cwd=str(tmp_path)))
    assert seen["handed"] == {}
