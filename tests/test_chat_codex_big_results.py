"""Big command results outside the conversation, on the Codex route (`big_results.py`).

The hook is a process: each test of it runs the command abc gives Codex (`big_results.hook_command`) with one JSON
object on stdin, as Codex would, in its own state folder, and checks what it prints and what it writes. The route's
tests run `abc` (`cli.main`) with the Codex route started on `tests/rpc_standin.py` playing a recording, and check the
arguments the stand-in was started with, what abc sent it and what the user was shown; the screen is a stand-in that
opens the session and closes it once it is ready. No real CLI starts.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import threading
import tomllib
from pathlib import Path
from typing import Any

import pytest
from headless import headless
from test_chat_codex import STANDIN, Session, _steps
from test_chat_nvidia import NvSession
from test_chat_nvidia import _steps as _nv_steps

from agent_bridge.chat import big_results, cli, settings
from agent_bridge.chat.codex import CodexOrchestrator
from agent_bridge.chat.contract import Notice, SessionReady

WAIT = 15.0
BYPASS = "--dangerously-bypass-hook-trust"
HOOKS_ID = 9200  # the fixture's id for `hooks/list` (the recording uses 9001, 9002 and 9100)


def _override() -> str:
    """The `-c` value abc gives Codex in this test run."""
    command = big_results.hook_command()
    assert command is not None
    return big_results.hook_override(command)


# --- the hook, run as Codex runs it ---------------------------------------------------------------

def _run_hook(tmp_path: Path, given: Any, *, raw: bytes | None = None,
              state: Path | None = None) -> subprocess.CompletedProcess[bytes]:
    state = state or tmp_path / "state"
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    env = {key: value for key, value in __import__("os").environ.items() if key.upper() != "AGENT_BRIDGE_STATE_DIR"}
    env["AGENT_BRIDGE_STATE_DIR"] = str(state)
    data = raw if raw is not None else json.dumps(given).encode("utf-8")
    return subprocess.run(shlex.split(big_results.hook_command(sys.executable)), input=data, capture_output=True,
                          cwd=work, env=env, timeout=WAIT, check=False)


def _given(output: str, command: str = "pytest -q", **more: Any) -> dict[str, Any]:
    return {"session_id": "00000000-0000-7000-8000-000000000002", "turn_id": "t1", "cwd": "C:\\work",
            "hook_event_name": "PostToolUse", "model": "m", "permission_mode": "default", "tool_name": "Bash",
            "tool_input": {"command": command}, "tool_response": output, "tool_use_id": "exec-1", **more}


def _big(lines: int = 400) -> str:
    return "".join(f"line {n} of the output, some words to fill it\r\n" for n in range(lines))


def _counts(tmp_path: Path) -> list[dict[str, Any]]:
    path = tmp_path / "state" / big_results.RESULTS / big_results.COUNTS
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _saved(tmp_path: Path) -> list[Path]:
    root = tmp_path / "state" / big_results.RESULTS
    return sorted(root.rglob("*.txt")) if root.exists() else []


def test_a_small_result_passes_untouched(tmp_path: Path) -> None:
    output = "x" * big_results.LIMIT
    done = _run_hook(tmp_path, _given(output))
    assert done.returncode == 0 and done.stdout == b""
    assert _saved(tmp_path) == []
    assert _counts(tmp_path)[0]["why_not"] == "small"


def test_a_big_result_is_saved_whole_and_the_model_gets_its_ends_and_one_line(tmp_path: Path) -> None:
    output = _big()
    done = _run_hook(tmp_path, _given(output))
    assert done.returncode == 0
    said = json.loads(done.stdout)
    assert said["decision"] == "block"
    reason = said["reason"]
    [path] = _saved(tmp_path)
    assert path.read_bytes() == output.encode("utf-8")  # the whole text, line ends as they were
    assert reason.startswith(big_results.HEAD)
    body = reason[len(big_results.HEAD):]
    note = next(line for line in body.split("\n") if line.startswith("[abc left out "))
    head, tail = body.split(note)
    assert output.startswith(head) and output.endswith(tail.removeprefix("\n"))
    assert head.endswith("\r\n") and tail.removeprefix("\n").startswith("line ")  # cut at line ends
    left_out = output[len(head):len(output) - len(tail) + 1]
    assert note == big_results.LEFT_OUT.format(chars=len(left_out), lines=left_out.count("\n"), path=path.resolve())
    assert path.resolve().is_absolute() and str(path.resolve()) in note
    assert big_results.KEEP * 0.8 <= len(head) + len(tail) <= big_results.KEEP * 1.1
    counts = _counts(tmp_path)
    assert counts == [{**counts[0], "tool": "Bash", "whole": len(output), "sent": len(reason), "shortened": True,
                       "why_not": None, "session": _given("")["session_id"]}]
    assert "line" not in json.dumps(counts) and "pytest" not in json.dumps(counts)  # counts only


def test_one_long_line_with_no_line_ends_still_comes_out_short(tmp_path: Path) -> None:
    done = _run_hook(tmp_path, _given("y" * 50_000))
    reason = json.loads(done.stdout)["reason"]
    assert big_results.KEEP * 0.9 <= reason.count("y") <= big_results.KEEP * 1.1  # what is kept of the output
    assert _saved(tmp_path)[0].read_text(encoding="utf-8") == "y" * 50_000


READS = [
    "Get-Content data.txt",
    "gc src\\app.py -TotalCount 400",
    "Get-Content -Path src\\app.py | Select-Object -First 300",
    "(Get-Content src\\app.py)[100..400]",
    "Set-Location src; Get-Content app.py",
    "type C:\\work\\notes.txt",
    "cat src/app.py",
    "cat -n src/app.py | head -n 300",
    "sed -n '1,300p' src/app.py",
    "nl -ba src/app.py | sed -n '1,300p'",
    "head -n 400 src/app.py",
    "tail -400 src/app.py",
    "bat src/app.py",
    "cd src && cat app.py",
    "git show HEAD:src/app.py",
    "git --no-pager show main~2:README.md",
    "bash -lc \"sed -n '1,300p' src/app.py\"",
    "powershell -NoProfile -Command \"Get-Content src\\app.py\"",
    "cat 'a file whose quote never closes",
    "cd src;cat app.py",
    "Get-ChildItem *.py | Get-Content",
    "ls src/*.py | xargs cat",
    "Get-ChildItem *.py | % { gc $_ }",
    "Get-ChildItem *.py | %{gc $_}",
    "foreach ($f in $files) { Get-Content $f }",
    "echo start # then; cat app.py",
    "echo start;\ncat src/main.py",
    "echo hi | cat src/main.py",
    "Write-Output (Get-Content a.txt)",
    "$text = $(cat a.txt); echo done",
    "echo \"$(head -n 5 a.txt)\"",
    "sed -e 's/a/b/' src/app.py",
]


@pytest.mark.parametrize("command", READS)
def test_a_command_that_reads_a_file_is_left_whole(tmp_path: Path, command: str) -> None:
    done = _run_hook(tmp_path, _given(_big(), command))
    assert done.returncode == 0 and done.stdout == b""
    assert _saved(tmp_path) == []
    assert _counts(tmp_path)[0]["why_not"] == "reads a file"


@pytest.mark.parametrize("command", ["git log | head -n 400", "rg TODO src | head -300", "Get-ChildItem -Recurse",
                                     "npm test 2>&1 | tail -400", "git show HEAD", "git diff",
                                     "git log | sed -n '1,400p'", "ls -l | awk '{print $5}'",
                                     "pytest -q;\ngit status"])
def test_a_command_that_only_filters_other_output_is_shortened(tmp_path: Path, command: str) -> None:
    done = _run_hook(tmp_path, _given(_big(), command))
    assert json.loads(done.stdout)["decision"] == "block"


@pytest.mark.parametrize("raw", [b"not json", b"[1, 2]", b"\xff\xfe broken bytes", b"",
                                 json.dumps(_given({"content": [{"type": "text", "text": "y" * 9000}]})).encode(),
                                 json.dumps({"tool_name": "Bash", "tool_response": "z" * 9000}).encode()])
def test_input_the_hook_cannot_read_passes_the_result_whole(tmp_path: Path, raw: bytes) -> None:
    done = _run_hook(tmp_path, None, raw=raw)
    assert done.returncode == 0 and done.stdout == b""
    assert _saved(tmp_path) == []


def test_a_state_folder_that_cannot_be_written_passes_the_result_whole(tmp_path: Path) -> None:
    blocked = tmp_path / "a-file"
    blocked.write_text("in the way", encoding="utf-8")
    done = _run_hook(tmp_path, _given(_big()), state=blocked)
    assert done.returncode == 0 and done.stdout == b""


def test_ids_from_codex_never_put_a_file_outside_the_state_folder(tmp_path: Path) -> None:
    before = set(tmp_path.rglob("*"))
    given = _given(_big(), session_id="..\\..\\..\\outside", tool_use_id="../../../../escaped")
    done = _run_hook(tmp_path, given)
    assert json.loads(done.stdout)["decision"] == "block"
    state = (tmp_path / "state").resolve()
    made = [path for path in set(tmp_path.rglob("*")) - before if path.is_file()]
    assert made and all(path.resolve().is_relative_to(state) for path in made)
    again = _run_hook(tmp_path, {**given, "session_id": ".."})
    assert json.loads(again.stdout)["decision"] == "block"
    made = [path for path in set(tmp_path.rglob("*")) - before if path.is_file()]
    assert len(_saved(tmp_path)) == 2 and all(path.resolve().is_relative_to(state) for path in made)


# --- the route ------------------------------------------------------------------------------------

def _hooks_list(trust: str, command: str | None = None, enabled: bool = True) -> dict[str, Any]:
    hook = {"key": "k", "eventName": "postToolUse", "handlerType": "command", "matcher": big_results.MATCHER,
            "command": command or big_results.hook_command(), "timeoutSec": big_results.TIMEOUT,
            "source": "sessionFlags", "sourcePath": "C:\\x", "displayOrder": 0, "enabled": enabled,
            "isManaged": False, "currentHash": "sha256:1", "trustStatus": trust}
    return {"data": [{"cwd": "C:\\work\\project", "hooks": [hook], "warnings": [], "errors": []}]}


def _fixture(reply: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The recorded start and turn, with `hooks/list` written beside `account/read` and `model/list` and its reply
    (`{"result": ...}` or `{"error": ...}`) before theirs; None: the recording as it is, no `hooks/list`."""
    steps = _steps("usage")
    if reply is None:
        return steps
    at = next(i for i, s in enumerate(steps) if s["msg"].get("method") == "account/read")
    steps.insert(at, {"dir": "out", "msg": {"id": HOOKS_ID, "method": "hooks/list", "params": {}}})
    first_reply = next(i for i, s in enumerate(steps) if s["dir"] == "in" and s["msg"].get("id") == 9001)
    steps.insert(first_reply, {"dir": "in", "msg": {"id": HOOKS_ID, **reply}})
    return steps


