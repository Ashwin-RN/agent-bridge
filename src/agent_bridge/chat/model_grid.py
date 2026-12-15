"""The model picker's columns: every agent's models side by side, one column an agent, drawn in `ChoiceBox`.

The names come from the agents. The window's own column is what its session lists; another agent's is what that agent
listed when abc last had a session with it or last asked it (`remember`, `refreshed`, `remembered`:
`<state_dir>/chat/models.json`, names only; `fresh.py` asks), and opening the picker starts no CLI. A column with nothing remembered has one row, the agent's own default model.

In a column (`arrange`) the default comes first, then the agent's order, with Claude's families strongest first. A
model the agent itself calls legacy or of a previous generation, or of which the list holds a newer version of the same
family, is under "More models". Tab and Shift+Tab move between columns, Up and Down between models, Left and Right
between the levels the model offers, a number picks that row of the column, and letters jump to a model in any column
(a digit typed after them is part of the word: "gpt6"). Under `NARROW` characters one column is
drawn at a time, the others as tabs."""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from rich.cells import cell_len, set_cell_size
from textual.content import Content

from agent_bridge.chat import clicks, theme
from agent_bridge.chat.contract import ModelChoice
from agent_bridge.model_names import family, load, models_path

NARROW = 110
GAP = 2
ROWS = 9  # rows drawn of a column: the rest scrolls
TYPED_SECONDS = 1.0  # letters typed within this of each other are one word
# The modes that ask before an agent acts (or plan), by every agent's names, and the one an agent starts in when the
# window before it asked. Codex's and NVIDIA's `ask` lets work inside the project go unasked: they have none stricter.
ASKING = frozenset({"default", "acceptEdits", "accept-edits", "auto", "plan", "ask"})
ASK_MODE = {"claude": "default", "agy": "default", "codex": "ask", "nvidia": "ask"}
FAMILIES = ("fable", "opus", "sonnet", "haiku")  # strongest first; a family not named here keeps the agent's order
OWN_DEFAULT = ModelChoice("", "Its default model", "This agent's other models show here once abc has had a session with it")
_OLDER = re.compile(r"previous generation|\blegacy\b|\bdeprecated\b", re.IGNORECASE)


@dataclass(frozen=True)
class Move:
    """The window ends and abc opens again on another agent: the agent, the model and level picked (None: its own),
    the session whose conversation goes on there (None: a new chat), what was typed and not sent, and whether it
    asked."""

    agent: str
    model: str | None
    effort: str | None
    session: str | None
    draft: str = ""
    asks: bool = False  # the window asked before the agent acted: the next one starts in a mode that asks


@dataclass
class Column:
    """One agent: its route name, the name shown, its models as the agent lists them, the one in use or last used, the
    level in use, the agent's default, what is known of the plan ("36% left"), and why nothing can be picked."""

    agent: str
    title: str
    models: tuple[ModelChoice, ...] = ()
    current: str | None = None
    effort: str | None = None
    default: str | None = None
    plan: str = ""
    refused: str = ""
    efforts: tuple[str, ...] = ()  # for a model that lists none of its own
    here: bool = False  # the window's own agent
    moves: bool = True  # the conversation goes on there; else a pick starts a new chat
    more: bool = False  # the older models are shown
    at: int = 0
    shown: list[ModelChoice | None] = field(default_factory=list)  # None: the "More models" row


def _family(model: ModelChoice) -> tuple[str, tuple[int, ...]]:
    return family(model.label)


def arrange(models: Sequence[ModelChoice], default: str | None) -> tuple[list[ModelChoice], list[ModelChoice]]:
    """The models to show, in order, and the older ones."""
    newest: dict[str, tuple[int, ...]] = {}
    for model in models:
        words, version = _family(model)
        newest[words] = max(newest.get(words, ()), version)

    def older(model: ModelChoice) -> bool:
        words, version = _family(model)
        return model.id != default and (bool(_OLDER.search(model.description)) or version < newest[words])

    def rank(model: ModelChoice) -> int:
        words = _family(model)[0].split()
        if model.id == default:
            return -1
        return next((i for i, name in enumerate(FAMILIES) if name in words), len(FAMILIES))

    now = [model for model in models if not older(model)]
    if all(rank(model) < len(FAMILIES) for model in now):
        now.sort(key=rank)
    else:  # a list with other families in it (Codex, agy) keeps its own order, the default first
        # and agy's Orchestrators, pairs of its other models, last
        now.sort(key=lambda model: (model.id != default, "orchestrator" in model.label.lower()))
    return now, [model for model in models if older(model)]


