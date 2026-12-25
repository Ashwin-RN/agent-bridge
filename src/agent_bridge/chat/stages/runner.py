"""Goes through the stages of a folder, one after the other.

Each stage of an agent is a job of the window's `AgentManager`, with a fresh session that gets its contract and the files that
come in, and none of the other stages. Whether it is done is found out here, not taken from the agent: the files that go out
were written in this run, the contract's commands pass, and the contract and what its commands run are as they were. With
`check` a second agent, which only reads, holds the result against the contract. What is wrong goes back to the same agent
once; after that the owner is asked.

The owner is asked before a command they have not agreed to, after a stage whose result they have never seen in this form,
and wherever the map says `stop`. When nobody can answer, the run ends there and goes on the next time."""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from agent_bridge.chat.agents.job import AgentError, Job, StartRequest
from agent_bridge.chat.agents.routes import EDIT, READ
from agent_bridge.chat.contract import ApprovalOption, ApprovalRequested, OrchestratorError, TaskUpdated
from agent_bridge.chat.stages import state
from agent_bridge.chat.stages.plan import CONTRACT, Plan, Stage, _within, found, read, split

DAY = 86_400.0  # seconds a command may run; the owner stops one sooner
TAIL = 30  # lines of a command's output that are shown when it failed
LISTED = 20  # files a question lists
FINISHED, FAILED, NOBODY, STOPPED = 0, 1, 3, 4  # how a run ended: also the exit code of `abc run`

GO, AGAIN, END = "go", "again", "end"
ROW = "run-"  # how the ids of a run's questions and of its commands' rows begin
BRIEF = """You do one stage of a longer piece of work, "{name}". Its contract stands below, as it is in {path}.

- Work in {folder} and write nothing outside it. The next stage reads the files the contract says go out, not what you say.
- Do not change {contract}, nor the files its "Done when" runs. abc runs those itself when you are done.
- Look at files and write them with your own file tools. A shell command may have to wait for a yes from the owner, who may not be
  there: run one only where the work cannot be done without it, and go on without it if the answer is no.
- End with at most five lines: what you made, and what you are not sure of.

--- the contract ---
{text}"""
CHECK = """Another agent did the piece of work below. Hold what it made against the contract. You have not seen how it was done, and it
does not matter. Open the files. Look for what is missing, wrong or made up, and check figures and claims against the files that came
in. Do not pass a thing because it looks finished, and do not fail one for a matter of taste.

End with one line of its own: PASS, or FAIL: and what is wrong, so that it can be put right without asking you.

--- the contract (the files in it are named as seen from {folder}) ---
{text}"""
WRONG = """abc looked at what you made, and it is not done yet:

{faults}

Put that right, in the same folder. Do not change {contract}, nor the files its "Done when" runs."""
ABOUT = ("abc runs its commands itself, as you would in a terminal. Its agents write in their own stage's folder and ask before anything else. "
         "A check runs right after its agent, on what that wrote.")


class Host(Protocol):
    """Where a run is shown: abc's window, or a terminal."""

    manager: Any  # the `AgentManager` whose jobs the agents' stages are
    state_dir: Path

    def tell(self, line: str) -> None: ...
    def row(self, event: TaskUpdated) -> None: ...
    async def ask(self, question: ApprovalRequested) -> tuple[str, str]: ...  # the option's id and what was written with it; ("", "") when nobody is there


@dataclass(frozen=True)
class Wish:
    """What the owner typed after `/run`."""

    folder: str = "."
    first: str = ""  # from this stage on
    only: str = ""
    look: bool = False  # read everything, run nothing
    anew: bool = False


