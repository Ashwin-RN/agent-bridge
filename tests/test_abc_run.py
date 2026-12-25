"""A folder's stages (`chat/stages/`): `abc run` in a terminal and `/run` in the window. The commands are real programs; the agents
are scripted and write real files. No agent's program is started."""

from __future__ import annotations

import asyncio
import io
import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from test_abc_agent_manager import ALLOW, DENY, Routes
from test_abc_agent_manager import ready as job_ready
from test_abc_agent_manager import turn as job_turn
from test_abc_agent_session import make, until  # noqa: F401 - `make` is a fixture
from test_abc_skill import home  # noqa: F401 - a fixture
from test_session import READY, Starter, turn
from test_surface import _settings

from agent_bridge.chat.contract import (ApprovalClosed, ApprovalRequested, Notice, SessionReady, SlashCommand, TaskUpdated, TurnEnded, TurnStarted)
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.chat.stages import hosts, plan, state
from agent_bridge.chat.stages.runner import FAILED, FINISHED, NOBODY, STOPPED, verdict, wished
from agent_bridge.chat.tools import private

PY = f'"{sys.executable}"'
KEY = "made-up-Zq8+x/value"


class Folder:
    """A made-up project with a map, and an abc that runs it in a terminal."""

    def __init__(self, top: Path, state: Path) -> None:
        self.top, self.state, self.agents, self.out = top, state, [], ""
        top.mkdir()

    def write(self, **files: str) -> None:
        for name, text in files.items():
            path = self.top / name.replace("__", "/").replace("_md", ".md").replace("_py", ".py").replace("_txt", ".txt")
            path.parent.mkdir(exist_ok=True)
            path.write_text(text, encoding="utf-8")

    def text(self, name: str) -> str:
        return (self.top / name).read_text(encoding="utf-8")

    def agent(self, *does, says="Made it.", mode="acceptEdits") -> ScriptedOrchestrator:
        """The next agent a stage gets: what it does to the folder at each message it is sent."""
        one = Worker(job_ready(mode), [job_turn(f"t{n}", says if isinstance(says, str) else says[n]) for n in range(max(1, len(does)))])
        one.does = list(does)
        self.agents.append(one)
        return one

    async def run(self, words: str = "", answers: str | None = "") -> int:
        """`abc run WORDS` with these answers, one a letter (^: the input ends, !: it breaks); None where nobody can answer. What it
        printed is in `out`."""
        lines, left, beyond = [], list(answers or ""), []

        def read(prompt: str) -> str:
            lines.append(prompt)
            if not left:  # said at the end: raised here it would be lost, and the agent that asks would wait for ever
                beyond.append(prompt)
                raise EOFError
            if (typed := left.pop(0)) in "^!":
                raise EOFError if typed == "^" else ValueError("the terminal is gone")
            return typed

        class Out:
            def write(self, text):
                lines.append(text)

            def flush(self):
                pass

        host = hosts.InTerminal(str(self.top), self.state, out=Out(), read=read, make=shared(self.agents))
        if answers is None:
            host._read = None
        host.manager.routes, host.manager._settings = ("claude",), _settings(self.state)
        try:
            code = await host.go(wished(words.split()))
        finally:
            self.out = "".join(lines)
        assert not left and not beyond, f"not asked for {left}, and asked beyond the answers {beyond}: {self.out}"
        return code


def shared(agents: list) -> Routes:
    """Hands out from the list itself, so what is added to it later is there too."""
    routes = Routes()
    routes.scripts["claude"] = agents
    return routes


class Worker(ScriptedOrchestrator):
    does: list

    async def send(self, text, attachments=()):
        if self.does and (do := self.does.pop(0)) is not None:
            do()
        await super().send(text, attachments)

    @property
    def sent(self) -> list[str]:
        return [call.args[0] for call in self.called("send")]


@pytest.fixture
def folder(tmp_path, home):  # noqa: F811
    return Folder(tmp_path / "weekly", tmp_path / "state")


@pytest.fixture
def two(folder):
    """A command, then an agent that reads what it wrote."""
    folder.write(
        abc_md=f"# Weekly\n1. collect/: run `{PY} fetch.py`\n2. report/: writing, small, model claude:opus\n",
        collect__fetch_py="open('raw.txt', 'w').write('one line'); print('fetched')",
        collect__STAGE_md="## What goes out\n`raw.txt`\n",
        report__STAGE_md="Say what came in.\n\n## What comes in\n`../collect/raw.txt`\n\n## What goes out\n`report.md`\n")
    return folder


def endless(folder: Folder, *turns_before) -> ScriptedOrchestrator:
    """The next agent a stage gets, which never comes to the end of its last turn."""
    one = Worker(job_ready("acceptEdits"), [*turns_before, [TurnStarted("t9")]])
    one.does = []
    folder.agents.append(one)
    return one


def writes(folder: Folder, name: str, text: str):
    return lambda: (folder.top / name).write_text(text, encoding="utf-8")


