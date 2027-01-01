"""`abc agent`: the command a lead agent runs in its shell to start and follow abc's own sub-agents.

    abc agent start --kind review --size normal --name check-auth --files src/auth.py < brief.txt
    abc agent models
    abc agent list
    abc agent read a1 --wait 120
    abc agent tell a1 --text "Look at the token check too."
    abc agent stop a1
    abc agent take a1
    abc agent undo a1

It only talks to the window that started the lead (`wire.py`): the address and the token come from the environment
the window gave the lead's process. Everything else (the model, the count, the job) is the window's work, so this
module imports nothing beyond the standard library and starts fast. Output is short plain text for a model to read;
`--json` gives the same as JSON. Exit codes: 0 done, 1 refused or failed, 2 a mistyped command.
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import sys
from collections.abc import Sequence
from typing import Any

from agent_bridge.chat.agents import wire

NOT_IN_WINDOW = ("abc agent: this shell was not started by an abc window ({name} is not set), so there is no window to "
                 "run the job. abc agent works for the lead agent of an abc window.")
IN_A_JOB = "abc agent: this shell belongs to a job abc started ({job}); a job cannot start or manage jobs."
NO_BRIEF = "abc agent: give the brief on stdin, with --brief TEXT or with --brief-file PATH."
NO_TEXT = "abc agent: give the message on stdin or with --text TEXT."
NO_REASON = "abc agent: --why is empty. Say in a few words why you chose the model."
NO_MODEL = "abc agent: --why says why you chose a model: name it with --model, or leave both out and abc picks."
SLACK_SECONDS = 15.0  # beyond a read's own wait, for the window to answer


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="abc agent", description="Start and follow abc's own sub-agents.")
    sub = parser.add_subparsers(dest="op", required=True)

    start = sub.add_parser("start", help="start a job; the brief comes on stdin, --brief or --brief-file")
    start.add_argument("--kind", required=True,
                       help="the kind of job: look-up, read, edit, writing, build, review or hard")
    start.add_argument("--size", required=True, help="small, normal or large")
    start.add_argument("--name", required=True, help="a short name for the job")
    start.add_argument("--files", nargs="+", default=[], metavar="PATH",
                       help="the files or folders the job is to read; PATH:START-END for a part of a file")
    start.add_argument("--mode", choices=("read", "edit"), default="read",
                       help="read (the default): changes nothing; edit: may change files, asking the owner")
    start.add_argument("--model", help="a model the owner named, or your own choice with --why")
    start.add_argument("--why", help="why you chose this model yourself; `abc agent models` lists them")
    start.add_argument("--worktree", action="store_true", help="edit in a separate Git worktree with --mode edit")
    start.add_argument("--whole", action="store_true", help="start even when the files are over the limit")
    start.add_argument("--brief", help="the brief, in place of stdin")
    start.add_argument("--brief-file", help="a file holding the brief, in place of stdin")
    start.add_argument("--json", action="store_true")

    models = sub.add_parser("models", help="the models a job can run on: what each is good for, and what it takes")
    models.add_argument("--json", action="store_true")

    listing = sub.add_parser("list", help="every job of this window")
    listing.add_argument("--json", action="store_true")

    read = sub.add_parser("read", help="a job's state and its answer")
    read.add_argument("id")
    read.add_argument("--full", action="store_true", help="the whole answer, not the start of it")
    read.add_argument("--offset", type=int, default=None, help="the answer from this character on")
    read.add_argument("--wait", type=float, default=0.0, metavar="SECONDS",
                      help=f"wait for the job to end or need an answer, {wire.MAX_WAIT:g} seconds at most")
    read.add_argument("--json", action="store_true")

    tell = sub.add_parser("tell", help="send a job a message, while it runs or after it ended")
    tell.add_argument("id")
    tell.add_argument("--text", help="the message, in place of stdin")
    tell.add_argument("--json", action="store_true")

    for op, help_text in (("take", "bring a finished job's changes here"), ("undo", "reverse its last take")):
        change = sub.add_parser(op, help=help_text)
        change.add_argument("id")
        change.add_argument("--json", action="store_true")

    stop = sub.add_parser("stop", help="stop a job")
    stop.add_argument("id")
    stop.add_argument("--json", action="store_true")
    return parser


def _stdin_text(stdin: Any) -> str:
    if stdin is None or stdin.isatty():
        return ""
    data = stdin.buffer.read() if hasattr(stdin, "buffer") else stdin.read()
    return data.decode("utf-8", errors="replace") if isinstance(data, bytes) else data


def _request_args(args: argparse.Namespace, stdin: Any) -> tuple[dict[str, Any] | None, str | None]:
    """What the window is sent for the command, or None and a line saying what is missing."""
    if args.op == "start":
        if args.worktree and args.mode != "edit":
            return None, "abc agent: --worktree needs --mode edit."
        if args.why is not None and not args.why.strip():
            return None, NO_REASON
        if args.why and not (args.model or "").strip():
            return None, NO_MODEL
        if args.brief is not None:
            brief = args.brief
        elif args.brief_file is not None:
            try:
                with open(args.brief_file, encoding="utf-8", errors="replace") as handle:
                    brief = handle.read()
            except OSError as exc:
                return None, f"abc agent: the brief file could not be read ({exc})."
        else:
            brief = _stdin_text(stdin)
        if not brief.strip():
            return None, NO_BRIEF
        return {"kind": args.kind, "size": args.size, "name": args.name, "files": [path for entry in args.files for path in _paths(entry)],
                "mode": args.mode, "model": args.model, "why": args.why or "", "whole": args.whole,
                "worktree": args.worktree, "brief": brief}, None
    if args.op in ("list", "models"):
        return {}, None
    if args.op == "read":
        wait = max(0.0, min(float(args.wait or 0.0), wire.MAX_WAIT))
        return {"id": args.id, "full": args.full, "offset": args.offset, "wait": wait}, None
    if args.op == "tell":
        text = args.text if args.text is not None else _stdin_text(stdin)
        if not text.strip():
            return None, NO_TEXT
        return {"id": args.id, "text": text}, None
    return {"id": args.id}, None


def _paths(entry: str) -> list[str]:
    """The paths an entry of --files names: PowerShell and cmd hand over a pattern such as `src/*.py` as it was typed.
    One that matches nothing stays, to be told as not found."""
    found = [] if os.path.exists(entry) else sorted(glob.glob(entry, recursive=True))
    return [_absolute(path) for path in found or [entry]]


def _absolute(entry: str) -> str:
    """A path given to --files made absolute from this shell's folder, a `:START-END` part kept."""
    head, sep, tail = entry.rpartition(":")
    if sep and "-" in tail and tail.replace("-", "", 1).isdigit() and head and not head.endswith(":"):
        return os.path.abspath(head) + ":" + tail
    return os.path.abspath(entry)