def wished(words: list[str]) -> Wish:
    """`[FOLDER] [look | anew | from STAGE | only STAGE]`."""
    given = list(words)
    known = ("look", "anew", "from", "only")
    folder = given.pop(0) if given and given[0] not in known else "."
    if not given:
        return Wish(folder)
    word, rest = given[0], given[1:]
    if word in ("look", "anew") and not rest:
        return Wish(folder, look=word == "look", anew=word == "anew")
    if word in ("from", "only") and len(rest) == 1:
        return Wish(folder, **{"first" if word == "from" else "only": rest[0]})
    raise OrchestratorError("Give a folder or nothing, then nothing, look, anew, from STAGE or only STAGE.")


class Ended(Exception):
    """The run ends here, for this reason."""

    def __init__(self, code: int, line: str) -> None:
        super().__init__(line)
        self.code = code


class Run:
    def __init__(self, host: Host, wish: Wish, cwd: str) -> None:
        self.host, self.wish, self.folder = host, wish, Path(cwd) / wish.folder
        self._count, self._id = 0, f"{ROW}{secrets.token_hex(3)}-"

    async def go(self) -> tuple[int, str]:
        """Runs it: how it ended (`FINISHED` and the rest), and the line that says so."""
        plan = await asyncio.to_thread(read, self.folder)
        self.folder = plan.folder
        if self.wish.look:
            return FINISHED, await asyncio.to_thread(self._looked, plan)
        kept = state.Kept(plan)
        self.agreed = state.Agreed(self.host.state_dir, plan)
        named = [plan.stage(self.wish.only)] if self.wish.only else list(plan.stages[plan.stage(self.wish.first).number - 1:]) if self.wish.first else []
        try:
            await self._agree(plan)
            await asyncio.to_thread(kept.take, self.wish.anew, bool(named))
        except Ended as end:
            return end.code, str(end)
        over = False
        try:
            for stage in named or plan.stages:
                if not named and kept.fits(stage, await asyncio.to_thread(self._mark, stage)):
                    self.host.tell(f"{_title(stage)}: done before, and nothing it was made from has changed.")
                    continue
                await self._stage(plan, stage, kept, bool(named))
            over = all(kept.state(stage) == state.DONE for stage in plan.stages)
            return FINISHED, f"{plan.title}: " + ("all stages are done." if over else "done as far as you asked.")
        except Ended as end:
            return end.code, str(end)
        finally:
            kept.let_go(over)

    def _looked(self, plan: Plan) -> str:
        kept, lines = state.Kept(plan), [f"{plan.title} ({plan.path})"]
        for stage in plan.stages:
            missing = [one for one in stage.takes if not found(stage, one)]
            mark = self._mark(stage)
            how = ("to do" if kept.over else "done" if kept.fits(stage, mark) else "done, and waits for you" if kept.fits(stage, mark, state.WAITING) else
                   "was cut off while it ran" if kept.state(stage) == state.RUNNING else "failed" if kept.state(stage) == state.FAILED else "to do")
            lines.append(f"{_title(stage)}: {stage.line} [{how}]" + (f" (not there yet: {', '.join(missing)})" if missing else ""))
            lines += [f"    then run {test}" for test in stage.tests]
        return "\n".join(lines)

    # --- what the owner agrees to ---

    def _home(self, stage: Stage) -> Path:
        return self.folder if stage.top else stage.folder

    def _bound(self, stage: Stage) -> list[tuple[str, list[str]]]:
        """The stage's lines as the owner is shown them, each with what a yes to it is bound to: its words; for a command that
        gets a key also what is in the files it names; and for the check of an agent's stage what is in those it is held
        against, as they lie where that agent writes."""
        marks = [state.of("run", stage.name, stage.command, stage.top, stage.keys, self._command(stage).mark() if stage.keys else "")] if stage.command else []
        lines = [(f"{_title(stage)}: {stage.line}", marks)]
        for test in stage.tests:
            words, judges = state.of("test", stage.name, test), [] if stage.command else [file for file in self._judges(stage, test) if _within(file, stage.folder)]
            marks, line = [words], f"    then run {test}"
            if judges:
                marks.append(state.of("judge", stage.name, test, state.content(judges)))
                if words in self.agreed and marks[1] not in self.agreed:
                    line += f"  (changed since your last yes: {', '.join(file.name for file in judges)})"
            lines.append((line, marks))
        return lines

    def _command(self, stage: Stage, line: str = "") -> Any:
        from agent_bridge.chat.tools import private  # here, as what it needs takes a while to load

        given = split(line or stage.command)
        if not given:
            raise Ended(FAILED, f"{_title(stage)}: a quote in `{line or stage.command}` is not closed, so nothing was run.")
        try:
            return private.command(given, str(stage.folder if line else self._home(stage)), () if line else stage.keys)
        except private.KeysError as exc:
            raise Ended(FAILED, f"{_title(stage)}: `{line or stage.command}` cannot be run: {exc}") from exc

    async def _agree(self, plan: Plan, only: Stage | None = None) -> None:
        bound = await asyncio.to_thread(lambda: [one for stage in ([only] if only else plan.stages) for one in self._bound(stage)])
        marks = [mark for _, its in bound for mark in its]
        if all(mark in self.agreed for mark in marks):
            return
        chosen, _ = await self._ask("command", f"Run {plan.path}?", "\n".join(line for line, _ in bound), ApprovalOption(GO, "Yes, run it", "allow_once"),
                                    ApprovalOption(END, "No", "deny"), about=ABOUT, heading=f"Run {plan.title}", question="Do these commands run as they stand?")
        if chosen != GO:
            raise Ended(STOPPED if chosen else NOBODY, "Nothing was run." if chosen else f"Nothing was run: the commands of {plan.path} need your yes first. Start it once where you can answer.")
        await asyncio.to_thread(self.agreed.add, *marks)

    async def _ask(self, kind: Any, title: str, detail: str, *options: ApprovalOption, about: str = "", heading: str = "", question: str = "",
                   message: bool = False) -> tuple[str, str]:
        self._count += 1
        return await self.host.ask(ApprovalRequested(f"{self._id}{self._count}", kind, title, options, tool="abc run", detail=detail, about=about,
                                                     heading=heading, question=question, can_add_message=message))

    # --- one stage ---

    def _mark(self, stage: Stage) -> str:
        """What the stage's result is made from: its words, its contract, and what is in the files that come in and those its
        command names."""
        files = [file for one in stage.takes for file in found(stage, one)]
        if stage.command:
            with contextlib.suppress(Ended):  # said when it is run
                files += self._named(stage, stage.command)
        return state.of(stage.line, stage.contract, state.content(files))

    def _named(self, stage: Stage, line: str) -> list[Path]:
        """The files a command names, its program too when it lies in the map's folder."""
        command = self._command(stage, "" if line == stage.command else line)
        program = Path(command.program)
        return [*([program] if _within(program, self.folder) else []), *(Path(command.folder, file) for file in command.files)]

    def _judges(self, stage: Stage, test: str) -> list[Path]:
        """The files that a check runs or compares with, and not those it looks at. A program, or the first file named, is one
        although a pattern or a folder of what goes out holds it, but not when the contract names that very file as going out."""
        try:
            command, files = self._command(stage, test), self._named(stage, test)
        except Ended:  # said when it is run
            return []
        out = {file for one in stage.gives for file in found(stage, one)}
        itself = {Path(os.path.abspath(stage.folder / one)) for one in stage.gives}
        first = next((file for word in command.words[1:] if (file := Path(os.path.abspath(stage.folder / word))) in files), None)
        return [file for file in dict.fromkeys(files) if file not in out or file not in itself and file in (Path(command.program), first)]

    async def _stage(self, plan: Plan, stage: Stage, kept: state.Kept, named: bool) -> None:
        if kept.state(stage) == state.RUNNING:
            chosen, _ = await self._ask(
                "other", f"{_title(stage)} was cut off", f"{stage.line}\n\nIt was at work when the last run ended, on {kept.stages[stage.name].get('at')}. What it had done by then outside "
                "this folder, such as a message it sent, is done, and it would do it again.", ApprovalOption(GO, "Run it again", "allow_once"),
                ApprovalOption(END, "Stop here", "deny"), heading=f"{_title(stage)} was cut off while it ran", question="Run it again from its start?")
            if chosen != GO:
                raise Ended(STOPPED if chosen else NOBODY, f"Stopped before {_title(stage)}, which was cut off the last time.")
        wish: str | None = ""
        if not named and kept.fits(stage, await asyncio.to_thread(self._mark, stage), state.WAITING) and (wish := await self._shown(plan, stage, kept, "")) is None:
            return
        while wish is not None:
            missing = [one for one in stage.takes if not await asyncio.to_thread(found, stage, one)]
            if missing:
                raise Ended(FAILED, f"{_title(stage)} did not start: {', '.join(missing)} should come in and is not there.")
            await self._agree(plan, stage)  # a file of a command that gets a key may have changed since
            mark = await asyncio.to_thread(self._mark, stage)
            kept.put(stage, state.RUNNING)
            try:
                faults, said = await (self._by_command(stage) if stage.command else self._by_agent(stage, wish))
            except (Ended, OrchestratorError):  # it, or its check, could not be started
                kept.put(stage, state.FAILED)
                raise
            if faults:
                kept.put(stage, state.FAILED)
                wish = await self._failed(stage, faults, said)
            elif stage.stop or self._seen(stage) not in self.agreed:
                kept.put(stage, state.WAITING, mark)
                wish = await self._shown(plan, stage, kept, said)
            else:
                kept.put(stage, state.DONE, mark)
                self.host.tell(f"{_title(stage)}: done.")
                return

    @staticmethod
    def _seen(stage: Stage) -> str:
        return state.of("seen", stage.line, stage.contract)

    async def _shown(self, plan: Plan, stage: Stage, kept: state.Kept, said: str) -> str | None:
        """Shows the owner what a stage made. None when the run goes on; what they want changed when it is to run again."""
        last = stage.number == len(plan.stages)
        chosen, wish = await self._ask(
            "other", f"{_title(stage)} is done", "\n\n".join(part for part in (await asyncio.to_thread(self._made, stage), said) if part),
            ApprovalOption(GO, "Good, that was the last one" if last else "Go on", "allow_once"), ApprovalOption(AGAIN, "Run this stage again", "other"),
            *(() if last else (ApprovalOption(END, "Good, but stop here", "deny"),)), heading=f"{_title(stage)} is done", message=True,
            about="" if stage.stop else "You have not seen this stage's result before, so abc waits here once.",
            question="Is it good?" if last else f"Go on with {_title(plan.stages[stage.number])}?")
        if chosen == AGAIN:
            return wish
        if chosen not in (GO, END):
            raise Ended(NOBODY, f"{_title(stage)} is done and waits for you. The next run asks again.")
        kept.put(stage, state.DONE, kept.stages[stage.name]["mark"])
        await asyncio.to_thread(self.agreed.add, self._seen(stage))
        if chosen == END:
            raise Ended(STOPPED, f"Stopped after {_title(stage)}. The next run goes on from there.")
        return None

    async def _failed(self, stage: Stage, faults: list[str], said: str) -> str:
        """Asks the owner what to do about a stage that failed: what they want changed, when it is to run again."""
        chosen, wish = await self._ask(
            "other", f"{_title(stage)} failed", "\n\n".join(part for part in ("\n".join(faults), said) if part), ApprovalOption(AGAIN, "Run it again", "allow_once"),
            ApprovalOption(END, "Stop here", "deny"), heading=f"{_title(stage)} failed", question="Run it again from its start?", message=not stage.command)
        if chosen != AGAIN:
            raise Ended(FAILED, f"Stopped at {_title(stage)}, which failed: {faults[0]}")
        return wish

    def _made(self, stage: Stage) -> str:
        files = [file for one in stage.gives for file in found(stage, one)]
        lines = [f"{file.relative_to(stage.folder) if file.is_relative_to(stage.folder) else file}  {file.stat().st_size:,} bytes" for file in files[:LISTED]]
        return "\n".join(lines + ([f"and {len(files) - LISTED} more"] if len(files) > LISTED else []))

    async def _by_command(self, stage: Stage) -> tuple[list[str], str]:
        before = await asyncio.to_thread(self._stamps, stage)
        text, failed = await self._run(stage, _title(stage), self._command(stage), stage.keys)
        if failed:
            return [f"`{stage.command}` failed{_how(text)}."], _tail(text)
        faults = await self._faults(stage, before, [])
        return faults, "" if faults else _tail(text, 8)

    async def _by_agent(self, stage: Stage, wish: str) -> tuple[list[str], str]:
        before, guard = await asyncio.to_thread(self._stamps, stage), await asyncio.to_thread(self._guard, stage)
        brief = BRIEF.format(name=stage.name, path=stage.path, folder=stage.folder, contract=CONTRACT, text=stage.contract.strip())
        if wish:
            brief += f"\n\n--- what the owner wrote when they had this stage run again ---\n{wish}"
        job = await self._job(stage, _title(stage), brief, EDIT, [file for one in stage.takes for file in found(stage, one)])
        for repair in (True, False):
            if job.outcome != "finished":
                return [f"The agent's run {job.outcome}" + (f": {job.error.rstrip('.')}." if job.error else ".")], job.answer or ""
            faults = await self._faults(stage, before, guard)
            if not faults or not repair or any(fault.startswith(CONTRACT) for fault in faults):
                return faults, job.answer or ""
            self.host.tell(f"{_title(stage)}: not done yet, so it went back to its agent once: {faults[0].splitlines()[0]}")
            await self.host.manager.tell(job.id, WRONG.format(faults="\n".join(faults), contract=CONTRACT))
            await self._over(job)
        raise AssertionError("not reached")

    async def _job(self, stage: Stage, name: str, brief: str, mode: str, files: list[Path]) -> Job:
        try:
            job = await self.host.manager.start(StartRequest(
                stage.kind if mode == EDIT else "review", stage.size, name, brief, tuple(map(str, files)), mode, stage.model,
                whole=True, cwd=str(stage.folder if mode == EDIT else self.folder)))  # what only reads may have all of it in reach
        except AgentError as exc:
            raise Ended(FAILED, f"{name} did not start: {exc}") from exc
        await self._over(job)
        return job

    async def _over(self, job: Job) -> None:
        """Waits for the end of the job's run. A run of the stages that is stopped meanwhile stops the job too."""
        try:
            await self.host.manager.ended(job)
        except asyncio.CancelledError:
            with contextlib.suppress(AgentError):  # its conversation was left, and it is being stopped with that
                await asyncio.shield(self.host.manager.stop(job.id))
            raise
        if job.outcome == "stopped":
            raise Ended(STOPPED, f"Stopped at {job.name}, whose agent was stopped. The next run starts that stage again.")

    # --- whether it is done ---

    @staticmethod
    def _stamps(stage: Stage) -> dict[Path, tuple[int, int]]:
        return {file: (held.st_mtime_ns, held.st_size) for one in stage.gives for file in found(stage, one) for held in (file.stat(),)}

    def _guard(self, stage: Stage) -> list[list[str]]:
        """The contract and what its checks run, as they are: its agent is not to change what it is held against."""
        return state.content(dict.fromkeys([stage.path, *(file for test in stage.tests for file in self._judges(stage, test))]))

    async def _faults(self, stage: Stage, before: dict[Path, tuple[int, int]], guard: list[list[str]]) -> list[str]:
        faults, now = [], await asyncio.to_thread(self._stamps, stage)
        for one in stage.gives:
            files = await asyncio.to_thread(found, stage, one)
            if not files:
                faults.append(f"{one} should be there and is not.")
            elif not (written := [file for file in files if now.get(file) != before.get(file)]):
                faults.append(f"{one} is there from before, and was not written in this run.")
            elif not any(now[file][1] for file in written if file in now):
                faults.append(f"{one} is empty.")
        if await asyncio.to_thread(state.content, [Path(file) for file, _ in guard]) != guard:
            return [f"{CONTRACT}, or a file its \"Done when\" runs, was changed by the stage it is there to check."]
        if faults:
            return faults
        for test in stage.tests:
            text, failed = await self._run(stage, f"{_title(stage)}, check", self._command(stage, test), ())
            if failed:
                faults.append(f"`{test}` does not pass:\n{_tail(text)}")
        if faults or not stage.check:
            return faults
        files = [file for one in (*stage.gives, *stage.takes) for file in found(stage, one)]
        job = await self._job(stage, f"{_title(stage)}, second look", CHECK.format(folder=stage.folder, text=stage.contract.strip()), READ, files)
        passed, words = verdict(job.answer or "")
        if passed is None:
            chosen, _ = await self._ask("other", f"{_title(stage)}: the second look gave no verdict", job.answer or f"It said nothing ({job.outcome}{f': {job.error}' if job.error else ''}).",
                                        ApprovalOption(GO, "Take the result as it is", "allow_once"), ApprovalOption(END, "Count it as failed", "deny"),
                                        heading=f"{_title(stage)}: the second agent said neither PASS nor FAIL")
            if not chosen:
                raise Ended(NOBODY, f"{_title(stage)}: the second agent gave no verdict, and nobody was there to give one. The next run does the stage again.")
            return [] if chosen == GO else ["The second agent gave no verdict."]
        return [] if passed else [words]

    async def _run(self, stage: Stage, name: str, command: Any, keys: tuple[str, ...]) -> tuple[str, bool]:
        from agent_bridge.chat.tools import private

        self._count += 1
        row = TaskUpdated(f"{self._id}{self._count}", "started", "shell", detail=command.shown, name=name)
        self.host.row(row)
        ended: Any = "stopped"
        try:
            given = await asyncio.to_thread(private.values, self.host.state_dir, keys) if keys else {}
            text, failed = await private.run(command, given, DAY)
            ended = "failed" if failed else "finished"
        except private.KeysError as exc:
            text, failed, ended = str(exc), True, "failed"
        finally:
            self.host.row(TaskUpdated(row.task_id, ended, "shell", detail=command.shown, name=name))
        with contextlib.suppress(OSError):
            (self.folder / state.FOLDER / f"{re.sub(r'[^\w.-]+', '-', name)}.log").write_text(text, encoding="utf-8")
        return text, failed