class Codex:
    """The Codex route on the stand-in, as `load_orchestrator` hands it to `abc`, and what the stand-in got."""

    def __init__(self, tmp_path: Path, steps: list[dict[str, Any]]) -> None:
        fixture = tmp_path / "fixture.jsonl"
        fixture.write_text("".join(json.dumps(s, ensure_ascii=False) + "\n" for s in steps), encoding="utf-8")
        self.log = tmp_path / "standin.log"
        self.command = [sys.executable, str(STANDIN), str(fixture), str(self.log)]

    def rows(self) -> list[dict[str, Any]]:
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def argv(self) -> list[str]:
        [start] = [r for r in self.rows() if r["k"] == "start"]
        return start["argv"]

    def sent(self) -> list[str]:
        return [r["msg"].get("method") for r in self.rows() if r["k"] == "recv"]

    def has_hook(self) -> bool:
        argv = self.argv()
        assert BYPASS not in argv
        return any(a == "-c" and b == _override() for a, b in zip(argv, argv[1:]))


@pytest.fixture
def route(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Makes the Codex route play `steps`; returns what to ask the stand-in."""
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path / "state"))
    headless(monkeypatch)

    def play(steps: list[dict[str, Any]]) -> Codex:
        stand_in = Codex(tmp_path, steps)
        monkeypatch.setattr(cli, "load_orchestrator", lambda name: (CodexOrchestrator(command=stand_in.command), None))
        return stand_in

    return play


def _save(value: Any) -> None:
    path = settings.default_settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"default_agent": "codex", "codex_results": value}), encoding="utf-8")


def _abc(how: str, *flags: str) -> int:
    """`abc` with the Codex route, on the screen or with `-p` and one message. Run in a thread with a bound: when abc
    sends what the recording does not hold (or leaves out what it does), the stand-in waits for ever, and the test
    then fails here instead of hanging."""
    argv = [*flags, "-p", "hello"] if how == "print" else list(flags)
    codes: list[int] = []
    runner = threading.Thread(target=lambda: codes.append(cli.main(["--orchestrator", "codex", *argv])), daemon=True)
    runner.start()
    runner.join(WAIT * 2)
    assert codes, "abc did not end: the stand-in waited for a call abc did not send, or got one it did not expect"
    return codes[0]


HOW = pytest.mark.parametrize("how", ["screen", "print"])


@HOW
def test_by_default_abc_gives_codex_its_hook(route: Any, how: str) -> None:
    codex = route(_fixture({"result": _hooks_list("trusted")}))
    assert _abc(how) == 0
    assert codex.has_hook()
    assert "hooks/list" in codex.sent()


@HOW
def test_whole_in_the_settings_file_starts_codex_without_the_hook(route: Any, how: str) -> None:
    codex = route(_fixture(None))
    _save("whole")
    assert _abc(how) == 0
    assert not codex.has_hook()
    assert "hooks/list" not in codex.sent()


@HOW
def test_whole_on_the_command_line_starts_codex_without_the_hook(route: Any, how: str) -> None:
    codex = route(_fixture(None))
    _save("short")
    assert _abc(how, "--codex-results", "whole") == 0
    assert not codex.has_hook()


@HOW
def test_short_on_the_command_line_gives_the_hook_whatever_the_file_says(route: Any, how: str) -> None:
    codex = route(_fixture({"result": _hooks_list("trusted")}))
    _save("whole")
    assert _abc(how, "--codex-results", "short") == 0
    assert codex.has_hook()


async def test_the_nvidia_route_never_gives_the_hook(tmp_path: Path) -> None:
    s = NvSession(tmp_path, _nv_steps("kids")[:10])
    await s.ready(short_results=True)
    await s.close()
    argv = [json.loads(line) for line in s.log.read_text(encoding="utf-8").splitlines()][0]["argv"]
    assert not any("hooks.PostToolUse" in word for word in argv) and BYPASS not in argv
    assert "hooks/list" not in json.dumps(s.wire)


def _hook_notices(events: list[Any]) -> list[Notice]:
    return [e for e in events if isinstance(e, Notice) and e.always]


@pytest.mark.parametrize("trust", ["untrusted", "modified"])
async def test_a_hook_codex_does_not_trust_is_named_in_one_line_after_the_session_is_ready(
        tmp_path: Path, trust: str) -> None:
    s = Session(tmp_path, _fixture({"result": _hooks_list(trust)}))
    await s.ready(short_results=True)
    got = await s.until(lambda e: isinstance(e, Notice), timeout=3)
    await s.close()
    [line] = _hook_notices(s.events)
    assert line.text == big_results.NOT_TRUSTED.format(command=big_results.trust_command(_override()))
    assert s.events.index(line) > next(i for i, e in enumerate(s.events) if isinstance(e, SessionReady))
    assert got


@pytest.mark.parametrize("reply", [{"result": _hooks_list("trusted")}, {"result": _hooks_list("managed")},
                                   {"result": _hooks_list("untrusted", enabled=False)},
                                   {"result": _hooks_list("untrusted", command="someone else's hook")},
                                   {"result": {"data": "not a list"}},
                                   {"error": {"code": -32601, "message": "unknown method hooks/list"}}])
async def test_a_trusted_hook_or_a_reply_that_says_nothing_of_it_is_quiet(tmp_path: Path,
                                                                           reply: dict[str, Any]) -> None:
    s = Session(tmp_path, _fixture(reply))
    await s.ready(short_results=True)
    await s.turn("hello")
    await s.close()
    assert _hook_notices(s.events) == []


def test_print_mode_writes_the_line_on_stderr_and_never_in_the_result(route: Any,
                                                                      capsys: pytest.CaptureFixture[str]) -> None:
    route(_fixture({"result": _hooks_list("untrusted")}))
    assert _abc("print", "--output-format", "json") == 0
    out, err = capsys.readouterr()
    line = big_results.NOT_TRUSTED.format(command=big_results.trust_command(_override()))
    assert f"abc: {line}" in err.splitlines()
    assert "hook" not in json.loads(out)["result"]


def test_print_mode_says_nothing_of_a_trusted_hook(route: Any, capsys: pytest.CaptureFixture[str]) -> None:
    route(_fixture({"result": _hooks_list("trusted")}))
    assert _abc("print") == 0
    assert "hook" not in capsys.readouterr().err


def test_the_line_gives_a_command_that_reaches_codex_as_the_same_argument() -> None:
    """The `codex -c "..."` of the line, typed into the user's shell (PowerShell on Windows, bash elsewhere) with an
    echo in place of `codex`, hands over the very value abc starts Codex with: the hook trusted in `/hooks` is abc's."""
    line = big_results.not_trusted_line(_hooks_list("untrusted"), big_results.hook_command(),
                                        _override())
    assert line is not None
    command = line.split("run ", 1)[1].split(" , type /hooks")[0]
    assert command.startswith("codex -c ")
    echo = f"& '{sys.executable}' -c 'import sys, json; print(json.dumps(sys.argv[1:]))'"
    if sys.platform == "win32":
        shell = ["powershell", "-NoProfile", "-NonInteractive", "-Command", echo + command.removeprefix("codex")]
    else:
        shell = ["bash", "-c", echo.removeprefix("& ") + command.removeprefix("codex")]
    done = subprocess.run(shell, capture_output=True, text=True, timeout=WAIT, check=False)
    assert json.loads(done.stdout) == ["-c", _override()]


def _link(link: Path, target: Path) -> None:
    """A folder link: a junction on Windows (no rights needed), a symbolic link elsewhere."""
    target.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(target, link, target_is_directory=True)


@pytest.mark.parametrize("linked", ["results", "session"])
def test_a_link_out_of_the_state_folder_writes_nothing_and_passes_the_result_whole(tmp_path: Path,
                                                                                   linked: str) -> None:
    given = _given(_big())
    results = tmp_path / "state" / big_results.RESULTS
    elsewhere = tmp_path / "elsewhere"
    if linked == "results":
        results.parent.mkdir(parents=True)
        _link(results, elsewhere)
    else:
        results.mkdir(parents=True)
        _link(results / given["session_id"], elsewhere)
    done = _run_hook(tmp_path, given)
    assert done.returncode == 0 and done.stdout == b""
    assert list(elsewhere.rglob("*")) == []


# --- the command Codex runs, for any path ---------------------------------------------------------

@pytest.mark.parametrize(("path", "windows"), [("C:/tools/py3.12/python.exe", True), ("C:\\tools\\py\\python.exe", True),
                                               ("/usr/local/bin/python3", False)])
def test_a_plain_path_gives_the_command_as_it_was_trusted(path: str, windows: bool) -> None:
    exe = Path(path).as_posix() if windows else path
    assert big_results.hook_command(path, windows=windows) == f"{exe.replace(chr(92), '/')} -I -m {big_results.MODULE}"


HARD_PATHS = [("C:/dir with space/python.exe", True), ("C:/O'Brien files/python.exe", True),
              ("/opt/dir with space/python3", False), ("/opt/O'Brien/py \"q\"/python3", False)]


@pytest.mark.parametrize(("path", "windows"), HARD_PATHS)
def test_any_path_gives_valid_toml_and_a_trust_command_that_hands_it_over_whole(path: str, windows: bool) -> None:
    command = big_results.hook_command(path, windows=windows)
    assert command is not None
    override = big_results.hook_override(command)
    assert tomllib.loads(override)["hooks"]["PostToolUse"][0]["hooks"][0]["command"] == command
    line = big_results.trust_command(override, windows=windows)
    if windows:
        assert _through_powershell(line) == ["-c", override]
    else:
        assert shlex.split(line) == ["codex", "-c", override]


def _through_powershell(line: str) -> list[str]:
    """The arguments `line` gives `codex` when typed into PowerShell, with an echo in its place."""
    if sys.platform != "win32":
        pytest.skip("PowerShell is the shell of the Windows form")
    echo = f"& '{sys.executable}' -c 'import sys, json; print(json.dumps(sys.argv[1:]))'"
    done = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                           echo + line.removeprefix("codex")], capture_output=True, text=True, timeout=WAIT,
                          check=False)
    return json.loads(done.stdout)