def main(argv: Sequence[str] | None = None, *, environ: Any = None, stdin: Any = None, stdout: Any = None,
         stderr: Any = None) -> int:
    environ = os.environ if environ is None else environ
    stdin = sys.stdin if stdin is None else stdin
    stdout = sys.stdout if stdout is None else stdout
    stderr = sys.stderr if stderr is None else stderr
    try:
        args = build_parser().parse_args(list(sys.argv[1:] if argv is None else argv))
    except SystemExit as exc:
        return int(exc.code or 0) if isinstance(exc.code, int) else 2
    job = (environ.get(wire.JOB_ENV) or "").strip()
    if job:
        print(IN_A_JOB.format(job=job), file=stderr)
        return 1
    address = (environ.get(wire.ADDR_ENV) or "").strip()
    token = (environ.get(wire.TOKEN_ENV) or "").strip()
    if not address or not token:
        print(NOT_IN_WINDOW.format(name=wire.ADDR_ENV if not address else wire.TOKEN_ENV), file=stderr)
        return 1
    sent, problem = _request_args(args, stdin)
    if sent is None:
        print(problem, file=stderr)
        return 2
    timeout = float(sent.get("wait") or 0.0) + SLACK_SECONDS + (60.0 if args.op == "start" else 150.0 if args.op in ("take", "undo") else 0.0)
    try:
        reply = wire.request(address, token, args.op, sent, cwd=os.getcwd(), timeout=timeout,
                             drop=(environ.get(wire.DROP_ENV) or "").strip())
    except wire.WireError as exc:
        print(str(exc), file=stderr)
        return 1
    if not reply.get("ok"):
        error = str(reply.get("error") or "abc agent: the window refused the request.")
        if getattr(args, "json", False):
            print(json.dumps({"ok": False, "error": error}, ensure_ascii=False), file=stdout)
        else:
            print(error, file=stderr)
        code = reply.get("code")
        return code if isinstance(code, int) and code > 0 else 1
    if getattr(args, "json", False):
        print(json.dumps(reply.get("data") or {}, ensure_ascii=False, indent=1), file=stdout)
    else:
        print(str(reply.get("text") or ""), file=stdout)
    return 0
