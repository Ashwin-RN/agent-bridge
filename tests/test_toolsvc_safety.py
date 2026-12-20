"""What the read-only tools of `abc-tools` will not do: read outside the project folder, show a secrets file, read
another session's stored results, or start a process. Each test starts the real server and calls it as a CLI does.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from toolsvc_client import counts, project, text, tools_server

OUTSIDE_TEXT = "outside-the-project-7731"


def _outside_file(tmp_path: Path) -> Path:
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "notes.txt").write_text(f"{OUTSIDE_TEXT}\n", encoding="utf-8")
    return outside


async def test_a_path_out_of_the_project_by_dots_is_refused(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    _outside_file(tmp_path)
    async with tools_server(root, state) as client:
        result = await client.call_tool("inspect", {"requests": [{"path": "../elsewhere/notes.txt"},
                                                                 {"path": "..", "find": "outside"}]})
    out = text(result)
    assert OUTSIDE_TEXT not in out
    assert out.count("leads outside the project folder") == 2


async def test_an_absolute_path_out_of_the_project_is_refused(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    outside = _outside_file(tmp_path)
    (root / "inside.txt").write_text("inside-line\n", encoding="utf-8")
    async with tools_server(root, state) as client:
        result = await client.call_tool("inspect", {"requests": [{"path": str(outside / "notes.txt")},
                                                                 {"path": str(root / "inside.txt")}]})
    out = text(result)
    assert OUTSIDE_TEXT not in out
    assert "leads outside the project folder" in out
    assert "1: inside-line" in out  # an absolute path inside the folder is read


@pytest.mark.skipif(sys.platform != "win32", reason="a junction is Windows'; links are tested by the symlink test")
async def test_a_junction_out_of_the_project_is_not_followed(tmp_path: Path) -> None:
    import _winapi

    root, state = project(tmp_path)
    outside = _outside_file(tmp_path)
    _winapi.CreateJunction(str(outside), str(root / "door"))
    async with tools_server(root, state) as client:
        direct = await client.call_tool("inspect", {"requests": [{"path": "door/notes.txt"}, {"path": "door"}]})
        walked = await client.call_tool("inspect", {"requests": [{"path": ".", "find": "outside"},
                                                                 {"path": ".", "glob": "**/*.txt"}]})
    assert OUTSIDE_TEXT not in text(direct)
    assert text(direct).count("leads outside the project folder") == 2
    assert OUTSIDE_TEXT not in text(walked)
    assert "notes.txt" not in text(walked)
    assert "links and junctions not followed" in text(walked)


async def test_a_symlink_out_of_the_project_is_not_followed(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    outside = _outside_file(tmp_path)
    try:
        os.symlink(outside / "notes.txt", root / "notes.txt")
    except OSError as exc:  # Windows without the privilege to make links
        pytest.skip(f"cannot make a symlink here: {exc}")
    async with tools_server(root, state) as client:
        direct = await client.call_tool("inspect", {"requests": [{"path": "notes.txt"}]})
        walked = await client.call_tool("inspect", {"requests": [{"path": ".", "find": "outside"}]})
    assert OUTSIDE_TEXT not in text(direct) + text(walked)
    assert "leads outside the project folder" in text(direct)


SECRETS = {".env": "API_KEY=secret-value-1", "config/.env.local": "TOKEN=secret-value-2",
           "deploy/server.pem": "-----BEGIN secret-value-3", ".ssh/known": "secret-value-4",
           "id_rsa": "secret-value-5", ".npmrc": "//registry/:_authToken=secret-value-6",
           "creds/credentials.json": "secret-value-7", ".git/config": "url = https://secret-value-8@host",
           ".envrc": "export TOKEN=secret-value-a", ".gitconfig": "[credential] secret-value-b",
           "infra/terraform.tfvars": "key = secret-value-c", "keys/private.key.bak": "secret-value-d",
           "certs/site.pem.old": "secret-value-e", "infra/x.tfstate.backup": "secret-value-f",
           "infra/vars.tfvars.json": "secret-value-g", ".docker/config.json": "secret-value-h",
           "vault.KDBX": "secret-value-i", "Cert.P12": "secret-value-j", ".pypirc": "secret-value-k",
           ".htpasswd": "secret-value-l", "app.keystore": "secret-value-m"}
HIDDEN = [f"secret-value-{n}" for n in "123456789abcdefghijklm"]  # secret-value-0 is in no secrets file


def _secrets_project(tmp_path: Path) -> tuple[Path, Path]:
    root, state = project(tmp_path)
    for rel, content in SECRETS.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content + "\n", encoding="utf-8")
    (root / "app.py").write_text("print('secret-value-0 is not a secret file')\n", encoding="utf-8")
    return root, state


async def test_a_secrets_file_named_directly_is_refused(tmp_path: Path) -> None:
    root, state = _secrets_project(tmp_path)
    requests = [{"path": rel} for rel in SECRETS] + [{"path": ".ENV."}, {"path": "config/../.env"}]
    async with tools_server(root, state) as client:
        result = await client.call_tool("inspect", {"requests": requests})
    out = text(result)
    for value in HIDDEN:
        assert value not in out
    assert out.count("files that usually hold secrets are not shown") == len(requests)


async def test_a_secrets_file_is_skipped_by_search_and_glob_and_counted(tmp_path: Path) -> None:
    root, state = _secrets_project(tmp_path)
    # A secrets file that does hold the definition looked for, so the symbol hunt has something to leave out.
    (root / "credentials.py").write_text('def secret_marker():\n    return "secret-value-9"\n', encoding="utf-8")
    async with tools_server(root, state) as client:
        result = await client.call_tool("inspect", {"requests": [
            {"path": ".", "find": "secret-value"}, {"path": ".", "glob": "**/*"}, {"path": "."},
            {"path": ".", "symbol": "secret_marker"}]})
    out = text(result)
    assert "## 4. .: no definition of secret_marker found" in out
    for value in HIDDEN:
        assert value not in out
    assert "secret-value-0" in out  # the search ran, and found the one file that is not a secret
    for rel in SECRETS:
        if rel != ".git/config":  # `config` is also the name of a plain folder here, rightly listed
            assert Path(rel).name not in out
    assert "secrets files or folders" in out


async def test_recall_never_reads_another_sessions_results(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    other = state / "results" / "other-session"
    other.mkdir(parents=True)
    (other / "call_9.txt").write_text("another-session-output\n", encoding="utf-8")
    mine = state / "results" / "sess-1"
    mine.mkdir(parents=True)
    (mine / "call_1.txt").write_text("my-output\n", encoding="utf-8")
    async with tools_server(root, state, session="sess-1") as client:
        listing = await client.call_tool("recall", {})
        by_id = await client.call_tool("recall", {"id": "call_9"})
        by_path = await client.call_tool("recall", {"id": str(other / "call_9.txt")})
        by_dots = await client.call_tool("recall", {"id": "../other-session/call_9"})
        own = await client.call_tool("recall", {"id": "call_1"})
    assert "call_1" in text(listing) and "call_9" not in text(listing)
    for result in (by_id, by_path, by_dots):
        assert result.is_error
        assert "another-session-output" not in text(result)
    assert "1: my-output" in text(own)


AUDIT = """
import runpy, sys
log = open(sys.argv[1], "a", encoding="utf-8")
def hook(event, args):
    if event in ("subprocess.Popen", "os.system", "os.exec", "os.spawn", "os.posix_spawn", "os.startfile"):
        line = args[1] if event == "subprocess.Popen" else ""  # a list, or on Windows one command line
        line = line if isinstance(line, str) else " ".join(map(str, line or []))
        worker = ' -I -S -c "# abc-tools search worker' in line or " -I -S -c # abc-tools search worker" in line
        log.write(("search worker" if worker else event) + "\\n"); log.flush()
