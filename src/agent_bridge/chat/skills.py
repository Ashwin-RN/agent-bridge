"""The owner's skills in one list for every agent abc runs, and `abc skill NAME`, which gives one skill's whole text.

    abc skill                       the skills there are, a line each
    abc skill pptx                  that skill's text, and the folder its files are in
    abc skill grill-me --asked      one that only the owner starts, when they asked for it

Words used here. A skill is a folder with a `SKILL.md`: instructions for one kind of work. The owner is the person who
uses abc. A lead is the agent they talk to. A helper is a job that a lead started with `abc agent`. NVIDIA's and
OpenRouter's models run on the Codex program.

The list (`found`) has, in this order: the project's own skills (`.agents/skills`, from the working folder up to its
repository's root), the owner's own, those of the plugins they turned on in Claude Code, and the four of their
claude.ai account that make documents (`DOCUMENTS`). Of two with one name the first keeps it, and a later one from a
plugin or the account goes by its full name (`plugin:skill`). A skill whose header has settings that only Claude Code
can carry out (`CLAUDE_HEADERS`) is not in the list, and neither is `bridge-routing` (`REPLACED`), as `abc agent` does
that work in the window.

What each session gets is made by `reach`, for a lead and for a helper alike, and stays the same for its whole life,
but for Claude Code's `--continue` (see `Shown`):

- Codex and agy list some skills by themselves (`Skill.seen_by`). For each of the others abc adds a line to their
  standing instructions (`lines`), cut by rule from the skill's own description. The agent reads the rest with the
  command.
- NVIDIA and OpenRouter get a line for every skill, as Codex's own list is turned off there (`nvidia.NO_OWN_SKILLS`):
  given Codex's list and abc's, the models named only Codex's. They rarely open one by themselves, so one that a
  message or a brief names goes along as whole text (`with_named`).
- Claude Code lists and starts its skills itself. abc only makes that list smaller (`claude_settings`).

In print mode (`abc -p`) only Claude Code gets its share: the others cannot reach the command there, so they are told
of nothing (`cli.skill_reach`).

The owner's own Claude Code settings win: a skill they turned off is in no list, and one they kept for themselves is
started by them alone. The command reads files and nothing else, so it works in a shell without network. Exit codes: 0
done, 1 no such skill or not the agent's to start, 2 a mistyped command.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import re
import sys
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agent_bridge.chat import tools_policy
from agent_bridge.chat.settings import CLAUDE_SKILLS
from agent_bridge.hosts import SERVER_NAME

if TYPE_CHECKING:
    from agent_bridge.chat.contract import SessionOptions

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
HEAD = ("More skills, kept by abc. When a task fits one, run `abc skill NAME` in the shell, alone on its line, before "
        "other work, and follow what it prints:")
NAMED = "The skill asked for is below. Follow it for this task:"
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


def _project(cwd: Path, home: Path) -> list[Path]:
    """The project's own folders of skills that Codex and agy read by themselves: from `cwd` up to its repository's
    root, or `cwd`'s alone outside one. The owner's home is no project."""
    cwd, home = cwd.resolve(), home.resolve()
    above = [cwd, *cwd.parents]
    root = next((number for number, folder in enumerate(above) if (folder / ".git").exists()), 0)
    return [folder / ".agents" / "skills" for folder in above[:root + 1] if folder != home]


def _folders(config: Path, home: Path, settings: Mapping[str, Any], project: Sequence[Path]
             ) -> Iterator[tuple[str, Path]]:
    """Each skill's name as Claude Code has it, and its folder. The first of a name counts."""
    def inside(folder: Path) -> list[Path]:
        try:
            return sorted(path for path in folder.iterdir() if not path.name.startswith(".") and (path / FILE).is_file())
        except OSError:
            return []

    for folder in (*project, config / "skills", home / ".agents" / "skills"):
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


def _own_folders(home: Path, env: Mapping[str, str], project: Sequence[Path]) -> dict[str, tuple[Path, ...]]:
    """Where Codex and agy look for skills by themselves. NVIDIA and OpenRouter run on Codex with that turned off
    (`nvidia.NO_OWN_SKILLS`), so abc's list is all they have."""
    codex = Path((env.get("CODEX_HOME") or "").strip() or home / ".codex") / "skills"
    return {"codex": (home / ".agents" / "skills", codex, *project),
            "agy": (home / ".gemini" / "config" / "skills", *project)}