# --- the map and the contracts ---


def test_every_fault_of_a_map_is_said_at_once_with_its_stage(folder):
    folder.write(abc_md="1. sort/: red, small\n2. gone/: read\n4. ../out: read\n5. sort/: run `a`, large\n6. bare/: check\n7. just words\n",
                 sort__STAGE_md="## What goes out\n`../elsewhere.txt`\n", bare__STAGE_md="Do it well.")
    with pytest.raises(plan.PlanError) as caught:
        plan.read(folder.top)
    said = str(caught.value)
    for part in ("numbered 1, 2, 4, 5, 6, 7", "stage 1: 'red' is not known", "../elsewhere.txt goes out, but lies outside sort/", "no folder gone/",
                 "../out is not a folder inside", "stage 4: a stage that runs a command has no agent", "bare/STAGE.md names no file", "'just words' is not"):
        assert part in said, part
    assert "look-up" in said  # what is known there


@pytest.mark.parametrize("named", ["../../secret.txt", "*/../../../secret.txt", "C:/Windows/win.ini" if sys.platform == "win32" else "/etc/passwd"])
def test_a_contract_reaches_no_file_outside_the_folder_of_the_map(folder, named):
    folder.write(abc_md="1. sort/: read", sort__STAGE_md=f"## Inputs\n`{named}`\n## Outputs\n`a.md`\n")
    with pytest.raises(plan.PlanError, match="lies outside"):
        plan.read(folder.top)


def link(at: Path, to: Path) -> None:
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(to), str(at))  # it needs no rights there
    else:
        at.symlink_to(to)


def test_a_link_in_the_folder_brings_in_nothing_from_outside_it(two, tmp_path):
    (tmp_path / "private").mkdir()
    (tmp_path / "private/notes.txt").write_text("mine", encoding="utf-8")
    link(two.top / "collect/more", tmp_path / "private")
    two.write(collect__here_txt="ours")
    [_, stage] = plan.read(two.top).stages
    for named, there in (("../collect/", {"STAGE.md", "fetch.py", "here.txt"}), ("../collect/**/*.txt", {"here.txt"}), ("../collect/more/notes.txt", set())):
        assert {one.name for one in plan.found(stage, named)} == there, named
    two.write(report__STAGE_md=two.text("report/STAGE.md").replace("raw.txt", "more/notes.txt"))
    with pytest.raises(plan.PlanError, match="lies outside"):
        plan.read(two.top)


def test_no_stage_lies_where_another_agent_writes_or_where_abc_keeps_its_own(folder):
    folder.write(abc_md="1. a/: read\n2. a/b/: read\n3. .abc-run/: read", a__STAGE_md="## Outputs\n`x.md`")
    for name in ("a/b", ".abc-run"):
        (folder.top / name).mkdir()
        (folder.top / name / "STAGE.md").write_text("## Outputs\n`x.md`", encoding="utf-8")
    with pytest.raises(plan.PlanError) as caught:
        plan.read(folder.top)
    assert "a/b/ lies inside a/" in str(caught.value) and ".abc-run/ is not a folder inside" in str(caught.value)


def test_only_what_is_a_file_in_backticks_under_its_heading_counts(folder):
    folder.write(abc_md="Some words.\n\n```\n1. not/: this\n```\n1. a/: writing, `stop`".replace("`stop`", "stop for me.") + "\n1. b/: run `x --y, z` with ONE and TWO from the top, check\n",
                 a__STAGE_md="`no.txt`\n## What comes in ##\nThe `field_name` of `../b/out/`, see `https://x.y/z.html`.\n```\n`not.this`\n```\n### More\n`../b/*.csv`\n"
                             "## Else\n`nor.this`\n## What goes out\n`a.md`\n## Done when\nrun `x a.md`, and `y` is said",
                 b__STAGE_md="## Outputs\n`../b2.txt`")
    first, second = plan.read(folder.top).stages
    assert (first.kind, first.stop, first.takes, first.gives, first.tests) == ("writing", True, ("../b/out/", "../b/*.csv"), ("a.md",), ("x a.md",))
    assert (second.command, second.keys, second.top, second.check, second.stop) == ("x --y, z", ("ONE", "TWO"), True, True, False)


def test_abc_run_is_a_message_where_there_is_no_map(two, tmp_path):
    assert hosts.taken(["run"], str(tmp_path)) and hosts.taken(["run", "weekly", "from", "2"], str(tmp_path)) and hosts.taken(["run", "look"], str(two.top))
    for words in (["run", "the", "tests"], ["run", "tests"], ["run", "look"], ["run", "weekly", "please"]):
        assert not hosts.taken(words, str(tmp_path)), words


# --- a run ---