def _cut(text: str, width: int) -> str:
    return text if cell_len(text) <= width else set_cell_size(text, width - 1) + "…"


class Grid:
    """The columns, what is selected in each, and their drawing. `pick` gives what Enter chose."""

    def __init__(self, columns: Sequence[Column], clock: Callable[[], float] = time.monotonic, *,
                 title: str = "Select model") -> None:
        self.columns = list(columns)
        self.title = title
        self.col = next((i for i, column in enumerate(self.columns) if column.here), 0)
        self._clock = clock
        self._typed, self._typed_at = "", 0.0
        self._levels: dict[tuple[int, str], str | None] = {}  # the level chosen with the arrows, by column and model
        for column in self.columns:
            if not column.models:
                column.models = (OWN_DEFAULT,)
            if column.current in [model.id for model in arrange(column.models, column.default)[1]]:
                column.more = True  # the model in use is in sight when the picker opens; "Fewer models" still hides it
            self._fill(column)
            wanted = column.current or column.default
            column.at = next((i for i, m in enumerate(column.shown) if m is not None and m.id == wanted), 0)

    @staticmethod
    def _fill(column: Column) -> None:
        now, older = arrange(column.models, column.default)
        column.shown = [*now, *([None] if older else []), *(older if column.more else [])]

    @property
    def column(self) -> Column:
        return self.columns[self.col]

    @property
    def model(self) -> ModelChoice | None:
        return self.column.shown[self.column.at]

    def levels(self) -> tuple[str, ...]:
        model = self.model
        return (model.efforts or self.column.efforts) if model is not None else ()

    def level(self) -> str | None:
        """The level shown for the selected model: the one chosen here, the one in use, the model's default."""
        model, levels = self.model, self.levels()
        if model is None or not levels:
            return None
        chosen = self._levels.get((self.col, model.id), self.column.effort)
        return chosen if chosen in levels else model.default_effort if model.default_effort in levels else None

    def key(self, key: str, character: str | None = None) -> bool:
        """Takes a key; False when it is not one of the picker's."""
        column = self.column
        if key in ("tab", "shift+tab"):
            self.col = (self.col + (1 if key == "tab" else -1)) % len(self.columns)
        elif key in ("up", "down"):
            column.at = (column.at + (1 if key == "down" else -1)) % len(column.shown)
        elif key in ("left", "right"):
            levels, level = self.levels(), self.level()
            if levels and self.model is not None:
                at = levels.index(level) if level in levels else -1 if key == "right" else len(levels)
                at = max(0, min(at + (1 if key == "right" else -1), len(levels) - 1))
                self._levels[(self.col, self.model.id)] = levels[at]
        elif character and character.isprintable() and not character.isspace():
            self._jump(character)
        else:
            return False
        return True

    def pick(self) -> tuple[Column, ModelChoice, str | None] | None:
        """What Enter chose. None when it opened or closed "More models", or the column cannot be picked from."""
        column, model = self.column, self.model
        if model is None:
            column.more = not column.more
            self._fill(column)
            return None
        return None if column.refused else (column, model, self.level())

    def number(self, digit: str) -> bool:
        """Selects the row of that number in this column; False when it has none, and while a word is being typed
        ("gpt6"): the digit is then part of the word."""
        at = int(digit) - 1
        if self._typing() or not 0 <= at < len(self.column.shown):
            return False
        self.column.at = at
        return True

    def _typing(self) -> bool:
        return bool(self._typed) and self._clock() - self._typed_at < TYPED_SECONDS

    def _jump(self, character: str) -> None:
        now = self._clock()
        self._typed = (self._typed if now - self._typed_at < TYPED_SECONDS else "") + character.lower()
        self._typed_at = now
        order = [self.col, *(i for i in range(len(self.columns)) if i != self.col)]
        for col in order:
            for at, model in enumerate(self.columns[col].shown):
                words = re.split(r"[\W_]+", model.label.lower()) if model is not None else []
                # from the start of any word, across the marks between words: "gpt6" finds "GPT-6.2-Sol"
                if any("".join(words[i:]).startswith(self._typed) for i in range(len(words))):
                    self.col, self.columns[col].at = col, at
                    return

    # --- drawing ---

    def draw(self, width: int) -> Content:
        wide = width >= NARROW
        parts: list[Any] = [(self.title, "bold"), "\n\n"]
        each = (width - GAP * (len(self.columns) - 1)) // len(self.columns) if wide else width
        if wide:
            drawn = [self._column(i, each) for i in range(len(self.columns))]
            for line in range(max(len(rows) for rows in drawn)):
                for i, rows in enumerate(drawn):
                    text, style = rows[line] if line < len(rows) else ("", "")
                    parts.append(clicks.row((set_cell_size(text, each), style), pick=self._place(i, line)))
                    if i < len(drawn) - 1:
                        parts.append(" " * GAP)
                parts.append("\n")
        else:
            for i, column in enumerate(self.columns):
                parts.append(clicks.row((column.title, f"bold {theme.ACCENT}" if i == self.col else theme.DIM),
                                        pick=("column", i)))
                parts.append("   " if i < len(self.columns) - 1 else "\n")
            for line, (text, style) in enumerate(self._column(self.col, each)[1:], 1):
                parts += [clicks.row((text, style), pick=self._place(self.col, line)), "\n"]
        parts += ["\n", *self._foot()]
        return Content.assemble(*parts)

    def _place(self, index: int, line: int) -> tuple[str, int] | tuple[str, int, int]:
        """What a drawn line of a column stands for: its title and plan for the column, a row for its model."""
        column = self.columns[index]
        at = max(0, min(column.at - ROWS + 1, len(column.shown) - ROWS)) + line - 2
        return ("model", index, at) if line >= 2 and at < len(column.shown) else ("column", index)

    def click(self, place: Sequence[Any]) -> bool:
        """A click: on a model it selects it, on an effort it takes that, on a title it goes to that agent. True when
        it is as Enter: on the model already selected, and on the line that shows more models."""
        what, *rest = place
        if what == "level":
            if self.model is not None:
                self._levels[(self.col, self.model.id)] = rest[0]
            return False
        before = (self.col, self.columns[self.col].at)
        self.col = rest[0]
        if what == "column":
            return False
        self.column.at = rest[1]
        return self.model is None or before == (rest[0], rest[1])

    def _column(self, index: int, width: int) -> list[tuple[str, str]]:
        column, here = self.columns[index], index == self.col
        rows = [(column.title, f"bold {theme.ACCENT}" if here else "bold"), (_cut(column.plan, width), theme.DIM)]
        first = max(0, min(column.at - ROWS + 1, len(column.shown) - ROWS))
        for at, model in enumerate(column.shown[first:first + ROWS], first):
            chosen = here and at == column.at
            pointer = theme.POINTER if chosen else " "
            if model is None:
                text = f"{pointer} {at + 1}. {'Fewer models' if column.more else 'More models…'}"
            else:
                mark = " ✔" if column.here and model.id == column.current else ""
                number = f"{at + 1}. "
                room = width - 2 - cell_len(number + mark)
                text = f"{pointer} {number}{_cut(model.label, room)}{mark}"
            rows.append((text, theme.ACCENT if chosen else theme.DIM if model is None or column.refused else ""))
        hidden = len(column.shown) - first - ROWS
        if hidden > 0:
            rows.append((f"  ↓ {hidden} more", theme.DIM))
        return rows

    def _foot(self) -> list[Any]:
        column, model, parts = self.column, self.model, []
        if model is not None and model.description:
            parts += [(model.description, theme.DIM), "\n"]
        levels, level = self.levels(), self.level()
        if levels:
            parts.append(("Effort  ", theme.DIM))
            for name in levels:
                parts += [clicks.row((name, f"bold {theme.ACCENT}" if name == level else theme.DIM),
                                     pick=("level", name)), "  "]
            parts.append("\n")
        if column.refused:
            parts += [(column.refused, theme.DIM), "\n"]
        elif not column.here:
            parts += [(f"Moves this conversation to {column.title}, in a new session with a short handover"
                       if column.moves else f"Starts a new chat on {column.title}", theme.DIM), "\n"]
        keys = "Tab agent · ↑/↓ model" + (" · ←/→ effort" if levels else "")
        return [*parts, "\n", (f"{keys} · Enter to select · Esc to cancel", theme.DIM)]


