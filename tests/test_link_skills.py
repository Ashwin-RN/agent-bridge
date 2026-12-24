"""`abc link-skills` (`chat/skill_links.py`): a skill of the shared folder shows up where Claude Code and agy look, on a
yes, and nothing that was there is touched. Each test has a home folder of its own."""

from __future__ import annotations

from pathlib import Path

import pytest
from test_abc_skill import home, skill  # noqa: F401 - home is a fixture
from test_chat_doctor import Runner

from agent_bridge.chat import cli, doctor, skill_links
from agent_bridge.chat.agents.plain import plain


def run(*argv: str, reply: str | None = None) -> tuple[int, str]:
    said: list[str] = []

    def ask(question: str) -> str:
        said.append(question)
        return reply or ""

    code = skill_links.main(argv, ask=ask, tty=reply is not None, out=said.append)
    return code, "\n".join(said)


def text(folder: Path) -> str:
    return (folder / "SKILL.md").read_text(encoding="utf-8")


def test_a_yes_links_a_shared_skill_where_claude_code_and_agy_look(home):  # noqa: F811
    claude, agy = home / ".claude" / "skills" / "shared", home / ".gemini" / "config" / "skills" / "shared"
    code, said = run(reply="y")
    assert code == 0 and str(claude) in said and str(agy) in said
    (home / ".agents" / "skills" / "shared" / "SKILL.md").write_text("changed later", encoding="utf-8")
    assert text(claude) == text(agy) == "changed later"  # links, not copies
    assert run(reply="y")[1].startswith("Every skill")


@pytest.mark.parametrize("reply", ["", "n", None])
def test_without_a_yes_nothing_is_linked(home, reply):  # noqa: F811
    code, said = run(reply=reply)
    assert code == 1 and "Nothing was linked" in said and ("Add them?" in said) == (reply is not None)
    assert not (home / ".claude" / "skills" / "shared").exists()


def test_a_skill_of_the_same_name_stays_as_it_is_and_the_rest_is_linked(home):  # noqa: F811
    mine = home / ".claude" / "skills" / "shared"
    skill(mine, "The owner's own of that name.", "Mine.")
    before = text(mine)
    code, said = run("--yes")
    assert code == 0 and "Left as it is: Claude Code has something else named shared" in said
    assert text(mine) == before
    assert (home / ".gemini" / "config" / "skills" / "shared" / "SKILL.md").is_file()


def test_a_link_that_leads_nowhere_is_left_and_said(home):  # noqa: F811
    gone, link = home / "gone", home / ".claude" / "skills" / "shared"
    skill(gone, "Soon away.")
    skill_links.make(skill_links.Link("Claude Code", link, gone))
    (gone / "SKILL.md").unlink()
    gone.rmdir()
    assert "Left as it is: Claude Code" in run("--yes")[1]
    assert not link.exists()


def test_a_shared_skill_that_is_itself_a_link_into_claude_codes_folder_is_not_linked_back(home):  # noqa: F811
    real = home / ".claude" / "skills" / "plans"
    skill_links.make(skill_links.Link("", home / ".agents" / "skills" / "plans", real))
    missing, taken = skill_links.look({"CLAUDE_CONFIG_DIR": str(home / ".claude")})
    assert [(one.agent, one.link.name) for one in missing] == [("Claude Code", "shared"), ("agy", "shared")]
    assert [(one.agent, one.link.name) for one in taken] == [("agy", "plans")]  # agy has a copy of its own


def test_an_agent_without_a_folder_on_this_pc_gets_none(home):  # noqa: F811
    skill(home / ".agents" / "skills" / "new", "A new one.")
    (home / ".gemini").rename(home / "away")
    assert run("--yes")[0] == 0
    assert (home / ".claude" / "skills" / "new" / "SKILL.md").is_file() and not (home / ".gemini").exists()


def test_an_agent_that_runs_it_has_to_ask_first(tmp_path):
    assert plain("abc skill shared", str(tmp_path), tmp_path)
    assert not plain("abc link-skills", str(tmp_path), tmp_path)
    assert not plain("abc link-skills --yes", str(tmp_path), tmp_path)


def test_the_command_is_reached_and_doctor_tells_of_it_only_while_links_are_missing(home, capsys):  # noqa: F811
    def told() -> bool:
        said: list[str] = []
        doctor.run([], env={"AGENT_BRIDGE_STATE_DIR": str(home / "state")}, home=home, runner=Runner(), resolvers={},
                   path_lookup=lambda name: None, lookup_all=lambda name: [], out=said.append)
        return any("shared. To link them: abc link-skills" in line for line in said)

    assert told()
    assert cli.main(["link-skills", "--yes"]) == 0
    assert "2 linked" in capsys.readouterr().out
    assert not told()
    assert cli.main(["link-skills", "--force"]) == 2
