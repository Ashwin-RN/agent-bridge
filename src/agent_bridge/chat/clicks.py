"""Rows that answer a click: each drawn row carries what it stands for, and a click gives it back."""

from __future__ import annotations

from typing import Any

from textual import events
from textual.content import Content
from textual.style import Style
from textual.widget import Widget


def row(*parts: Any, pick: Any) -> Content:
    """A piece of a drawing that a click on it names as `pick`."""
    return Content.assemble(*parts).stylize(Style.from_meta({"pick": pick}))


def plain(widget: Widget, event: events.Click) -> bool:
    """Whether this was a click to press something, not the end of text being selected."""
    return event.button == 1 and not widget.screen.get_selected_text()


def picked(widget: Widget, event: events.Click) -> Any:
    """What was clicked, or None. Past the end of a row's text the row itself counts."""
    if not plain(widget, event):
        return None
    pick = event.style.meta.get("pick")
    if pick is None and event.screen_x > widget.region.x + 3:
        pick = widget.screen.get_style_at(widget.region.x + 3, event.screen_y).meta.get("pick")
    return pick