# --- what each agent last listed ------------------------------------------------------------------


def write_json(path: Path, value: Any) -> None:
    """Puts the file in place whole. One that cannot be written is let go."""
    temp = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, suffix=".tmp", delete=False) as out:
            temp = out.name
            json.dump(value, out, ensure_ascii=False)
        os.replace(temp, path)
    except OSError:
        if temp is not None:
            Path(temp).unlink(missing_ok=True)


def _entry(saved: dict[str, Any], agent: str) -> dict[str, Any]:
    return saved[agent] if isinstance(saved.get(agent), dict) else {}


def remember(state_dir: Path, agent: str, models: Sequence[ModelChoice], efforts: Sequence[str],
             model: str | None, effort: str | None, plan: str = "", now: float | None = None) -> None:
    """Keeps what `agent` listed and the model and level its session started on, and the plan when one was read: with
    none (`plan` empty, as at a session's start) the plan last kept stays, with its time. A file that cannot be
    written is let go: the column then shows less, and nothing else depends on it."""
    if not models:
        return
    saved = load(state_dir)
    entry = {**_entry(saved, agent), "models": [asdict(m) for m in models], "efforts": list(efforts), "model": model,
             "effort": effort}
    if plan:
        entry.update(plan=plan, plan_at=time.time() if now is None else now)
    write_json(models_path(state_dir), {**saved, agent: entry})


