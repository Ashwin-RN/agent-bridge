"""Editing in separate copies, with real Git and scripted jobs."""

import asyncio
import os
import subprocess
from pathlib import Path

import pytest

from agent_bridge.chat.agents import copies
from agent_bridge.chat.agents.job import AgentError, RUNNING
from agent_bridge.chat.agents.plain import plain
from agent_bridge.chat.contract import TurnStarted
from agent_bridge.chat.scripted import ScriptedOrchestrator
from test_abc_agent_command import abc_agent, shell_env
from test_abc_agent_manager import Routes, make_manager, ready, request, turn


def git(folder, *args):
    return subprocess.check_output(["git", *args], cwd=folder, timeout=15)


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "café project"
    root.mkdir()
    git(root, "init")
    for key, value in [("core.autocrlf", "true"), ("diff.noprefix", "true"), ("color.ui", "always"),
                       ("diff.external", "no-such-program")]:
        git(root, "config", key, value)
    (root / "sub").mkdir()
    (root / "sub/a b").write_bytes(b"original\r\n")
    (root / "old").write_bytes(b"old\r\n")
    (root / "gone").write_bytes(b"gone\r\n")
    (root / ".env").write_bytes(b"tracked secret")
    (root / ".gitignore").write_bytes(b"*.tmp\r\n")
    git(root, "add", ".")
    git(root, "-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "-m", "initial")
    return root


START = ("start", "--kind", "build", "--size", "normal", "--name", "copy", "--brief", "Edit.",
         "--model", "claude:opus", "--worktree")


@pytest.mark.parametrize("op", ["take", "undo"])
def test_owner_is_asked(tmp_path, op):
    assert not plain(f"abc agent {op} a1", str(tmp_path), tmp_path)


async def test_refusals(tmp_path):
    manager = make_manager(tmp_path, Routes(), [])
    await manager.open()
    try:
        for flags, why in [((), "--mode edit"), (("--mode", "edit"), "Git repository")]:
            code, _, err = await abc_agent(shell_env(manager), tmp_path, *START, *flags)
            assert code and why in err and len(err.splitlines()) == 1
    finally:
        await manager.close()


async def test_two_copies_and_close(tmp_path, repo):
    sessions = [ScriptedOrchestrator(ready("acceptEdits"), [[TurnStarted("t")]]) for _ in range(2)]
    events = []
    manager = make_manager(tmp_path, Routes(claude=sessions), events)
    try:
        jobs = await asyncio.gather(*(manager.start(request(repo, mode="edit", worktree=True)) for _ in sessions))
        await asyncio.sleep(.2)
        assert all(job.state == RUNNING for job in jobs)
        first, second = (Path(job.cwd) for job in jobs)
        assert first != second and repo not in (first, second)
        with pytest.raises(AgentError, match="running"):
            await manager.take(jobs[0].id)
        (first / "keep").write_bytes(b"mine")
    finally:
        await manager.close()
    assert (first / "keep").read_bytes() == b"mine" and not second.exists()
    assert any(str(first) in getattr(event, "text", "") for event in events)


async def test_copy_take_conflicts_and_undo(tmp_path, repo):
    folder = repo / "sub"
    file = folder / "a b"
    file.write_bytes(b"staged\r\n")
    git(repo, "add", ".")
    file.write_bytes(b"lead\r\n")
    (repo / "gone").unlink()
    (folder / "é").write_bytes(b"new\r\n")
    (repo / ".env").write_bytes(b"private")
    (repo / "skip.tmp").write_bytes(b"ignored")
    status = git(repo, "status", "--porcelain")
    index = repo / ".git/index"
    before = index.read_bytes()
    manager = make_manager(tmp_path, Routes(claude=[ScriptedOrchestrator(ready("acceptEdits"), [turn("t", "ok")])]), [])
    await manager.open()

    async def command(*args, conflict=False):
        code, out, err = await abc_agent(shell_env(manager), folder, *args)
        assert bool(code) == conflict, (out, err)
        return err if conflict else out

    try:
        result = await command(*START, "--mode", "edit", "--files", str(file))
        assert ".env" in result
        job = await manager.settle("a1", 5)
        copy = Path(job.cwd)
        assert copy.name == "sub" and Path(job.scope.files[0].path) == copy / file.name
        assert (copy / file.name).read_bytes() == file.read_bytes()
        assert (copy / "é").read_bytes() == b"new\r\n"
        assert not any((copy.parent / name).exists() for name in ("gone", ".env", "skip.tmp"))
        assert before == index.read_bytes() and status == git(repo, "status", "--porcelain")
        (copy / file.name).write_bytes(b"helper\r\n")
        (copy.parent / "old").unlink()
        (copy / "bin").write_bytes(b"\0\xff")
        (copy / "é").rename(copy / "renamed")
        file.write_bytes(b"conflict\r\n")
        error = await command("take", "a1", conflict=True)
        assert file.name in error and str(copy.parent) in error
        assert (repo / "old").exists() and not (folder / "bin").exists()
        file.write_bytes(b"lead\r\n")
        await command("take", "a1")
        assert file.read_bytes() == b"helper\r\n" and (folder / "bin").read_bytes() == b"\0\xff"
        assert not (repo / "old").exists() and not (folder / "é").exists() and (folder / "renamed").exists()
        assert "nothing" in (await command("take", "a1")).lower()
        (copy / "more").write_bytes(b"second\r\n")
        await command("take", "a1")
        await command("undo", "a1")
        assert not (folder / "more").exists() and file.read_bytes() == b"helper\r\n"
        file.write_bytes(b"later\r\n")
        assert file.name in await command("undo", "a1", conflict=True)
        assert (folder / "bin").exists() and file.read_bytes() == b"later\r\n"
        file.write_bytes(b"helper\r\n")
        await command("undo", "a1")
        assert file.read_bytes() == b"lead\r\n" and (folder / "é").read_bytes() == b"new\r\n"
        assert git(repo, "status", "--porcelain") == status
        await command("take", "a1")
        assert file.read_bytes() == b"helper\r\n" and (folder / "more").exists()
        assert git(repo, "show", ":sub/a b") == b"staged\n"
    finally:
        await manager.close()
    assert not copy.exists()


async def test_forget_keeps_excluded_work(tmp_path, repo):
    session = ScriptedOrchestrator(ready("acceptEdits"), [turn("t", "done")])
    manager = make_manager(tmp_path, Routes(claude=[session]), [])
    try:
        job = await manager.start(request(repo, mode="edit", worktree=True))
        await manager.ended(job)
        copy = Path(job.cwd)
        (copy / ".env").write_bytes(b"helper secret")
        (copy / "skip.tmp").write_bytes(b"helper ignored")
        (copy / "taken").write_bytes(b"ok\r\n")
        await manager.take(job.id)
        assert (repo / ".env").read_bytes() == b"tracked secret"
        assert not (repo / "skip.tmp").exists() and (repo / "taken").exists()
        await manager.forget()
        assert (copy / ".env").read_bytes() == b"helper secret"
        assert (copy / "skip.tmp").read_bytes() == b"helper ignored"
    finally:
        await manager.close()


async def test_first_checkout_is_filtered_and_clean_copy_is_dropped(repo):
    hook = repo / ".git/hooks/post-checkout"
    hook.write_bytes(b"#!/bin/sh\nif test -f .env; then echo seen > leaked; fi\n")
    hook.chmod(0o755)
    session = ScriptedOrchestrator(ready("acceptEdits"), [turn("t", "done")])
    manager = make_manager(repo, Routes(claude=[session]), [])
    refs = git(repo, "show-ref")
    try:
        job = await manager.start(request(repo, mode="edit", worktree=True))
        await manager.ended(job)
        copy = Path(job.cwd)
        assert not (copy / "leaked").exists() and not (copy / "state").exists()
        assert (copy / "old").read_bytes() == b"old\r\n"
        await manager.forget()
        assert not copy.exists() and git(repo, "show-ref") == refs
    finally:
        await manager.close()


async def test_line_ends_stay_and_undo_gives_back_the_same_bytes(tmp_path, repo):
    was = {"unix.sh": b"a\nb\n", "mixed": b"a\r\nb\nc\r\n", "old": b"old\r\n"}
    for name, held in was.items():
        (repo / name).write_bytes(held)
    copy, folder = await copies.prepare("one", str(repo), tmp_path / "state")
    for name in was:
        path = Path(folder) / name
        path.write_bytes(path.read_bytes() + b"more\n")
    (copy.path / "new.sh").write_bytes(b"x\ny\n")
    copy.change(False)
    assert (repo / "unix.sh").read_bytes() == b"a\nb\nmore\n" and (repo / "new.sh").read_bytes() == b"x\ny\n"
    assert (repo / "old").read_bytes() == b"old\r\nmore\r\n"
    copy.change(True)
    assert {name: (repo / name).read_bytes() for name in was} == was and not (repo / "new.sh").exists()


async def test_what_is_left_out_of_a_take_is_named_and_a_cache_keeps_no_copy(tmp_path, repo):
    (repo / ".gitignore").write_bytes(b"*.tmp\n__pycache__/\n")
    copy, folder = await copies.prepare("one", str(repo), tmp_path / "state")
    (Path(folder) / ".env.local").write_bytes(b"K=1\n")
    said = copy.change(False)
    assert said.startswith("Nothing to take.") and ".env.local" in said and str(copy.path) in said
    (Path(folder) / ".env.local").unlink()
    (Path(folder) / "__pycache__").mkdir()
    (Path(folder) / "__pycache__/a.pyc").write_bytes(b"1")
    assert copy.remove_if_taken() and not copy.path.exists()


async def test_a_copy_kept_at_the_end_is_told_of_after_the_window_is_gone(tmp_path, repo):
    manager = make_manager(tmp_path, Routes(claude=[ScriptedOrchestrator(ready("acceptEdits"), [turn("t", "done")])]), [])
    job = await manager.start(request(repo, mode="edit", worktree=True))
    await manager.ended(job)
    (Path(job.cwd) / "old").write_bytes(b"not taken\r\n")
    await manager.close()
    assert len(manager.kept) == 1 and job.cwd in manager.kept[0] and (Path(job.cwd) / "old").exists()


@pytest.mark.skipif(os.name != "nt", reason="only Windows refuses to replace an open file")
async def test_a_file_another_program_holds_open_leaves_nothing_half_taken(tmp_path, repo):
    (repo / "a").write_bytes(b"a\n")
    copy, folder = await copies.prepare("one", str(repo), tmp_path / "state")
    for name, text in (("a", b"A\n"), ("a new one", b"n\n"), ("old", b"OLD\r\n")):
        (Path(folder) / name).write_bytes(text)
    with (repo / "old").open("rb"), pytest.raises(AgentError):
        copy.change(False)
    assert (repo / "a").read_bytes() == b"a\n" and (repo / "old").read_bytes() == b"old\r\n"
    assert not (repo / "a new one").exists()
    assert copy.change(False).startswith("Took changes") and (repo / "a").read_bytes() == b"A\n"
