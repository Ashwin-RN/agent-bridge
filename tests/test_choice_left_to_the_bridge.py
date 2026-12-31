"""A job whose caller leaves the model to the bridge: on a PC with one plan, for a review, at a level the caller set,
and in what the hosts are told."""

from __future__ import annotations

import dataclasses
import json
import re
import sys
from importlib import resources
from pathlib import Path
from typing import Any

import pytest

from agent_bridge import install_cmd, pick, scores
from agent_bridge.jobs import JobManager
from agent_bridge.models import RunRequest, RunResult
from agent_bridge.server import create_server
from test_pick import ask, world  # noqa: F401
from test_surface import _settings


class Seen:
    """Stands in for a CLI: keeps the request it is given."""

    def __init__(self) -> None:
        self.requests: list[RunRequest] = []

    async def run(self, request: RunRequest, **_: Any) -> RunResult:
        self.requests.append(request)
        return RunResult(status="completed", response="done")


async def test_with_claude_alone_and_no_list_read_every_kind_of_job_gets_a_model(tmp_path: Path) -> None:
    manager = JobManager(dataclasses.replace(_settings(tmp_path), claude_bin=sys.executable))
    chosen = {}
    for kind in pick.KINDS:
        for size in pick.SIZES:
            request = ask(manager, tmp_path, kind=kind, size=size)
            assert request.backend == "claude" and request.model and request.effort
            chosen[kind, size] = request.model
    assert chosen["look-up", "small"] != chosen["hard", "large"]  # light work does not take the dearest
    await manager.shutdown()


@pytest.fixture
async def bridge(world: Any) -> Any:  # noqa: F811
    """The bridge's tools, over a manager whose CLIs are stand-ins."""
    manager, folder = world
    await manager.shutdown()
    mcp, manager = create_server(settings=manager.settings)
    seen = Seen()
    manager.codex_runner = manager.neon_runner = manager.claude_runner = seen
    yield mcp, manager, folder, seen
    await manager.shutdown()


async def run(mcp: Any, folder: Path, **given: Any) -> dict[str, Any]:
    result = await mcp.call_tool("run", {"cwd": str(folder), "wait_seconds": 20, **given})
    content = result.content if hasattr(result, "content") else result[0]
    return json.loads(content[0].text)


async def test_a_review_that_names_no_backend_goes_where_the_bridge_picks(bridge: Any) -> None:
    mcp, manager, folder, seen = bridge
    reply = await run(mcp, folder, review={"scope": "base", "base": "dev", "focus": "Look at the parser."})
    expected, first = ask(manager, folder, kind="review"), seen.requests[-1]
    assert (first.backend, first.model, first.effort) == (expected.backend, expected.model, expected.effort)
    assert first.backend != "codex" and first.review_scope is None
    assert "`dev`" in first.prompt and "Look at the parser." in first.prompt
    assert first.label == f"{first.backend}-review-base" and reply["picked"]

    await run(mcp, folder, review={"scope": "uncommitted"}, fast=True)  # only Codex has a faster tier
    second = seen.requests[-1]
    assert second.backend == "codex" and second.model
    assert second.review_scope == "uncommitted" and second.prompt == ""  # Codex's own review
    assert second.label == "codex-review-uncommitted"
    for scope, given in (("base", {"base": "dev"}), ("commit", {"commit": "abc1234"})):
        await run(mcp, folder, review={"scope": scope, **given}, fast=True, label="mine")
        asked = seen.requests[-1]
        assert (asked.review_scope, asked.review_base, asked.review_commit, asked.label) == (
            scope, given.get("base"), given.get("commit"), "mine")

    await run(mcp, folder, review={"scope": "uncommitted"}, backend="claude")
    assert seen.requests[-1].backend == "claude"  # a backend named is still the one


async def test_a_review_still_refuses_what_it_cannot_be(bridge: Any) -> None:
    mcp, manager, folder, seen = bridge
    here = manager.settings
    nothing = dataclasses.replace(here, codex_bin="none", agy_bin="none", claude_bin="none")
    for manager.settings in (here, nothing):  # the call is what is wrong, also where no model could be picked
        for given, said in (({"mode": "edit"}, "read-only"), ({"worktree": True}, "read-only"),
                            ({"resume_from": "codex-1a2b3c4d"}, "new session"),
                            ({"review": {"scope": "commit"}}, "review.commit")):
            with pytest.raises(Exception, match=said):
                await run(mcp, folder, **{"review": {"scope": "uncommitted"}, **given})
    assert seen.requests == []


async def test_a_level_the_caller_sets_is_the_one_the_models_are_compared_at(world: Any) -> None:  # noqa: F811
    manager, folder = world
    table, found = scores.table(manager.settings.state_dir)[1], pick.candidates(manager.settings.state_dir)
    assert table
    for kind in pick.KINDS:
        for level in ("low", "medium", "high", "xhigh"):
            request = ask(manager, folder, kind=kind, effort=level)
            assert request.effort == level
            at = {c.model: c for c in found if c.effort == level}
            assert request.model in at, (kind, level)  # never a model judged at another level than the one it runs at
            good = [c for c in at.values() if c.fits(kind, pick.KINDS[kind])]
            if good:
                assert at[request.model] in good and "good enough" in request.pick["why"]
            else:  # said, and the best of those there are
                assert request.model == max(at.values(), key=lambda c: c.good(kind)).model
                assert f"none is good enough at {level}" in request.pick["why"]
    await manager.shutdown()


async def test_a_level_no_model_is_scored_at_still_gets_a_job_and_says_so(world: Any) -> None:  # noqa: F811
    manager, folder = world
    path = manager.settings.state_dir / "chat" / "models.json"
    path.write_text(json.dumps({"claude": {"models": [{"id": "opus", "label": "Opus 5.5", "efforts": ["high"]}]}}),
                    encoding="utf-8")
    manager.settings = dataclasses.replace(manager.settings, codex_bin="none", agy_bin="none")
    request = ask(manager, folder, kind="build", effort="low")
    assert (request.backend, request.model, request.effort) == ("claude", "opus", "low")
    why = request.pick["why"]
    assert "no score at low" in why and "judged at high" in why and "good enough" not in why
    opus = [c for c in pick.candidates(manager.settings.state_dir) if c.backend == "claude"]
    assert opus and all(c.effort != "low" for c in opus)
    picked = pick.pick(opus, "build", "normal", {}, pool_of=lambda *_: "claude", effort="low")
    assert picked is not None and picked.effort == "low"  # the level the job runs at
    await manager.shutdown()


def test_the_hosts_are_told_one_thing_and_no_text_hands_out_a_model() -> None:
    skill = (Path(__file__).resolve().parents[1] / "skills" / "bridge-routing" / "SKILL.md").read_text(encoding="utf-8")
    hosts = install_cmd.packaged_host_instructions()
    for text in (skill, hosts):
        assert "`kind`" in text and "`size`" in text and "the bridge picks" in text
        words = set(re.findall(r"[\w.-]+", text.lower())) - set(pick.AGENTS.values())  # `neon` is a backend too
        noted = json.loads(resources.files("agent_bridge").joinpath("model_notes.json").read_text(encoding="utf-8"))
        known = {pick.family(one["model"]) for one in noted["models"]}  # "astra", "nemotron super"
        for name in {word for names in known for word in names.split() if len(word) > 2} | {"flash"}:
            handed_out = [word for word in words if name in word and not word.startswith("agy-")]  # `agy-opus` is one
            assert not handed_out, handed_out