def listed_at(state_dir: Path, agent: str) -> float:
    """When `agent` was last asked for its list beside a session (`fresh.py`); 0 for never."""
    at = _entry(load(state_dir), agent).get("listed_at")
    return float(at) if isinstance(at, (int, float)) else 0.0


def refreshed(state_dir: Path, agent: str, models: Sequence[ModelChoice], efforts: Sequence[str] = (), *,
              plan: str = "", now: float | None = None) -> tuple[list[str], list[str]]:
    """Keeps a list read beside the sessions: the model and level last used stay. Gives the names that are new and
    those that went since the last such list; none at the first. Told by name, as Claude Code's ids ("opus") stay the
    same when the model behind them changes."""
    now = time.time() if now is None else now
    saved = load(state_dir)
    entry = dict(_entry(saved, agent))
    labels = list(dict.fromkeys(m.label for m in models))
    before = entry.get("listed")
    entry.update(models=[asdict(m) for m in models], listed=labels, listed_at=now)
    if efforts:
        entry["efforts"] = list(efforts)
    if plan:
        entry.update(plan=plan, plan_at=now)
    write_json(models_path(state_dir), {**saved, agent: entry})
    if not isinstance(before, list):
        return [], []
    return [label for label in labels if label not in before], [str(old) for old in before if old not in labels]


def _plan(entry: dict[str, Any], now: float) -> str:
    """The plan as last read, with its age once that is an hour; none older than a day, when it says little."""
    plan, at = entry.get("plan"), entry.get("plan_at")
    if not plan or not isinstance(at, (int, float)) or not 0 <= now - at < 86_400:
        return ""
    hours = int((now - at) // 3600)
    return f"{plan} · {hours}h ago" if hours else str(plan)


def remembered(state_dir: Path, agent: str, title: str, *, now: float | None = None, **facts: Any) -> Column:
    """The column of an agent the window is not on."""
    entry = _entry(load(state_dir), agent)
    models = []
    for raw in entry.get("models") or ():
        if isinstance(raw, dict) and isinstance(raw.get("id"), str) and isinstance(raw.get("label"), str):
            models.append(ModelChoice(raw["id"], raw["label"], str(raw.get("description") or ""),
                                      tuple(str(e) for e in raw.get("efforts") or ()), raw.get("default_effort")))
    return Column(agent, title, tuple(models), current=entry.get("model"), effort=entry.get("effort"),
                  plan=_plan(entry, time.time() if now is None else now), efforts=tuple(str(e) for e in entry.get("efforts") or ()), **facts)
