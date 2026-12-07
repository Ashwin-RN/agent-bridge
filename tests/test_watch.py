"""`agent-bridge watch`: which log it picks, what it prints, its exit codes, and that it only reads files."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from agent_bridge import cli, watch_cmd

FIXTURES = Path(__file__).parent / "fixtures" / "streams"
LONG_PROMPT = "\n".join(f"prompt line {i}" for i in range(1, 9))


def _write_log(
    state_dir: Path,
    job_id: str,
    *,
    cli_name: str = "codex",
    fixture: str | None = "codex_handrun.jsonl",
    started_at: str = "2026-12-07T05:00:00Z",
    prompt: str = "Read notes.txt",
    end: bool = True,
    extra: list[dict] | None = None,
) -> Path:
    folder = state_dir / "streams"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{job_id}.jsonl"
    records: list[dict] = [{
        "k": "header", "v": 1, "job_id": job_id, "backend": cli_name, "cli": cli_name, "model": "m-1",
        "effort": "low", "mode": "read_only", "cwd": "C:\\Users\\dev\\work", "label": "lbl", "parent_run": None,
        "session_id": None, "started_at": started_at, "prompt": prompt,
    }]
    if fixture:
        lines = (FIXTURES / fixture).read_text(encoding="utf-8").splitlines()
        records += [{"k": "out", "t": round(0.5 * i, 1), "line": line} for i, line in enumerate(lines, 1)]
    records += extra or []
    if end:
        records.append({"k": "end", "t": 30.0, "status": "completed", "exit_code": 0})
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    return path


def _run(argv: list[str], **kw: object) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = watch_cmd.run(argv, out=out, err=err, **kw)  # type: ignore[arg-type]
    return code, out.getvalue(), err.getvalue()


def test_watch_prints_header_events_usage_and_final_status(tmp_path: Path) -> None:
    _write_log(tmp_path, "codex-11111111")
    code, out, err = _run(["codex-11111111", "--state-dir", str(tmp_path), "--no-follow"])
    assert code == 0 and err == ""
    assert "job codex-11111111  backend codex  model m-1  effort low  mode read_only" in out
    assert "cwd C:\\Users\\dev\\work" in out
    assert "$ Get-Content -LiteralPath notes.txt -> exit 0" in out
    assert "-> exit 3" in out
    assert "  | 42" in out
    assert "assistant: The first command printed `42`" in out
    assert "usage: input tokens 289136" in out
    assert out.rstrip().endswith("job ended: completed, exit code 0 after 30.0s")


def test_watch_without_a_job_id_picks_the_latest_started_not_the_newest_file(tmp_path: Path) -> None:
    newer = _write_log(tmp_path, "codex-22222222", started_at="2026-12-07T09:00:00Z")
    older = _write_log(tmp_path, "claude-33333333", cli_name="claude", fixture="claude_resume.jsonl",
                       started_at="2026-12-07T08:00:00Z")
    os.utime(newer, (1_000_000, 1_000_000))  # the later-started job has the older file time
    os.utime(older, (2_000_000, 2_000_000))
    code, out, _ = _run(["--state-dir", str(tmp_path), "--no-follow"])
    assert code == 0 and "job codex-22222222" in out


def test_watch_latest_falls_back_to_file_time_without_started_at(tmp_path: Path) -> None:
    a = _write_log(tmp_path, "codex-44444444", started_at="")
    b = _write_log(tmp_path, "codex-55555555", started_at="")
    os.utime(a, (2_000_000, 2_000_000))
    os.utime(b, (1_000_000, 1_000_000))
    code, out, _ = _run(["--state-dir", str(tmp_path), "--no-follow"])
    assert code == 0 and "job codex-44444444" in out


def test_watch_raw_prints_only_the_cli_lines_on_stdout(tmp_path: Path) -> None:
    _write_log(tmp_path, "codex-11111111", extra=[{"k": "err", "t": 9.0, "line": "a warning"}])
    code, out, err = _run(["codex-11111111", "--state-dir", str(tmp_path), "--no-follow", "--raw"])
    assert code == 0
    assert out.splitlines() == (FIXTURES / "codex_handrun.jsonl").read_text(encoding="utf-8").splitlines()
    assert "job codex-11111111" in err and "a warning" in err and "job ended: completed" in err


def test_watch_no_follow_stops_at_what_is_logged(tmp_path: Path) -> None:
    _write_log(tmp_path, "codex-11111111", end=False)

    def no_sleep(_: float) -> None:
        raise AssertionError("--no-follow must not wait")

    code, out, _ = _run(["codex-11111111", "--state-dir", str(tmp_path), "--no-follow"], sleep=no_sleep)
    assert code == 0
    assert "job ended" not in out and "(still running: the log has no end record yet)" in out


def test_watch_follows_until_the_end_record(tmp_path: Path) -> None:
    path = _write_log(tmp_path, "codex-11111111", fixture=None, end=False)
    to_add = [
        {"k": "out", "t": 1.0, "line": '{"type":"item.completed","item":{"id":"i","type":"agent_message","text":"hello"}}'},
        {"k": "end", "t": 2.0, "status": "failed", "exit_code": 1},
    ]

    def sleep(_: float) -> None:
        if not to_add:
            raise AssertionError("kept waiting after the end record")
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(to_add.pop(0)) + "\n")

    code, out, _ = _run(["codex-11111111", "--state-dir", str(tmp_path)], sleep=sleep)
    assert code == 0 and not to_add
    assert "assistant: hello" in out and out.rstrip().endswith("job ended: failed, exit code 1 after 2.0s")


def test_watch_unknown_job_id(tmp_path: Path) -> None:
    _write_log(tmp_path, "codex-11111111")
    code, out, err = _run(["codex-99999999", "--state-dir", str(tmp_path)])
    assert code == watch_cmd.EXIT_UNKNOWN_JOB == 1 and out == ""
    assert "no stream log for job 'codex-99999999'" in err


def test_watch_refuses_a_path_as_job_id(tmp_path: Path) -> None:
    (tmp_path / "secret.jsonl").write_text('{"k":"header"}\n', encoding="utf-8")
    code, out, err = _run(["../secret", "--state-dir", str(tmp_path), "--no-follow"])
    assert code == watch_cmd.EXIT_UNKNOWN_JOB and out == "" and "is not a job id" in err


def test_watch_with_no_streams_yet(tmp_path: Path) -> None:
    code, out, err = _run(["--state-dir", str(tmp_path)])
    assert code == watch_cmd.EXIT_NO_STREAMS == 3 and out == ""
    assert "no stream logs in" in err


def test_watch_reports_a_log_removed_while_watching(tmp_path: Path) -> None:
    path = _write_log(tmp_path, "codex-11111111", end=False)

    def sleep(_: float) -> None:
        path.unlink()

    code, out, err = _run(["codex-11111111", "--state-dir", str(tmp_path)], sleep=sleep)
    assert code == watch_cmd.EXIT_GONE == 4
    assert "job codex-11111111" in out and "was removed while it was being read" in err


def test_watch_shows_the_first_prompt_lines_by_default_and_all_with_prompt(tmp_path: Path) -> None:
    _write_log(tmp_path, "codex-11111111", prompt=LONG_PROMPT)
    _, short, _ = _run(["codex-11111111", "--state-dir", str(tmp_path), "--no-follow"])
    assert "prompt (first 5 of 8 lines, --prompt for all):" in short
    assert "prompt line 5" in short and "prompt line 6" not in short
    _, full, _ = _run(["codex-11111111", "--state-dir", str(tmp_path), "--no-follow", "--prompt"])
    assert all(f"  prompt line {i}" in full for i in range(1, 9))


def test_watch_marks_claude_sub_agent_events(tmp_path: Path) -> None:
    _write_log(tmp_path, "claude-11111111", cli_name="claude", fixture="claude_subagent.jsonl")
    _, out, _ = _run(["claude-11111111", "--state-dir", str(tmp_path), "--no-follow"])
    assert "[sub-agent] assistant: 2 files: notes.txt, probe.txt" in out
    assert "[sub-agent] $ Get-ChildItem" in out
    assert "] assistant: The current folder contains 2 files" in out


def test_watch_ignores_unknown_record_kinds(tmp_path: Path) -> None:
    _write_log(tmp_path, "codex-11111111", fixture="codex_handrun.jsonl",
               extra=[{"k": "from_the_future", "t": 9, "line": "SHOULD NOT PRINT"}])
    code, out, _ = _run(["codex-11111111", "--state-dir", str(tmp_path), "--no-follow"])
    assert code == 0 and "SHOULD NOT PRINT" not in out and "job ended: completed" in out


def test_watch_never_opens_the_bridge_database(tmp_path: Path) -> None:
    _write_log(tmp_path, "codex-11111111")
    _run(["codex-11111111", "--state-dir", str(tmp_path), "--no-follow"])
    _run(["--state-dir", str(tmp_path), "--no-follow"])
    assert sorted(p.name for p in tmp_path.iterdir()) == ["streams"]


def test_watch_subprocess_is_safe_on_a_cp1252_console_and_imports_no_store(tmp_path: Path) -> None:
    _write_log(tmp_path, "codex-11111111", prompt="arrow \u2192 and emoji \U0001F600 and \u4e2d")
    env = dict(os.environ, AGENT_BRIDGE_STATE_DIR=str(tmp_path), PYTHONIOENCODING="cp1252")
    code = (
        "import sys\n"
        "from agent_bridge import cli\n"
        "rc = cli.main(['watch', '--no-follow'])\n"
        "bad = [m for m in ('agent_bridge.storage', 'agent_bridge.jobs', 'agent_bridge.server', 'sqlite3') if m in sys.modules]\n"
        "sys.stderr.write('IMPORTED:' + ','.join(bad) + '\\n')\n"
        "raise SystemExit(rc)\n"
    )
    proc = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, timeout=60)
    assert proc.returncode == 0, proc.stderr.decode("cp1252", errors="replace")
    stdout = proc.stdout.decode("cp1252")
    assert "arrow ? and emoji ? and ?" in stdout
    assert b"IMPORTED:\r\n" in proc.stderr or b"IMPORTED:\n" in proc.stderr
    assert sorted(p.name for p in tmp_path.iterdir()) == ["streams"]


def test_watch_command_is_dispatched_with_its_arguments(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []
    monkeypatch.setattr("agent_bridge.watch_cmd.run", lambda argv: seen.append(argv) or 0)
    assert cli.main(["watch", "codex-1", "--raw"]) == 0
    assert seen == [["codex-1", "--raw"]]