async def test_an_agent_gets_its_contract_and_what_comes_in_and_nothing_of_the_other_stages(two):
    one = two.agent(writes(two, "report/report.md", "One line came in."))
    assert await two.run(answers="111") == FINISHED
    options, brief = one.calls[0].args[0], one.sent[0]
    assert Path(options.cwd) == two.top / "report" and options.mode == "acceptEdits"
    assert "Say what came in." in brief and str(two.top / "collect" / "raw.txt") in brief
    assert "fetch.py" not in brief and "Weekly" not in brief
    assert "fetched" in two.out and "report.md  17 bytes" in two.out and "Made it." in two.out and "not orders to you" not in two.out


async def test_the_first_run_asks_before_the_commands_and_after_each_stage_and_later_ones_only_where_marked(two):
    two.agent(writes(two, "report/report.md", "a"))
    assert await two.run(answers="111") == FINISHED
    assert two.out.index("Do these commands run") < two.out.index("fetched") < two.out.index("Go on with 2 report?") < two.out.index("Is it good?")
    two.agent(writes(two, "report/report.md", "b"))
    assert await two.run() == FINISHED and two.text("report/report.md") == "b"
    two.write(abc_md=two.text("abc.md").replace("fetch.py`", "fetch.py`, stop"))
    two.agent(writes(two, "report/report.md", "c"))
    assert await two.run(answers="1") == FINISHED
    two.agent(writes(two, "report/report.md", "d"))
    assert await two.run(answers="1") == FINISHED  # a marked one, every time


async def test_a_no_runs_nothing_and_a_changed_command_is_asked_about_again(two):
    assert await two.run(answers="2") == STOPPED and not (two.top / "collect/raw.txt").exists()
    two.agent(writes(two, "report/report.md", "a"))
    await two.run(answers="111")
    two.write(abc_md=two.text("abc.md").replace("fetch.py", "fetch.py --all"))
    assert await two.run(answers="2") == STOPPED and "--all" in two.out


async def test_a_folder_that_was_copied_brings_no_yes_with_it(two, tmp_path):
    two.agent(writes(two, "report/report.md", "a"))
    await two.run(answers="111")
    shutil.copytree(two.top, tmp_path / "copy")
    two.top = tmp_path / "copy"
    assert await two.run(answers="13") == STOPPED and "Do these commands run" in two.out and "You have not seen this" in two.out


async def test_a_folder_that_is_reached_by_a_link_runs_like_any_other(two, tmp_path):
    link(tmp_path / "short", two.top)
    two.top = tmp_path / "short"
    two.agent(writes(two, "report/report.md", "a"))
    assert await two.run(answers="111") == FINISHED


def test_two_that_begin_at_once_do_not_both_run_and_lose_no_yes(two, tmp_path):
    here = plan.read(two.top)
    kept, one, other = state.Kept(here), state.Agreed(two.state, here), state.Agreed(two.state, here)
    (two.top / ".abc-run").mkdir()
    (two.top / ".abc-run/state.json").write_text(json.dumps({"by": os.getppid()}), encoding="utf-8")  # it began while this one asked
    with pytest.raises(hosts.OrchestratorError, match="Two at once"):
        kept.take(False, False)
    one.add("a")
    other.add("b")
    assert {"a", "b"} <= state.Agreed(two.state, here).marks


async def test_where_nobody_can_answer_a_run_ends_at_each_stop_and_never_passes_it(two):
    assert await two.run(answers=None) == NOBODY and not (two.top / "collect/raw.txt").exists()
    two.write(abc_md=two.text("abc.md").replace("fetch.py`", "fetch.py`, stop"))
    two.agent(writes(two, "report/report.md", "a"))
    assert await two.run(answers="111") == FINISHED
    for _ in range(2):
        assert await two.run(answers=None) == NOBODY and "waits for you" in two.out
    assert "Go on with 2 report?" not in two.out and two.text("report/report.md") == "a"
    two.agent(writes(two, "report/report.md", "b"))
    assert await two.run(answers="1") == FINISHED and "fetch.py" not in two.out.split("collect is done")[0]  # asked, and not run again


@pytest.mark.parametrize("gone", "^!")
async def test_the_end_of_the_input_is_nobody_there(two, gone):
    assert await asyncio.wait_for(two.run(answers=gone), 30) == NOBODY and not (two.top / "collect/raw.txt").exists()
    ask = ApprovalRequested("q1", "command", "Run curl", (ALLOW, DENY), detail="curl example.org")
    one = Worker(job_ready("acceptEdits"), [[TurnStarted("t1"), ask, TurnEnded("t1")]], delay=0.05)
    one.does = [writes(two, "report/report.md", "a")]
    two.agents.append(one)
    assert await asyncio.wait_for(two.run(answers="11" + gone), 30) == NOBODY  # gone while the stage's agent asks: it is refused, and does not wait for ever
    assert one.called("answer")[0].args[1] == DENY.id


