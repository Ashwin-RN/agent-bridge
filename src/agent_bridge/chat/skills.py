"""The owner's skills in one list for every agent abc runs, and `abc skill NAME`, which gives one skill's whole text.

    abc skill                       the skills there are, a line each
    abc skill pptx                  that skill's text, and the folder its files are in
    abc skill grill-me --asked      one that only the owner starts, when they asked for it

A skill is a folder with a `SKILL.md`. The list (`found`) has the owner's own, those of the plugins they turned on in
Claude Code, and the four of their claude.ai account that make documents (`DOCUMENTS`). Each knows which agents list it
by themselves (`Skill.seen_by`): the others are told of it in a line of abc's standing instructions (`Shown`), cut by
rule from its own description, and read the rest with the command. A skill whose header has settings that only Claude
Code can carry out (`CLAUDE_HEADERS`) is left to Claude Code.

Claude Code lists and starts its skills itself. abc only makes that list smaller (`claude_settings`).

The owner's own Claude Code settings win: a skill they turned off is in no list, and one they kept for themselves is
started by them alone. The command reads files and nothing else, so it works in a shell without network. Exit codes: 0
done, 1 no such skill or not the agent's to start, 2 a mistyped command.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent_bridge.chat import tools_policy
from agent_bridge.hosts import SERVER_NAME

FILE = "SKILL.md"
ACCOUNT = "synced"  # the folder among the skills where Claude Code keeps those of the claude.ai account
ACCOUNT_NAME = "anthropic-skills"  # and what it puts before their names
# The account's skills that other agents get too, each with a line of abc's own where the rule's would start it for
# work that does not need it: with the rule's, Codex opened xlsx to answer a question about a CSV file.
DOCUMENTS = {"docx": "", "pdf": "", "pptx": "",
             "xlsx": "Create, change or repair a spreadsheet file (.xlsx, .csv). Not for a question that reading the "
                     "file answers."}
REPLACED = frozenset({"bridge-routing"})  # teaches the bridge's `run`, which `abc agent` stands in for in a window
CLAUDE_HEADERS = ("allowed-tools", "context", "agent", "hooks")
LINE_CHARS = 110
HEAD = ("More skills, kept by abc. When a task fits one, run `abc skill NAME` in the shell before other work, and "
        "follow what it prints:")
KEPT = "skills"  # in the state folder: what each session was told, by its id

# Claude Code's skills for what abc's window has not, or does its own way: phone widgets, the desktop app's browser and
# screen control, claude.ai's own documents and briefs, and Claude Code's own loops, workflows and key settings. They
# leave the list the model reads; the owner can still type their names.
NOT_IN_WINDOW = ("loop", "workflow-authoring", "keybindings-help", "claude-approvals",
                 *(f"{ACCOUNT_NAME}:{name}" for name in (
                     "android-widget-builder", "iphone-widget-builder", "built-in-browser", "chrome-browser",
                     "computer-use", "docs", "google-workspace", "morning", "import-memory")))
OWNER_ONLY = "user-invocable-only"  # Claude Code's word for a skill the owner can type and the model does not see
OFF = "off"
OVERRIDES, DESCRIPTION_CHARS = "skillOverrides", "skillListingMaxDescChars"
_OPUS = re.compile(r"(?:^|-)opus(?:$|[-\[])")

_KEY = re.compile(r"([A-Za-z][\w-]*):(?:\s+(.*))?$")
_SESSION = re.compile(r"[\w-]{1,100}")


@dataclass(frozen=True)
class Skill:
    name: str  # its folder's, or `full` where another skill has that one already
    full: str  # as Claude Code names it: `plugin:skill`, `anthropic-skills:skill`, or the folder's
    folder: Path
    line: str
    owner_only: bool  # only the owner starts it: no agent is told of it
    seen_by: frozenset[str]  # the agents that list it by themselves


def header(text: str) -> tuple[dict[str, str], str]:
    """The fields of a SKILL.md's header, each value on one line, and the text below the header."""
    text = text.removeprefix("\ufeff").replace("\r\n", "\n")
    match = re.match(r"---[ \t]*\n(.*?)\n---[ \t]*(?:\n|\Z)", text, re.S)
    if match is None:
        return {}, text
    fields: dict[str, list[str]] = {}
    key = None
    for line in match[1].split("\n"):
        if (start := _KEY.match(line)) is not None:
            key = start[1].lower()
            fields[key] = [start[2] or ""]
        elif key is not None and line[:1] in (" ", "\t", "-"):
            fields[key].append(line)
    return {key: _value(lines) for key, lines in fields.items()}, text[match.end():]


