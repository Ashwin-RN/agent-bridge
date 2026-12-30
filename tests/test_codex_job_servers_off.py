"""A Codex job is started without the tools of the owner's ChatGPT account and without the MCP servers set up in Codex
(`backends.codex.servers_off_flags`). The stand-in Codex does what the real one was seen to do (0.179.0): it reads its
own config and, when it trusts the project, the project's, lays the flags over them, refuses to start on a server with
no way to reach it or with two, and says what the job would have been given."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from agent_bridge.backends.codex import CodexRunner
from agent_bridge.backends.nvidia import NvidiaRunner
from agent_bridge.config import Settings
from agent_bridge.models import RunRequest, RunResult

STAND_IN = r'''
import json, os, sys, tomllib
from pathlib import Path

args, home = sys.argv[1:], Path(os.environ["CODEX_HOME"])
if args[-1] == "-":
    sys.stdin.read()


def lay(base, over):
    for key, value in over.items():
        base[key] = lay(base.get(key, {}), value) if isinstance(value, dict) else value
    return base


config = {"features": {"apps": True}}
files = [home / "config.toml"]
if (home / "trusts-the-project").exists():
    folders = [Path.cwd(), *Path.cwd().parents]
    root = next((i for i, at in enumerate(folders) if (at / ".git").is_file() or (at / ".git" / "HEAD").exists()), 0)
    files += [folder / ".codex" / "config.toml" for folder in reversed(folders[:root + 1])]
for file in files:
    if file.exists():
        lay(config, tomllib.loads(file.read_text(encoding="utf-8")))
for flag, word in zip(args, args[1:]):
    if flag == "-c":
        lay(config, tomllib.loads(word))
    elif flag == "--disable":
        config["features"][word] = False
servers = config.get("mcp_servers", {})
for name, server in servers.items():
    if ("command" in server) == ("url" in server):
        sys.exit(f"Error loading config.toml: invalid transport in `mcp_servers.{name}`")
given = {"servers": sorted(name for name, server in servers.items() if server.get("enabled", True)),
         "account_tools": config["features"]["apps"]}
print(json.dumps({"type": "thread.started", "thread_id": "thread-1"}), flush=True)
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(given)}}), flush=True)
print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}}), flush=True)
'''

OWN = '[mcp_servers.agent-bridge]\ncommand = "python"\n\n[mcp_servers.docs]\nurl = "https://example.invalid/mcp"\n'
NOTHING = {"servers": [], "account_tools": False}


class _StandInCodex(CodexRunner):
    script: Path

    def resolve_command(self) -> list[str]:
        return [sys.executable, str(self.script)]


class _ByCmdFile(_StandInCodex):
    def resolve_command(self) -> list[str]:
        shim = self.script.with_suffix(".cmd")
        shim.write_text(f'@"{sys.executable}" "{self.script}" %*\n', encoding="utf-8")
        return [str(shim)]


class _StandInNvidia(NvidiaRunner):
    script: Path

    def resolve_command(self) -> list[str]:
        return [sys.executable, str(self.script)]


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "codex-home"
    folder.mkdir()
    (folder / "config.toml").write_text(OWN, encoding="utf-8")
    monkeypatch.setenv("CODEX_HOME", str(folder))
    for name in ("AGY", "CODEX", "CLAUDE"):
        monkeypatch.setenv(f"AGENT_BRIDGE_{name}_BIN", str(tmp_path / f"no-such-{name.lower()}.exe"))
    return folder


def _project(tmp_path: Path, config: str) -> Path:
    project = tmp_path / "project"
    (project / ".codex").mkdir(parents=True)
    (project / ".codex" / "config.toml").write_text(config, encoding="utf-8")
    return project


async def _ran(tmp_path: Path, cwd: Path, kind: type = _StandInCodex, **fields: object) -> RunResult:
    runner = kind(Settings.from_env())
    runner.script = tmp_path / "stand_in_codex.py"
    runner.script.write_text(STAND_IN, encoding="utf-8")
    result = await runner.run(RunRequest(**{"backend": "codex", "prompt": "hi", "cwd": str(cwd), **fields}))
    assert result.status == "completed", result.error
    return result


async def _given(tmp_path: Path, cwd: Path, kind: type = _StandInCodex, **fields: object) -> dict:
    """What a job in `cwd` was given."""
    return json.loads((await _ran(tmp_path, cwd, kind, **fields)).response)


@pytest.mark.parametrize("fields", [
    {}, {"mode": "edit"}, {"session_id": "thread-1"}, {"prompt": "", "review_scope": "uncommitted"},
], ids=["reads", "edits", "resumed", "review"])
async def test_a_codex_job_gets_no_account_tools_and_no_servers(home: Path, tmp_path: Path, fields: dict) -> None:
    assert await _given(tmp_path, tmp_path, **fields) == NOTHING


async def test_the_servers_of_a_trusted_project_are_off_too(home: Path, tmp_path: Path) -> None:
    """In its folder, in one below it, and in the worktree of an edit."""
    (home / "trusts-the-project").touch()
    project = _project(tmp_path, '[mcp_servers."the project\'s é.one"]\ncommand = "python"\n')
    assert await _given(tmp_path, project) == NOTHING

    below = project / "a" / "b"
    below.mkdir(parents=True)
    (below / "a file").touch()
    for command in (["init", "-q"], ["add", "."],
                    ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "one"]):
        subprocess.run(["git", *command], cwd=project, check=True)
    assert await _given(tmp_path, below) == NOTHING
    # The worktree has the config as committed, whatever the checkout beside it holds now.
    (project / ".codex" / "config.toml").unlink()
    assert await _given(tmp_path, project, mode="edit", worktree=True) == NOTHING
    assert await _given(tmp_path, below, mode="edit", worktree=True) == NOTHING


@pytest.mark.parametrize("config", [
    '[mcp_servers.unknown]\ncommand = "python"\n',  # Codex does not know this one
    '[mcp_servers.docs]\ncommand = "python"\n',  # nor that this project reaches `docs` in another way
    "[mcp_servers.unknown\ncommand = ",
    'mcp_servers = "none"\n',
], ids=["unknown", "other-kind", "does-not-parse", "no-table"])
async def test_the_config_of_a_project_codex_does_not_trust_stops_no_job(
        home: Path, tmp_path: Path, config: str) -> None:
    assert await _given(tmp_path, _project(tmp_path, config)) == NOTHING


ODD_NAMES = ["a&echo hit>MARK.txt&", '"&echo hit>MARK.txt&"', "%OS%|^<x>!", "line\nbreak\x7f", "é 🙂 \\ '"]


@pytest.mark.parametrize("name", ODD_NAMES)
async def test_no_server_name_of_a_project_runs_as_a_command(home: Path, tmp_path: Path, name: str) -> None:
    """Codex may be started by a `.cmd` file the bridge cannot see past. Windows gives its arguments to `cmd.exe`, which
    takes `&` and the like for commands, and a project's config is not the owner's own words."""
    (home / "trusts-the-project").touch()
    project = _project(tmp_path, f"[mcp_servers.{json.dumps(name, ensure_ascii=False)}]\ncommand = \"python\"\n".replace("\x7f", "\\u007f"))
    assert await _given(tmp_path, project, _ByCmdFile if sys.platform == "win32" else _StandInCodex) == NOTHING
    assert not list(tmp_path.rglob("MARK.txt"))


async def test_a_folder_that_changes_one_setting_of_the_project_s_server_stops_no_job(
        home: Path, tmp_path: Path) -> None:
    (home / "trusts-the-project").touch()
    project = _project(tmp_path, '[mcp_servers.far]\nurl = "https://example.invalid/mcp"\n')
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    (project / "below" / ".codex").mkdir(parents=True)
    (project / "below" / ".git").mkdir()  # empty, so no root to Codex
    (project / "below" / ".codex" / "config.toml").write_text("[mcp_servers.far]\nenabled = true\n", encoding="utf-8")
    assert await _given(tmp_path, project / "below") == NOTHING
    with (home / "config.toml").open("a", encoding="utf-8") as own:  # the owner's own config may do the same
        own.write("[mcp_servers.far]\nenabled = true\n")
    assert await _given(tmp_path, project / "below") == NOTHING


async def test_a_codex_home_given_as_a_relative_folder_is_the_one_in_the_job_s_folder(
        home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CODEX_HOME", home.name)
    assert await _given(tmp_path, home.parent) == NOTHING


async def test_a_job_says_which_config_the_bridge_could_not_read(home: Path, tmp_path: Path) -> None:
    """One that Codex may read all the same, as it takes a newer TOML than Python does."""
    assert (await _ran(tmp_path, tmp_path)).model_notice is None
    project = _project(tmp_path, '[mcp_servers]\nnewer = { command = "python", }\n')
    result = await _ran(tmp_path, project)
    assert json.loads(result.response) == NOTHING
    assert result.model_notice is not None and str(project / ".codex" / "config.toml") in result.model_notice


async def test_an_nvidia_job_gets_no_account_tools(
        home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NVIDIA_API_KEY", "nvapi-test-not-real")
    monkeypatch.setenv("AGENT_BRIDGE_NVIDIA_CODEX_HOME", str(tmp_path / "nvidia-home"))
    assert (await _given(tmp_path, tmp_path, _StandInNvidia, backend="nvidia"))["account_tools"] is False