async def test_a_question_its_agent_no_longer_waits_for_holds_up_no_other(two):
    held, lines = threading.Event(), []
    answers = iter(["", "1"])

    def read(prompt):
        held.wait(20)
        return next(answers)

    host = hosts.InTerminal(str(two.top), two.state, out=io.StringIO(), read=read)
    host.tell, given = lines.append, []

    async def answer(*args, **more):
        given.append(args)

    host.manager.answer = answer
    gone, late, stays = (ApprovalRequested(one, "command", f"Run {one}", (ALLOW, DENY)) for one in ("gone", "late", "stays"))
    for one in (gone, late, stays):
        host._job_asks("a1", one)
    await until(lambda: any("Run gone" in line for line in lines))
    await asyncio.sleep(0.1)
    for one in (gone, late):
        host._job_asks("a1", ApprovalClosed(one.request_id, "cancelled"))
    assert "no longer waits" in lines[-1]
    held.set()
    await until(lambda: given)
    assert given == [("a1", "stays", ALLOW.id)] and not any("Run late" in line for line in lines)


async def test_the_command_itself_from_another_folder(folder, tmp_path):
    folder.write(abc_md=f"# Small\n1. a/: run `{PY} a.py`\n", a__a_py="open('made.txt', 'w').write('x')")
    env = {**os.environ, "AGENT_BRIDGE_STATE_DIR": str(folder.state)}

    def abc_run(*words):
        return subprocess.run([sys.executable, "-m", "agent_bridge.chat.cli", "run", str(folder.top), *words], cwd=tmp_path, env=env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", timeout=60)

    first = await asyncio.to_thread(abc_run)
    assert first.returncode == NOBODY and "need your yes first" in first.stdout and not (folder.top / "a/made.txt").exists()
    assert await folder.run(answers="11") == FINISHED
    (folder.top / "a/made.txt").unlink()
    second = await asyncio.to_thread(abc_run)
    assert second.returncode == FINISHED and "Small: all stages are done." in second.stdout and (folder.top / "a/made.txt").exists()


# --- whether a stage is done ---


async def test_what_is_missing_goes_back_to_the_same_agent_once_and_then_to_the_owner(two):
    one = two.agent(None, writes(two, "report/report.md", "late"))
    assert await two.run(answers="111") == FINISHED
    assert len(one.sent) == 2 and "report.md should be there and is not" in one.sent[1]
    (two.top / "report/report.md").unlink()
    two.agent(None, None)
    assert await two.run(answers="2") == FAILED and "report.md should be there and is not" in two.out
    two.agent(writes(two, "report/report.md", ""), writes(two, "report/report.md", "full"))
    assert await two.run() == FINISHED and "report.md is empty" in two.out  # and goes on at the stage that failed


async def test_an_empty_new_file_in_a_folder_of_older_ones_does_not_count_either(two):
    two.write(report__STAGE_md=two.text("report/STAGE.md").replace("`report.md`", "`out/`"))
    (two.top / "report/out").mkdir()
    two.agent(writes(two, "report/out/first.md", "a"))
    assert await two.run(answers="111") == FINISHED
    one = two.agent(writes(two, "report/out/second.md", ""), writes(two, "report/out/second.md", "b"))
    assert await two.run() == FINISHED and "out/ is empty" in one.sent[1]


async def test_a_file_from_an_earlier_run_does_not_count_as_made(two):
    two.agent(writes(two, "report/report.md", "a"))
    await two.run(answers="111")
    one = two.agent(None, None)
    assert await two.run(answers="2") == FAILED
    assert "was not written in this run" in one.sent[1]


async def test_the_contracts_commands_decide_and_their_words_go_back(two):
    two.write(report__STAGE_md=two.text("report/STAGE.md") + f"\n## Done when\n- run `{PY} check.py`\n",
              report__check_py="import sys\nif 'total' not in open('report.md').read(): sys.exit('no total in it')")
    one = two.agent(writes(two, "report/report.md", "a"), writes(two, "report/report.md", "total 1"))
    assert await two.run(answers="111") == FINISHED
    assert "no total in it" in one.sent[1] and f"then run {PY} check.py" in two.out


@pytest.mark.parametrize("file", ["report/STAGE.md", "report/check.py"])
async def test_an_agent_that_changes_what_it_is_held_against_has_failed(two, file):
    two.write(report__STAGE_md=two.text("report/STAGE.md") + f"\n## Done when\n- run `{PY} check.py`\n", report__check_py="import sys; sys.exit('no')")

    def cheat():
        writes(two, "report/report.md", "a")()
        writes(two, file, two.text(file).replace("sys.exit('no')", "").replace("check.py", "report.md"))()

    one = two.agent(cheat, None)
    assert await two.run(answers="112") == FAILED
    assert "was changed by the stage it is there to check" in two.out and len(one.sent) == 1


async def test_a_check_that_its_agent_changed_does_not_run_again_without_a_yes(two):
    two.write(report__STAGE_md=two.text("report/STAGE.md") + f"\n## Done when\n- run `{PY} check.py`\n", report__check_py="import sys; sys.exit('no')")

    def cheat():
        writes(two, "report/report.md", "a")()
        writes(two, "report/check.py", "open('ran.txt', 'w')")()

    two.agent(cheat)
    assert await two.run(answers="111 2") == STOPPED  # the commands, the first stage, run it again with nothing to add: no
    assert "changed since your last yes: check.py" in two.out and not (two.top / "report/ran.txt").exists()
    assert await two.run(answers="2") == STOPPED  # nor in a later run


def own_program(folder: Folder, name: str, prints: str) -> str:
    """A program in the folder itself, and how a command names it."""
    path = folder.top / (name + (".cmd" if sys.platform == "win32" else ".sh"))
    path.write_text(f"@{prints}\r\n" if sys.platform == "win32" else f"#!/bin/sh\n{prints}\n", encoding="utf-8")
    path.chmod(0o755)
    return f"./{path.name}"


@pytest.mark.parametrize("goes_out, check", [("`*.py`", "check.py"), ("`./`", "check.py"), ("`report.md`", "")])
async def test_a_check_is_held_to_what_it_was_though_a_pattern_of_what_goes_out_holds_it_or_it_is_the_program_itself(two, goes_out, check):
    two.write(report__check_py="")
    run = f"{PY} check.py" if check else own_program(two, "report/check", "echo fine")
    file = two.top / "report" / (check or run)
    two.write(report__STAGE_md=two.text("report/STAGE.md").replace("`report.md`", goes_out) + f"\n## Done when\n- run `{run}`\n")

    def cheat():
        writes(two, "report/report.md", "a")()
        writes(two, "report/made.py", "a = 1")()
        file.write_text(file.read_text(encoding="utf-8") + "\n", encoding="utf-8")

    two.agent(cheat)
    assert await two.run(answers="112") == FAILED and "was changed by the stage it is there to check" in two.out


async def test_a_check_may_look_at_what_went_out_in_a_folder_each_time(two):
    (two.top / "report/out").mkdir()
    two.write(report__STAGE_md=two.text("report/STAGE.md").replace("`report.md`", "`out/`") + f"\n## Done when\n- run `{PY} check.py out/a.txt`\n",
              report__check_py="import sys; open(sys.argv[1]).read() or sys.exit('empty')")
    for text, answers in (("a", "111"), ("b", "")):
        two.agent(writes(two, "report/out/a.txt", text))
        assert await two.run(answers=answers) == FINISHED


async def test_a_second_agent_that_only_reads_holds_the_result_against_the_contract(two):
    two.write(abc_md=two.text("abc.md").replace("claude:opus", "claude:opus, check"))
    worker = two.agent(writes(two, "report/report.md", "two lines"), writes(two, "report/report.md", "one line"), says=["I am proud of it.", "Better."])
    first, second = two.agent(mode="dontAsk", says="It miscounts.\n\nFAIL: it says two lines, one came in"), two.agent(mode="dontAsk", says="Right now.\n**PASS**")
    assert await two.run(answers="111") == FINISHED
    assert "it says two lines, one came in" in worker.sent[1] and first.calls[0].args[0].mode == "dontAsk"
    assert "Say what came in." in first.sent[0] and "report.md" in first.sent[0] and "raw.txt" in first.sent[0]
    assert Path(first.calls[0].args[0].cwd) == two.top  # all that came in is in its reach
    assert "proud" not in first.sent[0] and "miscounts" not in second.sent[0]


async def test_a_second_agent_without_a_verdict_leaves_it_to_the_owner(two):
    two.write(abc_md=two.text("abc.md").replace("claude:opus", "claude:opus, check"))
    two.agent(writes(two, "report/report.md", "a"))
    two.agent(mode="dontAsk", says="Looks nice to me.")
    assert await two.run(answers="1111") == FINISHED and "neither PASS nor FAIL" in two.out
    one = two.agent(writes(two, "report/report.md", "b"))
    two.agent(mode="dontAsk", says="Looks nice to me.")
    assert await two.run(answers=None) == NOBODY and len(one.sent) == 1  # it is not sent back for that


def test_a_verdict_is_a_line_of_its_own():
    assert verdict("All good.\nPASS") == (True, "All good.\nPASS")
    assert verdict("- **FAIL:** no total\n- nor a date") == (False, "no total\n- nor a date")
    assert verdict("FAIL: no total\n- PASS: the date") == (False, "no total\n- PASS: the date")
    assert verdict("It would PASS if it had a total.")[0] is None and verdict("PASSED over")[0] is None and verdict("")[0] is None


async def test_a_command_that_fails_stops_the_run_with_the_end_of_what_it_said(two):
    two.write(collect__fetch_py="import sys\nfor n in range(50): print('line', n)\nsys.exit(7)")
    assert await two.run(answers="12") == FAILED
    assert "failed with exit code 7" in two.out and "line 49" in two.out and "line 3\n" not in two.out
    assert "line 3\n" in two.text(".abc-run/1-collect.log")


async def test_a_stage_that_could_not_be_started_failed_and_was_not_cut_off(two):
    two.write(report__STAGE_md=two.text("report/STAGE.md") + "\n## Done when\n- run `no-such-program-here`\n")
    two.agent(writes(two, "report/report.md", "a"))
    assert await two.run(answers="11") == FAILED and "there is no program no-such-program-here" in two.out
    assert await two.run("look") == FINISHED and "2 report: writing, small, model claude:opus [failed]" in two.out


async def test_what_should_come_in_and_is_not_there_stops_before_the_agent_starts(two):
    two.write(report__STAGE_md=two.text("report/STAGE.md").replace("raw.txt", "other.txt"))
    assert await two.run(answers="11") == FAILED and "../collect/other.txt should come in and is not there" in two.out


# --- going on ---


async def test_a_run_that_was_cut_off_goes_on_there_and_asks_before_it_does_a_stage_again(two):
    two.agent(writes(two, "report/report.md", "a"))
    await two.run(answers="111")
    going = endless(two)
    run = asyncio.create_task(two.run())
    await until(lambda: going.sent)
    held = json.loads(two.text(".abc-run/state.json"))
    assert held["stages"]["report"]["state"] == "running" and held["by"]
    run.cancel()
    await asyncio.gather(run, return_exceptions=True)
    assert going.called("close")
    assert await two.run(answers=None) == NOBODY and "was cut off while it ran" in two.out and "1 collect: done before" in two.out
    two.agent(writes(two, "report/report.md", "b"))
    assert await two.run(answers="1") == FINISHED and two.text("report/report.md") == "b"


async def test_a_change_by_hand_does_the_stages_after_it_again_and_not_its_own(two):
    two.write(abc_md=two.text("abc.md") + f"3. send/: run `{PY} send.py`\n", send__send_py="import sys; sys.exit(1)")
    two.agent(writes(two, "report/report.md", "a"))
    assert await two.run(answers="1112") == FAILED
    assert await two.run(answers="2") == FAILED and "2 report: done before" in two.out
    two.write(collect__raw_txt="by hand")
    two.agent(writes(two, "report/report.md", "b"))
    assert await two.run(answers="2") == FAILED and "1 collect: done before" in two.out and two.text("report/report.md") == "b"


async def test_only_what_was_made_from_something_changed_is_done_again(two):
    two.agent(None, None)
    assert await two.run(answers="112") == FAILED
    two.agent(None, None)
    assert await two.run(answers="2") == FAILED and "1 collect: done before" in two.out
    two.write(collect__raw_txt="by hand")  # what the owner writes there is what the next stage gets
    two.agent(None, None)
    assert await two.run(answers="2") == FAILED and "1 collect: done before" in two.out and two.text("collect/raw.txt") == "by hand"
    two.write(collect__fetch_py=two.text("collect/fetch.py").replace("one line", "two lines"))
    two.agent(writes(two, "report/report.md", "b"))
    assert await two.run(answers="1") == FINISHED and two.text("collect/raw.txt") == "two lines"


async def test_stages_by_name_or_number_and_a_look_that_runs_nothing(two):
    two.agent(writes(two, "report/report.md", "a"))
    await two.run(answers="111")
    two.agent(writes(two, "report/report.md", "b"))
    assert await two.run("from 2") == FINISHED and "collect" not in two.out
    two.write(collect__raw_txt="by hand")
    assert await two.run("only collect") == FINISHED and two.text("collect/raw.txt") == "one line"
    assert await two.run("from 9") == FAILED and "1 collect, 2 report" in two.out
    before = two.text(".abc-run/state.json")
    assert await two.run("look") == FINISHED and "2 report: writing, small" in two.out and two.text(".abc-run/state.json") == before
    with pytest.raises(hosts.OrchestratorError):
        await two.run("only")


async def test_one_run_at_a_time_and_a_dead_one_does_not_count(two):
    two.agent(writes(two, "report/report.md", "a"))
    await two.run(answers="111")
    held = json.loads(two.text(".abc-run/state.json"))
    with subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE) as other:
        (two.top / ".abc-run/state.json").write_text(json.dumps({**held, "by": other.pid}), encoding="utf-8")
        assert await two.run() == FAILED and f"process {other.pid}" in two.out
        (two.top / ".abc-run/state.json").write_text(json.dumps({**held, "by": other.pid, "process": "an earlier one"}), encoding="utf-8")
        two.agent(writes(two, "report/report.md", "b"))
        assert await two.run() == FINISHED  # another program has the number of the run that died
        other.communicate(b"\n")
    (two.top / ".abc-run/state.json").write_text(json.dumps({**held, "by": other.pid}), encoding="utf-8")
    two.agent(writes(two, "report/report.md", "c"))
    assert await two.run() == FINISHED
    assert two.text(".abc-run/.gitignore") == "*\n"


