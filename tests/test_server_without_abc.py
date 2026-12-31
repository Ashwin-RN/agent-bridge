"""The bridge's server runs with none of abc: abc is built on it, never the other way round."""

import ast
import json
import subprocess
import sys
from pathlib import Path

import agent_bridge

ROOT = Path(agent_bridge.__file__).parent
ABC = ("chat", "toolsvc")  # abc itself, and the tool server it gives its own agents

# Plays what the server does for a job and for its lists, with every import of abc refused.
WITHOUT = """\
import asyncio, dataclasses, json, sys, time
from pathlib import Path

class Refuses:
    def find_spec(self, name, path=None, target=None):
        if name.startswith("agent_bridge.chat"):
            raise ImportError("abc was asked for: " + name)

sys.meta_path.insert(0, Refuses())
import agent_bridge.server
from agent_bridge import facts, plan_lists, scores
from agent_bridge.backends import model_health
from agent_bridge.backends.claude import ClaudeRunner, claude_quota_from_usage
from agent_bridge.backends.codex import build_codex_args
from agent_bridge.config import Settings
from agent_bridge.models import RunRequest

state = Path(sys.argv[1])
settings = Settings.from_env()
ask = lambda backend: RunRequest(backend=backend, prompt="hi", cwd=str(state), job_id="j-1")
env = ClaudeRunner(settings).build_env(ask("claude"))
argv, _ = build_codex_args(ask("codex"), base=["codex"], effective_model=None, effective_effort=None)
usage = {"rate_limits": {"limits": [{"kind": "session", "percent": 40}]}}

async def read(agent, settings):
    return plan_lists.Listed(plan_lists.claude_models([{"value": "haiku"}]))

asyncio.run(facts.refresh(settings, read=read, get=lambda name: []))
model_health.note(state, "nvidia", "m", model_health.WORKS, "answered")
print(json.dumps({"connectors": env.get("ENABLE_CLAUDEAI_MCP_SERVERS"), "codex": len(argv) > 1,
                  "left": claude_quota_from_usage(usage)["windows"][0]["remaining_percent"],
                  "read": plan_lists.read_at(state, "claude") > 0, "wanted": facts.wanted(settings),
                  "health": bool(model_health.states(state, "nvidia"))}))
"""


def test_the_server_starts_jobs_and_keeps_its_lists_with_no_part_of_abc(tmp_path: Path, monkeypatch) -> None:
    script = tmp_path / "without.py"
    script.write_text(WITHOUT, encoding="utf-8")
    program = tmp_path / "cli.exe"  # there, and never started: the lists are read by a stand-in
    program.write_bytes(b"")
    for name in ("CLAUDE", "CODEX", "AGY"):
        monkeypatch.setenv(f"AGENT_BRIDGE_{name}_BIN", str(program))
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path / "state"))
    done = subprocess.run([sys.executable, str(script), str(tmp_path / "state")], capture_output=True, text=True,
                          timeout=60)
    assert done.returncode == 0, done.stderr[-2000:]
    assert json.loads(done.stdout) == {"connectors": "false", "codex": True, "left": 60.0, "read": True,
                                       "wanted": True, "health": True}


def test_no_module_of_the_server_asks_for_abc_not_even_inside_a_function() -> None:
    asked = []
    for path in ROOT.rglob("*.py"):
        if path.relative_to(ROOT).parts[0] in ABC:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = ([node.module or "", *(f"{node.module}.{one.name}" for one in node.names)]
                     if isinstance(node, ast.ImportFrom) else [one.name for one in node.names]
                     if isinstance(node, ast.Import) else [])
            asked += [f"{path.name}:{node.lineno}" for name in names if name.startswith("agent_bridge.chat")]
    assert not asked