def _value(lines: Sequence[str]) -> str:
    if re.fullmatch(r"[>|][+-]?\d*\s*", lines[0]):
        lines = lines[1:]
    elif len(lines) == 1 and lines[0][:1] not in ("'", '"'):
        lines = [re.sub(r"(?:^|\s)#.*", "", lines[0])]  # a comment
    value = " ".join(" ".join(lines).split())
    if len(value) > 1 and value[0] == value[-1] == "'":
        return value[1:-1].replace("''", "'")
    if len(value) > 1 and value[0] == value[-1] == '"':
        try:
            return str(json.loads(value))
        except ValueError:
            return value[1:-1]
    return value


def short(description: str) -> str:
    """A description's first sentence, or all of it when that says next to nothing, cut at a word."""
    text = " ".join(description.split())
    first = re.split(r"(?<=[.])\s", text, maxsplit=1)[0]
    text = first if len(first) > 25 else text
    return text if len(text) <= LINE_CHARS else text[:LINE_CHARS].rsplit(" ", 1)[0]


def own_settings(cwd: str | os.PathLike[str], env: Mapping[str, str]) -> dict[str, Any]:
    """What the owner's Claude Code settings say, all their files taken together as Claude Code ranks them: the
    managed ones last, as they win. An object in several of them (`skillOverrides`) is joined key by key."""
    sources = tools_policy._sources(Path(cwd), (), tools_policy.Places.of(env))
    managed = [source for source in sources if "managed" in source.name]
    merged: dict[str, Any] = {}
    for source in [*(source for source in sources if source not in managed), *managed]:
        for key, value in (source.data.items() if isinstance(source.data, dict) else ()):
            before = merged.get(key)
            merged[key] = {**before, **value} if isinstance(before, dict) and isinstance(value, dict) else value
    return merged


def _folders(config: Path, home: Path, settings: Mapping[str, Any]) -> Iterator[tuple[str, Path]]:
    """Each skill's name as Claude Code has it, and its folder. The first of a name counts."""
    def inside(folder: Path) -> list[Path]:
        try:
            return sorted(path for path in folder.iterdir() if not path.name.startswith(".") and (path / FILE).is_file())
        except OSError:
            return []

    for folder in (config / "skills", home / ".agents" / "skills"):
        yield from ((path.name, path) for path in inside(folder))
    enabled = settings.get("enabledPlugins")
    try:
        plugins = json.loads((config / "plugins" / "installed_plugins.json").read_text(encoding="utf-8"))["plugins"]
    except (OSError, ValueError, KeyError, TypeError):
        plugins = {}
    for plugin, installs in (plugins.items() if isinstance(plugins, dict) and isinstance(enabled, dict) else ()):
        if enabled.get(plugin) is not True:
            continue
        for install in installs if isinstance(installs, list) else ():
            if isinstance(install, dict) and install.get("scope") == "user" and install.get("installPath"):
                yield from ((f"{plugin.split('@')[0]}:{path.name}", path)
                            for path in inside(Path(install["installPath"]) / "skills"))
    try:
        accounts = sorted((config / "skills" / ACCOUNT).iterdir())
    except OSError:
        accounts = []
    for account in accounts:
        yield from ((f"{ACCOUNT_NAME}:{path.name}", path) for path in inside(account) if path.name in DOCUMENTS)


def _own_folders(home: Path, env: Mapping[str, str]) -> dict[str, tuple[Path, ...]]:
    """Where each agent other than Claude Code looks for skills by itself."""
    shared = home / ".agents" / "skills"  # Codex's, whichever provider it runs on
    codex = Path((env.get("CODEX_HOME") or "").strip() or home / ".codex") / "skills"
    return {"codex": (shared, codex), "nvidia": (shared,), "openrouter": (shared,),
            "agy": (home / ".gemini" / "config" / "skills",)}