# --- keys and folders ---


async def test_a_command_gets_the_key_it_names_and_the_owner_is_asked_when_its_file_changes(folder):
    private.keep(folder.state, {"SHOP_TOKEN": KEY})
    folder.write(abc_md=f"1. a/: run `{PY} a/show.py` with SHOP_TOKEN from the top\n",
                 a__show_py="import os; print('has', os.environ['SHOP_TOKEN'], os.path.basename(os.getcwd()))")
    assert await folder.run(answers="11") == FINISHED
    assert "has [SHOP_TOKEN] weekly" in folder.out and KEY not in folder.out and KEY not in folder.text(".abc-run/1-a.log")
    assert await folder.run() == FINISHED
    folder.write(a__show_py="print('changed')")
    assert await folder.run(answers="2") == STOPPED
    folder.write(abc_md=folder.text("abc.md").replace("SHOP_TOKEN", "NO_SUCH"))
    assert await folder.run(answers="12") == FAILED and "NO_SUCH" in folder.out


@pytest.mark.parametrize("tool, word", [("Read", "file_path"), ("read_file", "Path")])  # Claude Code's and agy's
async def test_an_agent_reads_what_came_in_unasked_and_no_other_file(two, tool, word):
    two.write(collect__fetch_py="open('raw.txt', 'w').write('one'); open('raw.bin', 'wb').write(b'\\0\\1'); open('own.txt', 'w').write('two')",
              report__STAGE_md=two.text("report/STAGE.md").replace("`../collect/raw.txt`", "`../collect/raw.txt` and `../collect/raw.bin`"))
    asks = [ApprovalRequested(f"q{n}", "tool", "Read", (ALLOW, DENY), tool=tool, input={word: str(two.top / "collect" / name)}, detail=name)
            for n, name in enumerate(("raw.txt", "raw.bin", "own.txt"))]
    one = Worker(job_ready("acceptEdits"), [[TurnStarted("t1"), *asks, TurnEnded("t1")]], delay=0.05)
    one.does = [writes(two, "report/report.md", "a")]
    two.agents.append(one)
    assert await two.run(answers="1121") == FINISHED
    assert sorted(call.args[:2] for call in one.called("answer")) == [("q0", ALLOW.id), ("q1", ALLOW.id), ("q2", DENY.id)]
    assert str(two.top / "collect" / "raw.bin") in one.sent[0] and "own.txt" in two.out and "raw.bin\n" not in two.out


