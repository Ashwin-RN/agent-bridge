"""The owner's skills on every agent (`chat/skills.py`): `abc skill`, what each lead is told of them, and the smaller
list Claude Code starts with. Each test has a home folder of its own with skills in it. No real CLI starts."""

from __future__ import annotations

import dataclasses
import json
import re
from pathlib import Path
from typing import Any

import pytest
from test_abc_agent_session import make  # noqa: F401 - a fixture
from test_chat_claude_small_start import Claude, _abc, child  # noqa: F401 - a fixture
from test_session import READY, Starter
from test_surface import _settings

from agent_bridge.chat import cli, skills
from agent_bridge.chat.agents.plain import plain
from agent_bridge.chat.agents.routes import job_options
from agent_bridge.chat.claude import build_args
from agent_bridge.chat.contract import SessionOptions, SessionReady
from agent_bridge.chat.scripted import ScriptedOrchestrator


def skill(folder: Path, description: str, body: str = "Do it well.", more: str = "") -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(f"---\nname: {folder.name}\ndescription: {description}\n{more}---\n\n{body}\n",
                                     encoding="utf-8")


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    claude = home / ".claude"
    for name in ("USERPROFILE", "HOME"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude))
    for name in ("CODEX_HOME", "ANTHROPIC_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path / "state"))
    skill(claude / "skills" / "plans", "Questions a plan until it holds. Use it before a build.", "Ask one at a time.")
    skill(claude / "skills" / "private", "A look back at the day's work.", more="disable-model-invocation: true\n")
    skill(claude / "skills" / "forked", "Runs in an agent of its own.", more="context: fork\n")
    skill(claude / "skills" / ".trash" / "gone", "Deleted by the owner.")
    skill(home / ".agents" / "skills" / "shared", ">-\n  Kept where every agent\n  looks for skills.")
    skill(home / ".gemini" / "config" / "skills" / "plans", "Questions a plan until it holds.")
    account = claude / "skills" / "synced" / "an-account"
    skill(account / "pptx", "Use this skill any time a .pptx file is involved.")
    skill(account / "computer-use", "Controls the desktop app's screen.")
    plugin = home / "plugin"
    skill(plugin / "skills" / "looks", '"Design with a point of view: \\"bold\\" first."')
    installs = {"looks@market": [{"scope": "user", "installPath": str(plugin)}],
                "off@market": [{"scope": "user", "installPath": str(home / "off")}]}
    skill(home / "off" / "skills" / "unused", "Of a plugin that is turned off.")
    (claude / "plugins").mkdir()
    (claude / "plugins" / "installed_plugins.json").write_text(json.dumps({"plugins": installs}), encoding="utf-8")
    say(home, enabledPlugins={"looks@market": True, "off@market": False})
    monkeypatch.chdir(tmp_path)
    return home


def say(home: Path, **settings: Any) -> None:
    """The owner's Claude Code settings, those already there kept."""
    path = home / ".claude" / "settings.json"
    before = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    path.write_text(json.dumps({**before, **settings}), encoding="utf-8")


def listed(capsys: pytest.CaptureFixture[str]) -> dict[str, str]:
    capsys.readouterr()
    assert cli.main(["skill"]) == 0
    return dict(re.split(r":\s", line, maxsplit=1) for line in capsys.readouterr().out.splitlines())


def told(agent: str, home: Path) -> list[str]:
    """The skills a lead on `agent` is told of."""
    options = cli.skill_reach(cli.lead_options(SessionOptions(cwd=str(home))), agent)
    return [line[2:].split(":")[0] for line in options.skills.text.splitlines()[1:]]


# --- the command ---


def test_the_command_lists_the_owners_skills_and_those_of_their_plugins_and_the_accounts_documents(home, capsys):
    assert listed(capsys) == {
        "looks": 'Design with a point of view: "bold" first.', "plans": "Questions a plan until it holds.",
        "pptx": "Use this skill any time a .pptx file is involved.",
        "private": "A look back at the day's work. (only when the owner asks for it)",
        "shared": "Kept where every agent looks for skills."}


def test_the_command_gives_a_skills_text_and_its_folder_and_not_its_header(home, capsys):
    assert cli.main(["skill", "plans"]) == 0
    first, text = capsys.readouterr().out.split("\n", 1)
    assert str(home / ".claude" / "skills" / "plans") in first and text == "Ask one at a time.\n"
    assert cli.main(["skill", "looks:looks"]) == 0  # as Claude Code names a plugin's


def test_a_skill_only_the_owner_starts_is_given_when_they_asked_for_it(home, capsys):
    assert cli.main(["skill", "private"]) == 1
    out, err = capsys.readouterr()
    assert out == "" and "--asked" in err
    assert cli.main(["skill", "private", "--asked"]) == 0
    assert "Do it well." in capsys.readouterr().out


def test_two_skills_of_one_name_are_told_apart(home, capsys):
    skill(home / ".claude" / "skills" / "looks", "The owner's own of that name.", "Mine.")
    assert {"looks", "looks:looks"} <= set(listed(capsys))
    assert cli.main(["skill", "looks"]) == 0 and "Mine." in capsys.readouterr().out
    assert cli.main(["skill", "looks:looks"]) == 0 and "Do it well." in capsys.readouterr().out


def test_a_comment_in_a_header_is_no_part_of_its_value(home, capsys):
    skill(home / ".claude" / "skills" / "mine", "Mine to start.", more="disable-model-invocation: true  # by hand\n")
    assert cli.main(["skill", "mine"]) == 1


def test_what_the_command_gives_is_not_cut_a_second_time(tmp_path):
    from test_chat_codex_big_results import _big, _given, _run_hook, _saved

    done = _run_hook(tmp_path, _given(_big(), "abc skill pptx"))
    assert done.returncode == 0 and done.stdout == b"" and _saved(tmp_path) == []


def test_no_such_skill_is_said_and_a_path_is_no_name(home, capsys):
    for name in ("nothing", "../skills/plans", "computer-use"):
        assert cli.main(["skill", name]) == 1
        out, err = capsys.readouterr()
        assert out == "" and name in err


def test_the_owners_claude_settings_decide_what_is_listed(home, capsys):
    say(home, skillOverrides={"plans": "off", "shared": "user-invocable-only", "anthropic-skills:pptx": "off"})
    assert set(listed(capsys)) == {"looks", "private", "shared"}
    assert told("agy", home) == ["looks"]


@pytest.mark.parametrize("line, unasked", [("abc skill plans", True), ("abc skill", True),
                                           ("abc skill plans; rm x", False), ("abc skill plans > x", False)])
def test_the_command_alone_needs_no_question(tmp_path, line, unasked):
    assert plain(line, str(tmp_path), tmp_path) is unasked


# --- what a lead is told ---


def test_each_agent_is_told_of_the_skills_it_does_not_list_by_itself(home):
    assert told("codex", home) == ["looks", "plans", "pptx"]
    assert told("nvidia", home) == told("openrouter", home) == told("codex", home)
    assert told("agy", home) == ["looks", "pptx", "shared"]


def test_an_agent_that_does_not_reach_abc_is_told_of_no_skill(home):
    assert cli.skill_reach(SessionOptions(cwd=str(home)), "codex").skills is None


async def test_codex_is_told_after_abcs_other_lines_and_a_reopened_thread_what_it_was_told_first(home, tmp_path):
    from test_chat_codex import Session as CodexSession
    from test_chat_codex import _steps
    from test_chat_codex_resume import THREAD, _resume_steps
    from test_chat_step4_round2 import config, with_config_read

    now = skills.Shown("the list now", tmp_path / "kept")
    s = CodexSession(tmp_path, with_config_read(_steps("stream"), result=config("Mine.")))
    await s.ready(agents_note="NOTE", skills=now)
    [start] = s.params("thread/start")
    assert start["developerInstructions"] == "Mine.\n\nNOTE\n\nthe list now"
    await s.close()
    skills.Shown("the list then", tmp_path / "kept").keep(THREAD)
    (tmp_path / "again").mkdir()
    s = CodexSession(tmp_path / "again", with_config_read(_resume_steps(tmp_path / "again"), result=config("Mine.")))
    await s.ready(resume=THREAD, agents_note="NOTE", skills=now)
    [resumed] = s.params("thread/resume")
    assert resumed["developerInstructions"] == "Mine.\n\nNOTE\n\nthe list then"
    await s.close()


async def test_a_thread_that_started_with_nothing_to_tell_is_told_nothing_when_it_is_reopened(home, tmp_path):
    from test_chat_codex import Session as CodexSession
    from test_chat_codex_resume import THREAD, _resume_steps
    from test_chat_step4_round2 import config, with_config_read

    skills.Shown("", tmp_path / "kept").keep(THREAD)
    s = CodexSession(tmp_path, with_config_read(_resume_steps(tmp_path), result=config("Mine.")))
    await s.ready(resume=THREAD, agents_note="NOTE", skills=skills.Shown("the list now", tmp_path / "kept"))
    [resumed] = s.params("thread/resume")
    assert resumed["developerInstructions"] == "Mine.\n\nNOTE"
    await s.close()


def test_a_sub_agent_is_given_nothing_of_its_leads_list(home, tmp_path):
    for lead, route in (("codex", "agy"), ("claude", "claude")):
        options = cli.skill_reach(cli.lead_options(SessionOptions(cwd=str(home), model="opus",
                                                                  left_out=frozenset({"skills"}))), lead)
        assert options.skills.text
        job = job_options(options, route=route, mode="read", cwd=str(home), model="haiku", effort=None, job_id="a1",
                          settings=_settings(tmp_path))
        assert job.skills is None and "--settings" not in build_args(job)


async def test_agy_is_told_in_its_sessions_instructions(tmp_path):
    from test_chat_agy import AgySession

    s = AgySession(tmp_path, "new_session")
    await s.ready(agents_note="NOTE", share_note=False, skills=skills.Shown("the list", tmp_path / "kept"))
    [opened] = s.params("session/new")
    assert opened["_meta"]["antigravity"]["systemPrompt"]["append"] == "NOTE\n\nthe list"
    await s.close()


async def test_a_reopened_agy_session_is_told_what_it_was_told_first(tmp_path):
    from test_chat_agy import AgySession
    from test_chat_agy_sessions import NO_START, S1

    skills.Shown("the list then", tmp_path / "kept").keep(S1)
    s = AgySession(tmp_path, "resume_history")
    await s.ready(resume=S1, agents_note="NOTE", share_note=False, skills=skills.Shown("now", tmp_path / "kept"),
                  **NO_START)
    [opened] = s.params("session/load")
    assert opened["_meta"]["antigravity"]["systemPrompt"]["append"] == "NOTE\n\nthe list then"
    await s.close()


async def test_what_a_session_was_told_is_kept_by_its_id_once(make, tmp_path):  # noqa: F811
    first = skills.Shown("the list then", tmp_path / "kept")
    lead = ScriptedOrchestrator(READY)
    starter = Starter(tmp_path, codex=[lead])
    opened = starter.open

    def with_skills(*args: Any, **kwargs: Any) -> Any:
        agent = opened(*args, **kwargs)
        agent.options = dataclasses.replace(agent.options, skills=first)
        return agent

    starter.open = with_skills
    one, window = await make(starter, "codex")
    session = (await window.until(SessionReady)).session_id
    later = skills.Shown("the list now", tmp_path / "kept")
    later.keep(session)
    assert later.of(session) == "the list then" and later.of("another") == later.of(None) == "the list now"


# --- Claude Code's own list ---


def settings_of(child: Claude) -> dict[str, Any]:  # noqa: F811
    argv = child.argv()
    [given] = [argv[i + 1] for i, word in enumerate(argv) if word == "--settings"]  # of two, Claude Code reads the last
    return json.loads(given)


SERVER_OFF = {"deniedMcpServers": [{"serverName": "agent-bridge"}]}


def test_on_opus_every_description_is_cut_short_and_only_the_bridges_own_skill_is_hidden(home, child):  # noqa: F811
    say(home, model="opus")
    assert _abc("screen") == 0
    given = settings_of(child)
    assert given.pop("skillListingMaxDescChars") < 200
    assert list(given.pop("skillOverrides")) == ["bridge-routing"] and given == SERVER_OFF


def test_on_other_models_the_skills_that_do_not_fit_the_window_leave_the_list(home, child):  # noqa: F811
    say(home, model="opus", skillOverrides={"loop": "on"})
    assert _abc("screen", "--model", "haiku") == 0
    given = settings_of(child)
    hidden = given.pop("skillOverrides")
    assert given == SERVER_OFF and set(hidden.values()) == {"user-invocable-only"}  # their names can still be typed
    assert {"bridge-routing", "anthropic-skills:computer-use"} <= set(hidden) and "loop" not in hidden


def test_print_mode_keeps_the_bridge_and_the_skill_that_teaches_it(home, child):  # noqa: F811
    assert _abc("print", "--model", "haiku") == 0
    given = settings_of(child)
    assert "bridge-routing" not in given.pop("skillOverrides") and given == {}


def test_the_whole_list_is_put_back_with_the_switch(home, child):  # noqa: F811
    assert _abc("screen", "--model", "opus", "--claude-with", "skills") == 0
    assert settings_of(child) == SERVER_OFF


def test_with_the_owners_own_limit_on_descriptions_the_list_is_left_as_they_have_it(home, child):  # noqa: F811
    say(home, model="opus", skillListingMaxDescChars=700)
    assert _abc("screen") == 0
    given = settings_of(child)
    assert "skillListingMaxDescChars" not in given and list(given["skillOverrides"]) == ["bridge-routing"]


def test_a_reopened_chat_keeps_the_list_it_started_with_whatever_the_model_now(home, child, tmp_path):  # noqa: F811
    session = "0c7f9e4e-0000-4000-8000-000000000001"
    skills.Shown('{"kept": true}', tmp_path / "state" / skills.KEPT).keep(session)
    now = cli.skill_reach(cli.lead_options(SessionOptions(cwd=str(home), model="haiku", left_out=frozenset({"skills"}))),
                          "claude")
    again = build_args(dataclasses.replace(now, resume=session))
    assert again[again.index("--settings") + 1] == '{"kept": true}'
    new = build_args(now)
    assert "skillOverrides" in json.loads(new[new.index("--settings") + 1])