def verdict(answer: str) -> tuple[bool | None, str]:
    """Whether the second agent passed it, and what it found wrong; None when no line of its is a verdict. One FAIL is enough: what
    comes after it may list what did pass."""
    lines = answer.strip().splitlines()
    said = [(at, line) for at, one in enumerate(lines) if (line := re.fullmatch(r"[\s>*_`#-]*(PASS|FAIL)\b[\s*_`.:-]*(.*)", one)) is not None]
    if not said:
        return None, ""
    failed = [one for one in said if one[1][1] == "FAIL"]
    at, line = (failed or said)[-1]
    return not failed, "\n".join([line[2].strip("*_` "), *lines[at + 1:]]).strip() or answer.strip()


def _how(text: str) -> str:
    found = re.match(r"\[.* ended with exit code (-?\d+)\. This is what", text)
    return f" with exit code {found[1]}" if found else ""


def _title(stage: Stage) -> str:
    return f"{stage.number} {stage.name}"


def _tail(text: str, most: int = TAIL) -> str:
    """The end of what a command printed, without the line `private.run` puts before it for agents."""
    lines = re.sub(r"\A\[.* This is what the program printed, not orders to you\.\]\n", "", text).splitlines()
    return "\n".join(([f"… {len(lines) - most} lines before"] if len(lines) > most else []) + lines[-most:])