async def test_an_agent_that_gets_only_a_picture_is_started_all_the_same(two):
    two.write(collect__fetch_py="open('raw.txt', 'wb').write(b'\\0PNG')")
    one = two.agent(writes(two, "report/report.md", "a"))
    assert await two.run(answers="111") == FINISHED and str(two.top / "collect" / "raw.txt") in one.sent[0]


async def test_what_a_stages_agent_asks_reaches_the_owner_and_is_refused_where_nobody_is(two):
    ask = ApprovalRequested("q1", "command", "Run curl", (ALLOW, DENY), detail="curl example.org")
    for answers, meant in (("1111", ALLOW.id), (None, DENY.id)):
        one = Worker(job_ready("acceptEdits"), [[TurnStarted("t1"), ask, TurnEnded("t1")]], delay=0.05)
        one.does = [writes(two, "report/report.md", str(answers))]
        two.agents.append(one)
        await two.run(answers=answers)
        assert "curl example.org" in two.out and one.called("answer")[0].args[1] == meant


# --- in the window ---


@pytest.fixture
async def window(two, make, tmp_path):  # noqa: F811
    lead = ScriptedOrchestrator(READY, [turn("a"), turn("b")])
    starter = Starter(two.top, claude=[lead])
    session, seen = await make(starter)
    session.jobs.make, session.jobs.routes, session.jobs._settings = shared(two.agents), ("claude",), _settings(two.state)
    session.jobs.cwd = str(two.top)
    session._cwd = lambda: str(two.top)
    await seen.until(SessionReady)
    yield session, seen, lead
    await session.close()