@pytest.mark.skipif(sys.platform != "win32", reason="Codex runs hooks through PowerShell on Windows")
def test_a_path_with_a_space_runs_through_powershell(tmp_path: Path) -> None:
    folder = tmp_path / "dir with space" / "O'Brien"
    folder.mkdir(parents=True)
    fake = folder / "python.cmd"
    fake.write_text('@echo %* > "%~dp0args.txt"\r\n', encoding="ascii")
    command = big_results.hook_command(str(fake), windows=True)
    assert command is not None
    subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", command], capture_output=True,
                   timeout=WAIT, check=False)
    assert (folder / "args.txt").read_text(encoding="ascii").strip() == f"-I -m {big_results.MODULE}"


@pytest.mark.parametrize(("path", "windows"), [("C:/a$b/python.exe", True), ("C:/100%/python.exe", True),
                                               ("C:/tick`/python.exe", True), ("/opt/line\nend/python3", False)])
def test_a_path_no_form_is_safe_for_gives_no_command(path: str, windows: bool) -> None:
    assert big_results.hook_command(path, windows=windows) is None


async def test_with_no_safe_form_abc_leaves_the_hook_off_and_says_so(tmp_path: Path,
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    s = Session(tmp_path, _fixture(None))
    monkeypatch.setattr(sys, "executable", "C:/bad\npath/python.exe")
    await s.ready(short_results=True)
    await s.until(lambda e: isinstance(e, Notice), timeout=3)
    await s.close()
    argv = [json.loads(line) for line in s.log.read_text(encoding="utf-8").splitlines()][0]["argv"]
    assert not any("hooks.PostToolUse" in word for word in argv)
    assert "hooks/list" not in json.dumps(s.wire)
    [line] = _hook_notices(s.events)
    assert line.text == big_results.NO_SAFE_HOOK.format(path="C:/bad\npath/python.exe")
    assert s.events.index(line) > next(i for i, e in enumerate(s.events) if isinstance(e, SessionReady))


@pytest.mark.parametrize("command", ["abc agent read a1", "abc agent read a1 --wait 300 2>&1; echo ===; abc agent read a2 --full",
                                     "abc agent stop a3; abc agent read a1 --full | tail -c 9000",
                                     "for id in a1 a2; do abc agent read \"$id\"; done", "if true; then abc agent read a1; fi",
                                     "\"C:\\Users\\me\\.local\\bin\\abc.exe\" agent read a1", "bash -lc \"abc agent read a1\"",
                                     "abc \"agent\" 'read' a1"])
def test_a_jobs_answer_is_not_cut_a_second_time(tmp_path: Path, command: str) -> None:
    done = _run_hook(tmp_path, _given(_big(), command))
    assert done.returncode == 0 and done.stdout == b""
    assert _saved(tmp_path) == []


@pytest.mark.parametrize("command", ["abc page https://a.example/x \"how\"", "abc page https://a.example/x --lines 1-60 2>&1 | tail -40",
                                     "U=https://a.example/x\nabc page $U \"one\"; echo ==; abc page $U \"two\"",
                                     "for q in one two; do abc page https://a.example/x \"$q\"; done"])
def test_what_was_asked_of_a_page_is_not_cut_a_second_time(tmp_path: Path, command: str) -> None:
    done = _run_hook(tmp_path, _given(_big(), command))
    assert done.returncode == 0 and done.stdout == b"" and _saved(tmp_path) == []


@pytest.mark.parametrize("command", ["abc agent list", "abc agent start --help", "abc doctor", "echo abc agent read a1"])
def test_abcs_other_commands_are_shortened_like_any(tmp_path: Path, command: str) -> None:
    done = _run_hook(tmp_path, _given(_big(), command))
    assert json.loads(done.stdout)["decision"] == "block"