sys.addaudithook(hook)
sys.argv = ["agent_bridge.toolsvc"]
runpy.run_module("agent_bridge.toolsvc", run_name="__main__", alter_sys=True)
"""


async def test_inspect_and_recall_never_start_a_process(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    (root / "src").mkdir()
    (root / "src" / "mod.py").write_text("def handler():\n    return 1\n", encoding="utf-8")
    stored = state / "results" / "sess-1"
    stored.mkdir(parents=True)
    (stored / "call_1.txt").write_text("a\nb\nc\n", encoding="utf-8")
    log = tmp_path / "processes.log"
    async with tools_server(root, state, args=["-I", "-c", AUDIT, str(log)]) as client:
        await client.call_tool("inspect", {"requests": [
            {"path": "src/mod.py"}, {"path": ".", "find": "return", "regex": True}, {"path": ".", "symbol": "handler"},
            {"path": ".", "glob": "**/*.py"}, {"path": "src"}]})
        await client.call_tool("recall", {})
        await client.call_tool("recall", {"id": "call_1", "find": "b"})
        read_only = log.read_text(encoding="utf-8") if log.exists() else ""
    # The one process the read-only tools may start is the search worker, our own fixed source, for regexes.
    assert set(read_only.split()) <= {"search", "worker"}
    assert "search worker" in read_only  # the hook does see a process when one starts
    assert len(counts(state)) == 3


async def test_recall_reads_a_path_as_words_and_never_opens_one_elsewhere(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    mine = state / "results" / "sess-1"
    mine.mkdir(parents=True)
    (mine / "call_1.txt").write_text("my-output\n", encoding="utf-8")
    async with tools_server(root, state, session="sess-1") as client:
        network = await client.call_tool("recall", {"id": r"\\127.0.0.1\c$\results\x.txt"})
        elsewhere = await client.call_tool("recall", {"id": str(tmp_path / "results" / "other" / "call_1.txt")})
        as_noted = await client.call_tool("recall", {"id": str(mine / "call_1.txt")})
    for result in (network, elsewhere):
        assert result.is_error
        assert text(result) == "recall: that is not a stored result of this session"
    assert "1: my-output" in text(as_noted)