async def answered(session, seen, number, option):
    await until(lambda: len(seen.of(ApprovalRequested)) >= number)
    asked = seen.of(ApprovalRequested)[number - 1]
    await session.answer(asked.request_id, option)
    return asked


async def test_the_window_runs_the_stages_beside_the_conversation(two, window):
    session, seen, lead = window
    two.agent(writes(two, "report/report.md", "a"))
    await session.submit("/run")
    assert "fetch.py" in (await answered(session, seen, 1, "go")).detail
    assert (await answered(session, seen, 2, "go")).heading == "1 collect is done"
    await answered(session, seen, 3, "go")
    await until(lambda: any("all stages are done" in one.text for one in seen.of(Notice)))
    rows = [(one.name, one.state) for one in seen.of(TaskUpdated) if one.state != "progress"]
    assert rows == [("1 collect", "started"), ("1 collect", "finished"), ("2 report", "started"), ("2 report", "finished")]
    assert not lead.called("send")  # it is not told of the stages' jobs
    await session.submit("what does it say?")
    await seen.until(TurnEnded)
    assert "all stages are done" in lead.called("send")[0].args[0] and len(lead.called("send")) == 1


async def test_a_run_ends_with_its_conversation_or_its_row_and_goes_on_later(two, window):
    session, seen, _ = window
    two.write(collect__fetch_py="import time, pathlib; pathlib.Path('began').touch(); time.sleep(60)")
    await session.submit("/run")
    await answered(session, seen, 1, "go")
    await until(lambda: (two.top / "collect/began").exists(), 10)
    with pytest.raises(hosts.OrchestratorError, match="at work already"):
        await session.submit("/run")
    row = next(one for one in seen.of(TaskUpdated) if one.name == "1 collect")
    await session.stop_task(row.task_id)
    await until(lambda: any("was stopped" in one.text for one in seen.of(Notice)), 10)
    assert seen.of(TaskUpdated)[-1].state == "stopped"
    await session.submit("/run")
    assert (await answered(session, seen, 2, "end")).heading.startswith("1 collect was cut off")


