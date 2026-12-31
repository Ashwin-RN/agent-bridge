"""How good and how dear each model is, for the pick (`pick.py`): a public table, read again every day.

The shipped one (`agent_scores.json`) holds until a newer one was fetched (`refresh`, from a window by `chat/fresh.py`,
or from the bridge beside a job by `facts.py`), kept as `<state dir>/chat/scores.json`. Source: the LMArena leaderboard dataset, CC BY 4.0:
its agent table (a score and the median list price of a task) and, for code, its agent capability table.

The pick's bars are numbers on the shipped table's scale, and the source's scores move as models come and go. So a new
table is laid onto the one held: moved by the median difference over the models both have. Its code index is laid on the
same scale by a straight line, and kept for a model only where its interval leaves the model's overall score out: else
the two do not tell apart. A table that is cut short, older, out of range or too unlike the one held changes nothing. A
model gone from the source keeps its last row. The names in it are only compared with the plans' own lists."""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

URL = ("https://datasets-server.huggingface.co/rows?dataset=lmarena-ai%2Fleaderboard-dataset"
       "&config={config}&split=latest&offset={offset}&length=100")
EVERY = 24 * 3600.0
PAGE, ROWS_MOST, PAGE_BYTES = 100, 2_000, 2_000_000
COMMON_LEAST = 8  # models both tables must have
SHIFT_MOST = 0.15  # a scale that moved further is another scale
LEVELS = {"low": "low", "medium": "medium", "high": "high", "xhigh": "xhigh", "max": "max"}
_NAME = re.compile(r"([\w .\-/]{1,80}?) \((\w+)\)")
CREDIT = {"source": "LMArena leaderboard dataset, agent and agent_capability (huggingface.co/datasets/"
                    "lmarena-ai/leaderboard-dataset)", "credit": "LMArena, CC BY 4.0"}


@dataclass(frozen=True)
class Row:
    model: str
    level: str
    score: float
    cost: float
    code: float | None = None  # the score for code, where it is told apart from the overall one


def _rows(raw: Any) -> tuple[Row, ...]:
    return tuple(Row(str(r["model"]), str(r["level"]), float(r["score"]), float(r["cost"]),
                     None if r.get("code") is None else float(r["code"])) for r in raw["models"])


def _read(path: Path) -> tuple[str, tuple[Row, ...]]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    rows = _rows(raw)
    if not rows:
        raise ValueError("no rows")
    return str(raw["published"]), rows


def kept_path(state_dir: Path) -> Path:
    return Path(state_dir) / "chat" / "scores.json"


def table(state_dir: Path | None = None) -> tuple[str, tuple[Row, ...]]:
    """The day the table held was published, and its rows."""
    shipped = Path(__file__).with_name("agent_scores.json")
    ours = _read(shipped)
    if state_dir is not None:
        try:
            return max(_read(kept_path(state_dir)), ours, key=lambda t: t[0])  # an update of abc may ship a newer one
        except (OSError, ValueError, KeyError, TypeError):
            pass
    return ours


def read_at(state_dir: Path) -> float:
    """When the table held was last read from the source; for the shipped one, the day it was published."""
    day, _ = table(state_dir)
    try:
        kept = json.loads(kept_path(state_dir).read_text(encoding="utf-8"))
        if kept["published"] == day:
            return float(kept["asked_at"])
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return datetime.fromisoformat(day).timestamp()


def fetch(config: str, *, timeout: float = 15.0, open_url: Callable[..., Any] | None = None) -> list[dict[str, Any]]:
    """Every row of one table, or an error: never a part of it."""
    import urllib.parse
    import urllib.request

    open_url = open_url or urllib.request.urlopen
    rows: list[dict[str, Any]] = []
    total = 1
    while len(rows) < total:
        request = urllib.request.Request(URL.format(config=urllib.parse.quote(config), offset=len(rows)),
                                         headers={"Accept": "application/json", "User-Agent": "abc"})
        with open_url(request, timeout=timeout) as response:
            body = response.read(PAGE_BYTES + 1)
        if len(body) > PAGE_BYTES:
            raise ValueError("page too large")
        page = json.loads(body)
        total = int(page["num_rows_total"])
        found = [entry["row"] for entry in page["rows"]]
        if not found or total > ROWS_MOST:
            raise ValueError("rows missing or too many")
        rows += found
    return rows