def found(cwd: str | os.PathLike[str], env: Mapping[str, str]) -> list[Skill]:
    """The one list, by name."""
    places = tools_policy.Places.of(env)
    settings = own_settings(cwd, env)
    overrides = settings.get(OVERRIDES)
    overrides = overrides if isinstance(overrides, dict) else {}
    own = _own_folders(places.home, env)
    skills: dict[str, Skill] = {}
    for full, folder in _folders(places.config_dir, places.home, settings):
        name = full if folder.name in skills else folder.name
        if name in skills or name in REPLACED:
            continue
        try:
            fields, _ = header((folder / FILE).read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        said = overrides.get(full)
        if said == OFF or any(key in fields for key in CLAUDE_HEADERS):
            continue
        line = DOCUMENTS.get(full.removeprefix(f"{ACCOUNT_NAME}:"), "") if full != folder.name else ""
        owner_only = said == OWNER_ONLY or fields.get("disable-model-invocation", "").lower() == "true"
        seen_by = frozenset(agent for agent, folders in own.items()
                            if any((there / folder.name / FILE).is_file() for there in folders))
        skills[name] = Skill(name, full, folder, line or short(fields.get("description", "")), owner_only, seen_by)
    return [skills[name] for name in sorted(skills)]


# --- what a lead is told --------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Shown:
    """What an agent starts with for its skills (`SessionOptions.skills`): the lines on those it does not list, or on
    Claude Code its settings as JSON; empty when there is nothing to say. A session gets the same for its whole life,
    also when it is reopened after the skills changed or on another model: what changes in its start would make the
    whole conversation be read, and paid, anew. So what each got is kept by its id. Claude Code's `--continue` names no
    id, so there it is the list as it is now."""

    text: str
    folder: Path

    def of(self, session: str | None) -> str:
        """What `session` got; for a new one, or one abc has not kept, what it is now."""
        path = self._path(session)
        try:
            return path.read_text(encoding="utf-8") if path is not None else self.text
        except OSError:
            return self.text

    def keep(self, session: str | None) -> None:
        path = self._path(session)
        try:
            if path is not None and not path.exists():
                self.folder.mkdir(parents=True, exist_ok=True)
                path.write_text(self.text, encoding="utf-8")
        except OSError:
            pass  # reopened, it is told the list as it is then

    def _path(self, session: str | None) -> Path | None:
        return self.folder / f"{session}.txt" if session and _SESSION.fullmatch(session) else None


def lines(agent: str, skills: Sequence[Skill]) -> str:
    """The lines for `agent`: the skills it does not list by itself and may start. Empty when there are none."""
    told = [f"- {skill.name}: {skill.line}" for skill in skills if agent not in skill.seen_by and not skill.owner_only]
    return "\n".join([HEAD, *told]) if told else ""


# --- Claude Code's own list -----------------------------------------------------------------------------------------

def claude_settings(model: str | None, settings: Mapping[str, Any], *, shorter: bool, lead: bool) -> dict[str, Any]:
    """Claude Code's settings for one session of abc's, less whatever `settings`, the owner's own, decide. For a window's
    `lead` the bridge's server is not started. With `shorter`, its list of skills is smaller, by the model the chat
    starts on (`model`; None: the one `settings` name, and with none there, not Opus). On Opus every description is cut
    short, which it picks as well from; smaller models pick half as well from short ones, so there the skills that do
    not fit abc's window leave the list instead. Not both: together Opus missed more than with either. An owner who set
    how long descriptions are has decided on the list, and gets neither."""
    given: dict[str, Any] = {"deniedMcpServers": [{"serverName": SERVER_NAME}]} if lead else {}
    if not shorter:
        return given
    model = model or settings.get("model")
    names = tuple(REPLACED) if lead else ()
    if DESCRIPTION_CHARS not in settings:
        if isinstance(model, str) and _OPUS.search(model.lower()):
            given[DESCRIPTION_CHARS] = LINE_CHARS
        else:
            names += NOT_IN_WINDOW
    decided = settings.get(OVERRIDES)
    hidden = {name: OWNER_ONLY for name in names if not isinstance(decided, dict) or name not in decided}
    return {**given, **({OVERRIDES: hidden} if hidden else {})}


# --- the command ----------------------------------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="abc skill", description="Print a skill's whole text; with no name, the "
                                     "skills there are.")
    parser.add_argument("name", nargs="?", help="the skill's name")
    parser.add_argument("--asked", action="store_true", help="the owner asked for this skill by its name")
    return parser


def main(argv: Sequence[str] | None = None, *, environ: Any = None, stdout: Any = None, stderr: Any = None) -> int:
    environ = os.environ if environ is None else environ
    stdout = sys.stdout if stdout is None else stdout
    stderr = sys.stderr if stderr is None else stderr
    try:
        args = build_parser().parse_args(list(sys.argv[1:] if argv is None else argv))
    except SystemExit as exc:
        return int(exc.code or 0) if isinstance(exc.code, int) else 2
    skills = found(os.getcwd(), environ)
    if args.name is None:
        for skill in skills:
            print(f"{skill.name}: {skill.line}" + (" (only when the owner asks for it)" if skill.owner_only else ""),
                  file=stdout)
        return 0
    skill = next((skill for skill in skills if args.name in (skill.name, skill.full)), None)
    if skill is None:
        print(f"abc skill: there is no skill named {args.name}. `abc skill` lists them.", file=stderr)
        return 1
    if skill.owner_only and not args.asked:
        print(f"abc skill: only the owner starts {skill.name}. If they asked for it by name, run `abc skill "
              f"{skill.name} --asked`.", file=stderr)
        return 1
    try:
        _, text = header((skill.folder / FILE).read_text(encoding="utf-8", errors="replace"))
    except OSError as exc:
        print(f"abc skill: {skill.name} cannot be read: {exc.strerror or exc}", file=stderr)
        return 1
    other = " Where it says to use the Skill tool, run `abc skill NAME`." if "Skill tool" in text else ""
    print(f"[The skill {skill.name}. Its files are in {skill.folder}.{other}]\n{text.strip()}", file=stdout)
    return 0