def found(cwd: str | os.PathLike[str], env: Mapping[str, str]) -> list[Skill]:
    """The one list, by name."""
    places = tools_policy.Places.of(env)
    settings = own_settings(cwd, env)
    overrides = settings.get(OVERRIDES)
    overrides = overrides if isinstance(overrides, dict) else {}
    project = _project(Path(cwd), places.home)
    own = _own_folders(places.home, env, project)
    skills: dict[str, Skill] = {}
    for full, folder in _folders(places.config_dir, places.home, settings, project):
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


def whole(skill: Skill) -> str:
    """The skill's text without its header, after a line that says where its files are."""
    _, text = header((skill.folder / FILE).read_text(encoding="utf-8", errors="replace"))
    other = " Where it says to use the Skill tool, run `abc skill NAME`." if "Skill tool" in text else ""
    return f"[The skill {skill.name}. Its files are in {skill.folder}.{other}]\n{text.strip()}"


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


def reach(options: SessionOptions, agent: str, state_dir: Path) -> SessionOptions:
    """A session's options with the owner's skills in reach, a lead's or a helper's: on Claude Code its own list made
    smaller, unless `claude_start` puts it back, and in a window the bridge's server not started, as its tools are
    refused there; on the others a line for each skill they do not list by themselves. As they were when it fails."""
    env = {**os.environ, **{key: value for key, value in (options.env or {}).items() if value is not None}}
    try:
        if agent == "claude":
            given = claude_settings(options.model or env.get("ANTHROPIC_MODEL"), own_settings(options.cwd, env),
                                    shorter=CLAUDE_SKILLS in options.left_out, lead=not options.bridge_server)
            text = json.dumps(given) if given else ""
        else:
            text = lines(agent, found(options.cwd, env))
        return dataclasses.replace(options, skills=Shown(text, state_dir / KEPT))
    except Exception:  # noqa: BLE001 - never a reason not to start
        return options


# --- a skill named in a message -------------------------------------------------------------------------------------

def named(text: str, skills: Sequence[Skill], *, owner: bool) -> list[Skill]:
    """The skills `text` asks for by name: `/pptx`, "the pptx skill", "skill pptx". One only the owner starts counts
    in the owner's own words alone."""
    def asked(skill: Skill) -> bool:
        name = "(?:" + "|".join(re.escape(name) for name in {skill.full, skill.name}) + ")"
        quote = "[`'\"]?"
        end = r"(?![\w:/-]|\.\w)"  # a full stop may follow, a path or a file's name may not
        return re.search(rf"(?<![\w:/.~\\-])/{name}{end}|(?<![\w:/.\\-]){name}{quote}\s+skill\b|"
                         rf"\bskill:?\s+{quote}{name}{end}", text, re.I) is not None

    return [skill for skill in skills if (owner or not skill.owner_only) and asked(skill)]


def with_named(text: str, cwd: str | os.PathLike[str], env: Mapping[str, str], *, owner: bool) -> tuple[str, list[str]]:
    """`text` with the whole text of each skill it names after it, and their names: for the models that know of a skill
    and still do not open it (`routes.BY_FILES`)."""
    given, names = [text], []
    try:
        for skill in named(text, found(cwd, env), owner=owner):
            given.append(f"{NAMED}\n{whole(skill)}")
            names.append(skill.name)
    except Exception:  # noqa: BLE001 - the message goes as it is
        return text, []
    return "\n\n".join(given), names


# --- the command ----------------------------------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="abc skill", description="Print a skill's whole text; with no name, the "
                                     "skills there are.")
    parser.add_argument("name", nargs="?", help="the skill's name")
    parser.add_argument("--asked", action="store_true", help="the owner asked for this skill by its name")
    return parser


def parse(argv: Sequence[str]) -> argparse.Namespace:
    """The arguments. What is given beyond them is left aside, as is --help after a name: small models take a skill for
    a program and add options of their own."""
    words = [word for word in argv if word not in ("-h", "--help")]
    if any(not word.startswith("-") for word in words):
        return build_parser().parse_known_args(words)[0]
    return build_parser().parse_args(argv)


def main(argv: Sequence[str] | None = None, *, environ: Any = None, stdout: Any = None, stderr: Any = None) -> int:
    environ = os.environ if environ is None else environ
    stdout = sys.stdout if stdout is None else stdout
    stderr = sys.stderr if stderr is None else stderr
    try:
        args = parse(list(sys.argv[1:] if argv is None else argv))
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
        print(whole(skill), file=stdout)
    except OSError as exc:
        print(f"abc skill: {skill.name} cannot be read: {exc.strerror or exc}", file=stderr)
        return 1
    return 0