def _named(row: Mapping[str, Any]) -> tuple[str, str] | None:
    found = _NAME.fullmatch(str(row.get("model_name")))
    level = LEVELS.get(found[2].lower()) if found else None
    return (found[1], level) if found and level else None


def combined(agent: Iterable[Mapping[str, Any]], capability: Iterable[Mapping[str, Any]],
             held: tuple[str, tuple[Row, ...]]) -> tuple[str, tuple[Row, ...]] | None:
    """The source's tables on the scale of the one held, or None when they are not to be trusted or not newer."""
    agent = [row for row in agent if row.get("category") == "overall"]
    day = max((str(row["leaderboard_publish_date"]) for row in agent), default="")
    if not re.fullmatch(r"\d{4}-\d\d-\d\d", day) or day < held[0]:
        return None
    new: dict[tuple[str, str], tuple[float, float]] = {}
    for row in agent:
        name, score, cost = _named(row), row.get("score"), row.get("cost_per_task_p50")
        if name and isinstance(score, (int, float)) and isinstance(cost, (int, float)):
            if not (-2 < score < 2 and 0 < cost < 1_000):
                return None
            new[name] = (float(score), float(cost))
    before = {(row.model, row.level): row for row in held[1]}
    import statistics  # slow to load, and a new table is taken in once a day at most

    common = [before[name].score - new[name][0] for name in new if name in before]
    if len(common) < COMMON_LEAST or abs(shift := statistics.median(common)) > SHIFT_MOST:
        return None
    if abs(shift) < 1e-3:  # the same table, rounded
        shift = 0.0
    laid = {name: score + shift for name, (score, _) in new.items()}
    code = _code(capability, laid)
    rows = {name: Row(*name, round(laid[name], 4), round(new[name][1], 4), code.get(name)) for name in new}
    return day, tuple({**before, **rows}.values())


def _code(capability: Iterable[Mapping[str, Any]], laid: Mapping[tuple[str, str], float]) -> dict[tuple[str, str], float]:
    import statistics

    seen: dict[tuple[str, str], tuple[float, float, float]] = {}
    for row in capability:
        name = _named(row) if row.get("category") == "code" else None
        values = [row.get(key) for key in ("index_score", "index_score_ci_lower", "index_score_ci_upper")]
        if name in laid and all(isinstance(v, (int, float)) for v in values):
            seen[name] = tuple(float(v) for v in values)  # type: ignore[arg-type,assignment,index]
    if len(seen) < COMMON_LEAST or len({v[0] for v in seen.values()}) < 2:
        return {}
    slope, start = statistics.linear_regression([v[0] for v in seen.values()], [laid[name] for name in seen])
    if slope <= 0:
        return {}
    out = {}
    for name, (index, low, high) in seen.items():
        if not start + slope * low <= laid[name] <= start + slope * high:
            out[name] = round(start + slope * index, 4)
    return out


def refresh(state_dir: Path, *, now: float | None = None, get: Callable[[str], list[dict[str, Any]]] = fetch) -> bool:
    """Reads the source again when a day has passed, or `facts.RETRY` after a reading that failed; of several windows
    and bridges one reads (`facts.claim`). Whether the table held changed. Raises nothing."""
    now = time.time() if now is None else now
    path = kept_path(state_dir)
    try:
        asked = float(json.loads(path.read_text(encoding="utf-8"))["asked_at"])
    except (OSError, ValueError, KeyError, TypeError):
        asked = None
    if asked is not None and 0 <= now - asked < EVERY:
        return False
    from agent_bridge.facts import claim

    if not claim(state_dir, "scores", now):
        return False
    held = table(state_dir)
    try:
        found = combined(get("agent"), get("agent_capability"), held)
    except Exception:  # noqa: BLE001 - no network, another shape: the table held stays
        found = None
    if found is None:
        return False
    day, rows = found
    from agent_bridge.chat.models_seen import write_json

    try:
        write_json(path, {**CREDIT, "published": day, "asked_at": now, "models": [asdict(row) for row in rows]})
    except OSError:
        return False
    return (day, rows) != held