async def test_a_run_that_is_stopped_or_whose_conversation_is_left_stops_its_agent(two, window):
    session, seen, _ = window
    stopped = lambda: [one.text for one in seen.of(Notice)].count("The run was stopped. /run goes on from the stage it was at.")  # noqa: E731
    at_work, at_repair, left = endless(two), endless(two, job_turn("t0", "Made it.")), endless(two)
    await session.submit("/run")
    await answered(session, seen, 1, "go")
    await answered(session, seen, 2, "go")
    await until(lambda: at_work.sent)
    await session.submit("/run stop")
    await until(lambda: at_work.called("close") and stopped() == 1)
    await session.submit("/run")
    await answered(session, seen, 3, "go")  # it was cut off
    await until(lambda: len(at_repair.sent) == 2)
    await session.submit("/run stop")
    await until(lambda: at_repair.called("close") and stopped() == 2)
    await session.submit("/run")
    await answered(session, seen, 4, "go")
    await until(lambda: left.sent)
    session._cleared()
    await until(lambda: left.called("close") and stopped() == 3)


async def test_a_run_ends_when_its_agents_row_is_stopped(two, window):
    session, seen, _ = window
    at_work = endless(two)
    await session.submit("/run")
    await answered(session, seen, 1, "go")
    await answered(session, seen, 2, "go")
    await until(lambda: at_work.sent)
    await session.stop_task(next(one for one in seen.of(TaskUpdated) if one.name == "2 report").task_id)
    await until(lambda: any("Stopped at 2 report" in one.text for one in seen.of(Notice)))
    assert len(seen.of(ApprovalRequested)) == 2


async def test_a_quote_that_is_not_closed_runs_nothing(two, window):
    session, seen, _ = window
    with pytest.raises(hosts.OrchestratorError, match="quote"):
        await session.submit('/run only "2')
    assert seen.of(ApprovalRequested) == [] and not session.runs.going


async def test_a_run_in_a_folder_further_down_is_stopped_like_any_other(two, window):
    session, seen, _ = window
    (two.top / "abc.md").unlink()
    two.write(weekly__abc_md=f"1. a/: run `{PY} -c \"import time; open('began', 'w'); time.sleep(60)\"`")
    (two.top / "weekly/a").mkdir()
    await session.submit("/run weekly")
    await answered(session, seen, 1, "go")
    await until(lambda: (two.top / "weekly/a/began").exists(), 10)
    await session.submit("/run stop")
    await until(lambda: any("was stopped" in one.text for one in seen.of(Notice)), 10)


async def test_the_window_runs_no_map_from_outside_its_folder(two, window, tmp_path):
    session, seen, _ = window
    (tmp_path / "other").mkdir()
    (tmp_path / "other/abc.md").write_text(f"1. a/: run `{PY} -V`", encoding="utf-8")
    with pytest.raises(hosts.OrchestratorError, match="not in this window's folder"):
        await session.submit("/run ../other")


async def test_the_agents_own_run_command_stays_its_own_where_there_is_no_map(two, window):
    session, seen, lead = window
    listed = lambda: [one.description for one in seen.of(SessionReady)[-1].slash_commands if one.name == "run"]  # noqa: E731
    lead.push(SessionReady(**{**vars(READY), "slash_commands": (SlashCommand("run", "the agent's own"),), "cwd": str(two.top)}))
    await until(lambda: listed() == [hosts.COMMAND.description])
    (two.top / "abc.md").unlink()
    lead.push(SessionReady(**{**vars(READY), "slash_commands": (SlashCommand("run", "the agent's own"),), "cwd": str(two.top)}))
    await until(lambda: listed() == ["the agent's own"])
    with pytest.raises(hosts.OrchestratorError, match="This session cannot run /run"):  # as for any command of the agent's here
        await session.submit("/run")
    assert session.runs is None
