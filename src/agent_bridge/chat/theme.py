"""The look: every colour and glyph the screen uses, in one place, and the stylesheet built from them.

The colours come in palettes, one for each theme abc has: `dark` for a dark terminal background and `light` for a white
or pale one. The screen never paints its own background (`background: ansi_default`): it draws on the terminal's, so the
theme is the one that reads on it. `use(name)` sets the module's colour names (`TEXT`, `DIM`, ...) to that palette and
builds again everything made from them (`MODE_COLOURS` and the stylesheet `CSS`). The rest of abc reads `theme.NAME`
when it draws, never once at import, so the next draw after a switch has the new colours; the screen draws what is
already up once more (`ChatApp.apply_theme`). The process has one theme at a time.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

# --- Colours ---------------------------------------------------------------------------------------

# Dark theme, the values Claude Code's own terminal UI uses.
DARK: Mapping[str, str | tuple[str, ...]] = MappingProxyType({
    "BRAND": "#D77757",  # rgb(215,119,87): working glyph, welcome box
    "BRAND_SHIMMER": "#EB9F7F",  # rgb(235,159,127): the bright phase of the working glyph
    "TEXT": "#FFFFFF",
    "DIM": "#999999",  # rgb(153,153,153) "inactive": hints, result lines
    "SUBTLE": "#505050",  # rgb(80,80,80): faint rules, separators, the scrollbar
    "PROMPT_BORDER": "#888888",  # rgb(136,136,136): the prompt box in default mode
    "ACCENT": "#B1B9F9",  # rgb(177,185,249) "permission"/"suggestion": approvals, selected menu rows
    "PLAN": "#48968C",
    "ACCEPT_EDITS": "#AF87FF",
    "SHELL": "#FD5DB1",  # rgb(253,93,177): reserved for a shell-mode prompt
    "SUCCESS": "#4EBA65",
    "ERROR": "#FF6B80",
    "WARNING": "#FFC107",
    "BYPASS": "#FF6B80",  # ERROR
    "DIFF_ADDED_BG": "#022800",
    "DIFF_REMOVED_BG": "#3D0100",
    "DIFF_ADDED_WORD": "#38A660",
    "DIFF_REMOVED_WORD": "#B3596B",
    "USER_BG": "#373737",  # rgb(55,55,55): behind a user message
    "SELECTION_BG": "#264F78",
    "METER_FILL": "#B1B9F9",  # ACCENT
    "METER_EMPTY": "#505370",
    "SCROLLBAR": "#505050",  # SUBTLE
    # One colour per background task row, in this order. The red was #DC2626 (4.35:1 on black, less on a
    # terminal's near-black): now as light as the weakest of the other seven (5.6:1 on black, 5.2:1 on #0C0C0C).
    "TASK_COLOURS": ("#6A9BCC", "#16A34A", "#CA8A04", "#827DBD", "#D97757", "#C46686", "#0891B2", "#EF4444"),
    # Text Textual coloured by itself before abc named the colour, kept as it was drawn: a code block's text (its
    # stylesheet's rgb(210,210,210)), inline code (its dark theme's `$text-warning 95%`), its dark theme's
    # `$foreground` (the text typed in a box, a plan's body in an approval), a link in Markdown (`link-color: auto
    # 87%`, which Textual works out as for a dark background whatever the terminal's is), and a list's number or
    # bullet in an approval's Markdown (its dark theme's `$text-primary`).
    "CODE": "#D2D2D2",
    "CODE_INLINE": "#B1B9F9",
    "FOREGROUND": "#E0E0E0",
    "LINK": "#DDDDDD",
    "LIST_MARK": "#57A5E2",
})

# Light theme, for a white or pale terminal background: dark text, and every colour dark enough to read on white (a
# contrast of at least 4.5:1 for text, 3:1 for marks and rules). Every text colour also reads at 4.5:1 on each pale
# background text can sit on (a user message, a focused task row, the mouse selection, a diff's lines and words), so
# no text colour is lighter than DIM and no background darker than the mouse selection.
LIGHT: Mapping[str, str | tuple[str, ...]] = MappingProxyType({
    "BRAND": "#A44A2B",
    "BRAND_SHIMMER": "#C9633F",
    "TEXT": "#1F1F1F",
    "DIM": "#666666",
    "SUBTLE": "#8F8F8F",
    "PROMPT_BORDER": "#7A7A7A",
    "ACCENT": "#4650C0",
    "PLAN": "#2B6F66",
    "ACCEPT_EDITS": "#7445CF",
    "SHELL": "#B8236F",
    "SUCCESS": "#287338",
    "ERROR": "#C2253D",
    "WARNING": "#875D00",
    "BYPASS": "#C2253D",  # ERROR
    "DIFF_ADDED_BG": "#EAF7EB",
    "DIFF_REMOVED_BG": "#FCF1F3",
    "DIFF_ADDED_WORD": "#CFEDD4",
    "DIFF_REMOVED_WORD": "#FADFE4",
    "USER_BG": "#EBEBEB",
    "SELECTION_BG": "#D7E7FA",
    "METER_FILL": "#4650C0",  # ACCENT
    "METER_EMPTY": "#868AAB",
    "SCROLLBAR": "#8F8F8F",  # SUBTLE
    "TASK_COLOURS": ("#3A6796", "#137438", "#865D00", "#5D58A6", "#A84728", "#A33C63", "#0D6D88", "#B91C1C"),
    "CODE": "#333333",
    "CODE_INLINE": "#4650C0",
    "FOREGROUND": "#1F1F1F",  # TEXT
    "LINK": "#2457A6",
    "LIST_MARK": "#2F5F8F",
})


@dataclass(frozen=True)
class Theme:
    """One theme: its name in /config, a line on what it suits, its palette, and Textual's own theme of the same kind,
    for what Textual draws by itself (the text box's cursor, a code block's highlighting)."""

    label: str
    description: str
    colours: Mapping[str, str | tuple[str, ...]]
    textual: str


# The themes, in the order /config lists them.
THEMES: Mapping[str, Theme] = MappingProxyType({
    "dark": Theme("Dark", "For a dark terminal background", DARK, "textual-dark"),
    "light": Theme("Light", "For a white or pale terminal background", LIGHT, "textual-light"),
})
DEFAULT_THEME = "dark"


# --- Scenes ----------------------------------------------------------------------------------------
# A scene is the moving landscape at the top of a new window (`scene.py`), with colours of its own for the screen laid
# over the dark or the light palette: each look below gives both, and `use` puts the one for the theme in use over it.
# Each passes the same contrast as the palette under it (`test_chat_scenes.py`). Its family gives its landscape, the
# header's small picture in place of abc's mark, and the working line's glyphs. `auto` takes a look by the time of day
# when the window opens; `off` keeps the palette as it is, with abc's mark and no scene.


@dataclass(frozen=True)
class Look:
    """One scene's look: its name in /config, a line on what it shows, its family (the picture it draws: `blossom`,
    `meadow`, `night` or one of the scenes from photographs), its colours over the dark palette and over the light one,
    and the working strip's over each."""

    label: str
    description: str
    family: str
    dark: Mapping[str, str]
    light: Mapping[str, str]
    strip_dark: tuple[str, ...] = ()  # the working strip's colours (`STRIP`), from the scene's own, dark to bright
    strip_light: tuple[str, ...] = ()  # and on a light terminal, pale to deep
    listed: bool = True  # in /config on its own; a look that only a scene of the time of day takes is not
    marks_dark: Mapping[str, str] = MappingProxyType({})  # the header picture's colours by letter, when its own
    marks_light: Mapping[str, str] = MappingProxyType({})  # (`scene.avatar`); with none, the look's BRAND and shimmer


LOOKS: Mapping[str, Look] = MappingProxyType({
    "sakura": Look("Sakura", "Blossom by a river, a clear day", "blossom",
                 {"BRAND": "#FF8FB8", "BRAND_SHIMMER": "#FFD6E6", "ACCENT": "#86BEE4", "TEXT": "#F4F6FA", "DIM": "#9AA3B5", "SUBTLE": "#3A4050", "USER_BG": "#2B2430", "PROMPT_BORDER": "#6E7888", "SUCCESS": "#8CC45A", "ERROR": "#FF6B8E", "DIFF_ADDED_BG": "#123018", "DIFF_REMOVED_BG": "#3A1420", "DIFF_ADDED_WORD": "#2E6A3A", "DIFF_REMOVED_WORD": "#7A2A40"},
                 {"BRAND": "#B8245F", "BRAND_SHIMMER": "#D4588A", "ACCENT": "#1F659C", "TEXT": "#1A1D24", "DIM": "#5A6270", "SUBTLE": "#8A93A3", "USER_BG": "#F3E8EE", "PROMPT_BORDER": "#8A93A3", "SUCCESS": "#2A6E2A", "ERROR": "#B8213F", "DIFF_ADDED_BG": "#EAF7EB", "DIFF_REMOVED_BG": "#FCF1F3", "DIFF_ADDED_WORD": "#CFEDD4", "DIFF_REMOVED_WORD": "#FADFE4"},
                 ("#62A8DA", "#86BEE4", "#AED4EE", "#F7A0C0", "#FFD0E2"),
                 ("#2A7CC4", "#62A8DA", "#86BEE4", "#E8709E", "#C42A6E")),
    "mint": Look("Mint lagoon", "Blossom by a river, in teal", "blossom",
                 {"BRAND": "#3EBCA8", "BRAND_SHIMMER": "#C4F4E4", "ACCENT": "#FF94AE", "TEXT": "#F0F8F8", "DIM": "#92A8AE", "SUBTLE": "#2E4048", "USER_BG": "#18282C", "PROMPT_BORDER": "#5E8088", "SUCCESS": "#8CD47A", "ERROR": "#FF7A90", "DIFF_ADDED_BG": "#10301E", "DIFF_REMOVED_BG": "#3A1424", "DIFF_ADDED_WORD": "#2A6A44", "DIFF_REMOVED_WORD": "#7A2A44"},
                 {"BRAND": "#0E6A70", "BRAND_SHIMMER": "#1A8A86", "ACCENT": "#A8325C", "TEXT": "#14201F", "DIM": "#556866", "SUBTLE": "#7E9496", "USER_BG": "#E6F2F0", "PROMPT_BORDER": "#7E9496", "SUCCESS": "#2A6E2A", "ERROR": "#B8213F", "DIFF_ADDED_BG": "#EAF7EB", "DIFF_REMOVED_BG": "#FCF1F3", "DIFF_ADDED_WORD": "#CFEDD4", "DIFF_REMOVED_WORD": "#FADFE4"},
                 ("#1E5E7E", "#2E7E96", "#56A6B4", "#7EDCC4", "#C4F4E4"),
                 ("#1E5E7E", "#2E7E96", "#56A6B4", "#18948E", "#0E6A70")),
    "autumn": Look("Autumn", "Blossom by a river, in autumn", "blossom",
                 {"BRAND": "#F8A040", "BRAND_SHIMMER": "#FFD070", "ACCENT": "#8AB4E8", "TEXT": "#FAF6F0", "DIM": "#A8A098", "SUBTLE": "#403A36", "USER_BG": "#2E2620", "PROMPT_BORDER": "#857A70", "SUCCESS": "#B4C860", "ERROR": "#FF7A6A", "DIFF_ADDED_BG": "#1E2E10", "DIFF_REMOVED_BG": "#3A1810", "DIFF_ADDED_WORD": "#4A6A20", "DIFF_REMOVED_WORD": "#7A3020"},
                 {"BRAND": "#A2461A", "BRAND_SHIMMER": "#C2622A", "ACCENT": "#2A5C98", "TEXT": "#211A14", "DIM": "#665B51", "SUBTLE": "#988A7E", "USER_BG": "#F5EEE6", "PROMPT_BORDER": "#988A7E", "SUCCESS": "#4A6E0E", "ERROR": "#B0301C", "DIFF_ADDED_BG": "#EAF7EB", "DIFF_REMOVED_BG": "#FCF1F3", "DIFF_ADDED_WORD": "#CFEDD4", "DIFF_REMOVED_WORD": "#FADFE4"},
                 ("#5A72A0", "#C0A0A0", "#E8B890", "#F8A040", "#FFD070"),
                 ("#3A5A8A", "#8A8AA8", "#C0A0A0", "#E8702A", "#A2461A")),
    "golden": Look("Golden hour", "A meadow at sunset", "meadow",
                 {"BRAND": "#FFB45A", "BRAND_SHIMMER": "#FFE9A8", "ACCENT": "#C9A6F0", "TEXT": "#FAF6F0", "DIM": "#A8A098", "SUBTLE": "#403A36", "USER_BG": "#2E2722", "PROMPT_BORDER": "#857A70", "SUCCESS": "#A8C850", "ERROR": "#FF7A6A", "DIFF_ADDED_BG": "#1E2E10", "DIFF_REMOVED_BG": "#3A1810", "DIFF_ADDED_WORD": "#4A6A20", "DIFF_REMOVED_WORD": "#7A3020"},
                 {"BRAND": "#9A4E08", "BRAND_SHIMMER": "#C27A20", "ACCENT": "#6E40BC", "TEXT": "#211A14", "DIM": "#665B51", "SUBTLE": "#988A7E", "USER_BG": "#F5EEE6", "PROMPT_BORDER": "#988A7E", "SUCCESS": "#4A6E0E", "ERROR": "#B0301C", "DIFF_ADDED_BG": "#EAF7EB", "DIFF_REMOVED_BG": "#FCF1F3", "DIFF_ADDED_WORD": "#CFEDD4", "DIFF_REMOVED_WORD": "#FADFE4"},
                 ("#7B5878", "#B0647A", "#DA7A62", "#F0A256", "#FFD07A"),
                 ("#7B5878", "#B0647A", "#DA7A62", "#F0A256", "#9A4E08")),
    "navy": Look("Navy tide", "A meadow at sunset, in navy and coral", "meadow",
                 {"BRAND": "#FF8FA3", "BRAND_SHIMMER": "#FFD0C0", "ACCENT": "#4FDCEE", "TEXT": "#F0F6FA", "DIM": "#93A3B8", "SUBTLE": "#23344A", "USER_BG": "#142236", "PROMPT_BORDER": "#5A7090", "SUCCESS": "#7FE0C8", "ERROR": "#FF7A90", "DIFF_ADDED_BG": "#0E2E28", "DIFF_REMOVED_BG": "#3A1424", "DIFF_ADDED_WORD": "#1F6A5A", "DIFF_REMOVED_WORD": "#7A2A44"},
                 {"BRAND": "#B02E5A", "BRAND_SHIMMER": "#D45A7E", "ACCENT": "#0B6680", "TEXT": "#141C28", "DIM": "#566478", "SUBTLE": "#8290A6", "USER_BG": "#E8EEF6", "PROMPT_BORDER": "#8290A6", "SUCCESS": "#1E6E5A", "ERROR": "#B8213F", "DIFF_ADDED_BG": "#EAF7EB", "DIFF_REMOVED_BG": "#FCF1F3", "DIFF_ADDED_WORD": "#CFEDD4", "DIFF_REMOVED_WORD": "#FADFE4"},
                 ("#14345E", "#1E4F80", "#2E78A4", "#FF9AA8", "#FFD6C2"),
                 ("#0D2240", "#1E4F80", "#2E78A4", "#FF8FA3", "#B02E5A")),
    "lavender": Look("Lavender dusk", "A meadow at sunset, in lavender", "meadow",
                 {"BRAND": "#F08AB8", "BRAND_SHIMMER": "#FFD0DC", "ACCENT": "#C88AE0", "TEXT": "#F6F2FA", "DIM": "#A49CB4", "SUBTLE": "#3A3048", "USER_BG": "#2A2236", "PROMPT_BORDER": "#7A6E90", "SUCCESS": "#9AD4A0", "ERROR": "#FF7A9A", "DIFF_ADDED_BG": "#14301E", "DIFF_REMOVED_BG": "#3A1428", "DIFF_ADDED_WORD": "#2E6A40", "DIFF_REMOVED_WORD": "#7A2A4E"},
                 {"BRAND": "#A42E68", "BRAND_SHIMMER": "#C85A90", "ACCENT": "#6A3BAE", "TEXT": "#1E1828", "DIM": "#605872", "SUBTLE": "#958CA8", "USER_BG": "#F1EAF6", "PROMPT_BORDER": "#958CA8", "SUCCESS": "#2A6E3A", "ERROR": "#B8213F", "DIFF_ADDED_BG": "#EAF7EB", "DIFF_REMOVED_BG": "#FCF1F3", "DIFF_ADDED_WORD": "#CFEDD4", "DIFF_REMOVED_WORD": "#FADFE4"},
                 ("#48307A", "#6A4294", "#9458A8", "#EE9AB4", "#FFD2C4"),
                 ("#2E2058", "#6A4294", "#9458A8", "#C474B0", "#A42E68")),
    "violet": Look("Violet", "The Milky Way over hills", "night",
                 {"BRAND": "#A890F0", "BRAND_SHIMMER": "#EAD2FA", "ACCENT": "#7FB0FF", "TEXT": "#F0F0FA", "DIM": "#9A9CB8", "SUBTLE": "#30324A", "USER_BG": "#1E1F36", "PROMPT_BORDER": "#6E7094", "SUCCESS": "#6FD0A0", "ERROR": "#FF7A9A", "DIFF_ADDED_BG": "#102A22", "DIFF_REMOVED_BG": "#36142A", "DIFF_ADDED_WORD": "#20604A", "DIFF_REMOVED_WORD": "#70284E"},
                 {"BRAND": "#5B3FC4", "BRAND_SHIMMER": "#8C72E8", "ACCENT": "#2A5CBC", "TEXT": "#16162A", "DIM": "#5A5C7C", "SUBTLE": "#8A8CB0", "USER_BG": "#ECEBF8", "PROMPT_BORDER": "#8A8CB0", "SUCCESS": "#1E7050", "ERROR": "#B8264F", "DIFF_ADDED_BG": "#EAF7EB", "DIFF_REMOVED_BG": "#FCF1F3", "DIFF_ADDED_WORD": "#CFEDD4", "DIFF_REMOVED_WORD": "#FADFE4"},
                 ("#121A56", "#30348C", "#7A52AA", "#C89AEC", "#FFFFFF"),
                 ("#C8C4EC", "#9A80F0", "#7A52AA", "#5B3FC4", "#121A56")),
    "aurora": Look("Aurora", "The Milky Way over hills, in teal", "night",
                 {"BRAND": "#3CC296", "BRAND_SHIMMER": "#C4F6DC", "ACCENT": "#7EB0FF", "TEXT": "#EEF8F6", "DIM": "#8EAAA6", "SUBTLE": "#24383A", "USER_BG": "#14262A", "PROMPT_BORDER": "#5E8A84", "SUCCESS": "#7EE0B4", "ERROR": "#FF7A90", "DIFF_ADDED_BG": "#0E2E24", "DIFF_REMOVED_BG": "#36142A", "DIFF_ADDED_WORD": "#1E6A50", "DIFF_REMOVED_WORD": "#70284E"},
                 {"BRAND": "#0E6E52", "BRAND_SHIMMER": "#1E9C80", "ACCENT": "#2A5CBC", "TEXT": "#132220", "DIM": "#526866", "SUBTLE": "#7E9896", "USER_BG": "#E6F2EF", "PROMPT_BORDER": "#7E9896", "SUCCESS": "#1E7050", "ERROR": "#B8264F", "DIFF_ADDED_BG": "#EAF7EB", "DIFF_REMOVED_BG": "#FCF1F3", "DIFF_ADDED_WORD": "#CFEDD4", "DIFF_REMOVED_WORD": "#FADFE4"},
                 ("#06202E", "#125054", "#1E9C80", "#7EE0B4", "#FFFFFF"),
                 ("#A8DCCB", "#3CC296", "#1E9C80", "#0E6E52", "#06202E")),
    "rose": Look("Rose", "The Milky Way over hills, in rose", "night",
                 {"BRAND": "#F2A2C0", "BRAND_SHIMMER": "#FFD4E0", "ACCENT": "#A0B4FF", "TEXT": "#FAF0F4", "DIM": "#B09AAA", "SUBTLE": "#3E2A3A", "USER_BG": "#2E1A2A", "PROMPT_BORDER": "#8A6E84", "SUCCESS": "#8CD4A8", "ERROR": "#FF7A8E", "DIFF_ADDED_BG": "#10301E", "DIFF_REMOVED_BG": "#3A1422", "DIFF_ADDED_WORD": "#2A6A44", "DIFF_REMOVED_WORD": "#7A2A40"},
                 {"BRAND": "#A42E62", "BRAND_SHIMMER": "#C85A8C", "ACCENT": "#4A50C0", "TEXT": "#22141C", "DIM": "#6A5664", "SUBTLE": "#9C8696", "USER_BG": "#F6EAF0", "PROMPT_BORDER": "#9C8696", "SUCCESS": "#2A6E3A", "ERROR": "#B8213F", "DIFF_ADDED_BG": "#EAF7EB", "DIFF_REMOVED_BG": "#FCF1F3", "DIFF_ADDED_WORD": "#CFEDD4", "DIFF_REMOVED_WORD": "#FADFE4"},
                 ("#2E1036", "#5E1E5A", "#A03C6E", "#F2A2C0", "#FFFFFF"),
                 ("#F2C4D6", "#D878A8", "#A03C6E", "#A42E62", "#2E1036")),
    "lighthouse": Look("Lighthouse", "A lighthouse on a cliff under the Milky Way", "lighthouse",
                 {"BRAND": "#E8C872", "BRAND_SHIMMER": "#FFF2B8", "ACCENT": "#8AB0B4", "TEXT": "#EEF8F6", "DIM": "#8EAAA6", "SUBTLE": "#24383A", "USER_BG": "#14262A", "PROMPT_BORDER": "#5E8A84", "SUCCESS": "#7EE0B4", "ERROR": "#FF7A90", "DIFF_ADDED_BG": "#0E2E24", "DIFF_REMOVED_BG": "#36142A", "DIFF_ADDED_WORD": "#1E6A50", "DIFF_REMOVED_WORD": "#70284E"},
                 {"BRAND": "#7A5A10", "BRAND_SHIMMER": "#A8821E", "ACCENT": "#2E5058", "TEXT": "#132220", "DIM": "#526866", "SUBTLE": "#7E9896", "USER_BG": "#E6F2EF", "PROMPT_BORDER": "#7E9896", "SUCCESS": "#1E7050", "ERROR": "#B8264F", "DIFF_ADDED_BG": "#EAF7EB", "DIFF_REMOVED_BG": "#FCF1F3", "DIFF_ADDED_WORD": "#CFEDD4", "DIFF_REMOVED_WORD": "#FADFE4"},
                 strip_dark=("#24464E", "#36606A", "#58848C", "#8AB0B4", "#C6E0E0"),
                 strip_light=("#8AB0B4", "#58848C", "#36606A", "#24464E", "#142C32"),
                 marks_dark={"a": "#F4F6F0", "b": "#FFF2B8", "c": "#C0584A"},
                 marks_light={"a": "#6A7A80", "b": "#C89A1E", "c": "#94463A"}),
    "fjord": Look("Aurora fjord", "The northern lights over snowy peaks and a lake", "fjord",
                 {"BRAND": "#2AC67E", "BRAND_SHIMMER": "#9CF6C8", "ACCENT": "#C89AEC", "TEXT": "#F0F6FA", "DIM": "#93A3B8", "SUBTLE": "#23344A", "USER_BG": "#142236", "PROMPT_BORDER": "#5A7090", "SUCCESS": "#7FE0C8", "ERROR": "#FF7A90", "DIFF_ADDED_BG": "#0E2E28", "DIFF_REMOVED_BG": "#3A1424", "DIFF_ADDED_WORD": "#1F6A5A", "DIFF_REMOVED_WORD": "#7A2A44"},
                 {"BRAND": "#0F6A4C", "BRAND_SHIMMER": "#19A068", "ACCENT": "#7A3FB0", "TEXT": "#141C28", "DIM": "#566478", "SUBTLE": "#8290A6", "USER_BG": "#E8EEF6", "PROMPT_BORDER": "#8290A6", "SUCCESS": "#1E6E5A", "ERROR": "#B8213F", "DIFF_ADDED_BG": "#EAF7EB", "DIFF_REMOVED_BG": "#FCF1F3", "DIFF_ADDED_WORD": "#CFEDD4", "DIFF_REMOVED_WORD": "#FADFE4"},
                 strip_dark=("#10584A", "#137A58", "#19A068", "#2AC67E", "#9CF6C8"),
                 strip_light=("#9CF6C8", "#52E49C", "#2AC67E", "#137A58", "#0E3E3C"),
                 marks_dark={"a": "#2AC67E", "b": "#9CF6C8", "c": "#DEE8F4"},
                 marks_light={"a": "#137A58", "b": "#2AC67E", "c": "#6A7C94"}),
    "rain": Look("Rain city", "A wet street at night under a neon sign", "rain",
                 {"BRAND": "#38B4F0", "BRAND_SHIMMER": "#B4F0FF", "ACCENT": "#F2A84C", "TEXT": "#F0F6FA", "DIM": "#93A3B8", "SUBTLE": "#23344A", "USER_BG": "#142236", "PROMPT_BORDER": "#5A7090", "SUCCESS": "#7FE0C8", "ERROR": "#FF7A90", "DIFF_ADDED_BG": "#0E2E28", "DIFF_REMOVED_BG": "#3A1424", "DIFF_ADDED_WORD": "#1F6A5A", "DIFF_REMOVED_WORD": "#7A2A44"},
                 {"BRAND": "#1A5890", "BRAND_SHIMMER": "#2A7EB8", "ACCENT": "#8A5008", "TEXT": "#141C28", "DIM": "#566478", "SUBTLE": "#8290A6", "USER_BG": "#E8EEF6", "PROMPT_BORDER": "#8290A6", "SUCCESS": "#1E6E5A", "ERROR": "#B8213F", "DIFF_ADDED_BG": "#EAF7EB", "DIFF_REMOVED_BG": "#FCF1F3", "DIFF_ADDED_WORD": "#CFEDD4", "DIFF_REMOVED_WORD": "#FADFE4"},
                 strip_dark=("#090D17", "#164070", "#2E86C0", "#62C2EA", "#B8F2FF"),
                 strip_light=("#A8F0FF", "#62C2EA", "#38B4F0", "#1E5E96", "#0E2A4C"),
                 marks_dark={"a": "#38B4F0", "b": "#B4F0FF", "c": "#F2A84C"},
                 marks_light={"a": "#1A5890", "b": "#38B4F0", "c": "#C0781C"}),
    "alien": Look("Alien world", "Violet badlands under a spiral galaxy", "alien",
                 {"BRAND": "#A27ED6", "BRAND_SHIMMER": "#F0B8FF", "ACCENT": "#7FB0FF", "TEXT": "#F0F0FA", "DIM": "#9A9CB8", "SUBTLE": "#30324A", "USER_BG": "#1E1F36", "PROMPT_BORDER": "#6E7094", "SUCCESS": "#6FD0A0", "ERROR": "#FF7A9A", "DIFF_ADDED_BG": "#102A22", "DIFF_REMOVED_BG": "#36142A", "DIFF_ADDED_WORD": "#20604A", "DIFF_REMOVED_WORD": "#70284E"},
                 {"BRAND": "#8040C0", "BRAND_SHIMMER": "#BC70F0", "ACCENT": "#2A5CBC", "TEXT": "#16162A", "DIM": "#5A5C7C", "SUBTLE": "#8A8CB0", "USER_BG": "#ECEBF8", "PROMPT_BORDER": "#8A8CB0", "SUCCESS": "#1E7050", "ERROR": "#B8264F", "DIFF_ADDED_BG": "#EAF7EB", "DIFF_REMOVED_BG": "#FCF1F3", "DIFF_ADDED_WORD": "#CFEDD4", "DIFF_REMOVED_WORD": "#FADFE4"},
                 strip_dark=("#1E1044", "#482E80", "#8460C0", "#C2A0E8", "#F4E8FF"),
                 strip_light=("#DEC4F6", "#C2A0E8", "#BC70F0", "#8040C0", "#2A1858"),
                 marks_dark={"a": "#A27ED6", "b": "#FFF4FF", "c": "#4A3480"},
                 marks_light={"a": "#8040C0", "b": "#BC70F0", "c": "#2A1858"}),
    "fireflies": Look("Fireflies", "Fireflies over a fern-lit path in a misty wood", "fireflies",
                 {"BRAND": "#7AA82A", "BRAND_SHIMMER": "#E8F46A", "ACCENT": "#C8B46A", "TEXT": "#F0F6EA", "DIM": "#98A88E", "SUBTLE": "#2A3A26", "USER_BG": "#18261A", "PROMPT_BORDER": "#5E7A50", "SUCCESS": "#7FE0B4", "ERROR": "#FF7A90", "DIFF_ADDED_BG": "#0E2E24", "DIFF_REMOVED_BG": "#36142A", "DIFF_ADDED_WORD": "#1E6A50", "DIFF_REMOVED_WORD": "#70284E"},
                 {"BRAND": "#2A5A1E", "BRAND_SHIMMER": "#4A7C22", "ACCENT": "#7A5A10", "TEXT": "#16200F", "DIM": "#56664A", "SUBTLE": "#869A78", "USER_BG": "#EEF4E6", "PROMPT_BORDER": "#869A78", "SUCCESS": "#1E6E4A", "ERROR": "#B8264F", "DIFF_ADDED_BG": "#EAF7EB", "DIFF_REMOVED_BG": "#FCF1F3", "DIFF_ADDED_WORD": "#CFEDD4", "DIFF_REMOVED_WORD": "#FADFE4"},
                 strip_dark=("#163C2A", "#2A5A1E", "#7AA82A", "#B4D23A", "#FCFFB8"),
                 strip_light=("#E8F46A", "#B4D23A", "#7AA82A", "#4A7C22", "#163C2A"),
                 marks_dark={"a": "#2A5A1E", "b": "#E8F46A", "c": "#B4D23A"},
                 marks_light={"a": "#2A5A1E", "b": "#8AA81A", "c": "#4A7C22"}),
    "deer": Look("Deer in mist", "A stag in golden morning mist under the trees", "deer",
                 {"BRAND": "#E0AC34", "BRAND_SHIMMER": "#FFD668", "ACCENT": "#9CC8E8", "TEXT": "#F6F0E4", "DIM": "#A8A08C", "SUBTLE": "#3A3222", "USER_BG": "#241F14", "PROMPT_BORDER": "#7A6A48", "SUCCESS": "#7FE0B4", "ERROR": "#FF7A90", "DIFF_ADDED_BG": "#0E2E24", "DIFF_REMOVED_BG": "#36142A", "DIFF_ADDED_WORD": "#1E6A50", "DIFF_REMOVED_WORD": "#70284E"},
                 {"BRAND": "#7A5A14", "BRAND_SHIMMER": "#A8781C", "ACCENT": "#2E5C8A", "TEXT": "#20190C", "DIM": "#635A46", "SUBTLE": "#9A8E72", "USER_BG": "#F6F0E2", "PROMPT_BORDER": "#9A8E72", "SUCCESS": "#1E6E4A", "ERROR": "#B8264F", "DIFF_ADDED_BG": "#EAF7EB", "DIFF_REMOVED_BG": "#FCF1F3", "DIFF_ADDED_WORD": "#CFEDD4", "DIFF_REMOVED_WORD": "#FADFE4"},
                 strip_dark=("#3E3014", "#715626", "#AC863E", "#E0AC34", "#FFF0CC"),
                 strip_light=("#F8E0A4", "#DEB866", "#A8781C", "#715626", "#2A200E"),
                 marks_dark={"a": "#AC863E", "b": "#FFD668", "c": "#715626"},
                 marks_light={"a": "#715626", "b": "#C8901C", "c": "#A8781C"}),
    "cabin-dawn": Look("Snow cabin, dawn", "A log cabin in snowy pines at first light", "cabin",
                 {"BRAND": "#BCA6C8", "BRAND_SHIMMER": "#FCE6CC", "ACCENT": "#86BEE4", "TEXT": "#F6F4FA", "DIM": "#A6A2B6", "SUBTLE": "#34303E", "USER_BG": "#221F2C", "PROMPT_BORDER": "#76708C", "SUCCESS": "#7FE0B4", "ERROR": "#FF7A90", "DIFF_ADDED_BG": "#0E2E24", "DIFF_REMOVED_BG": "#36142A", "DIFF_ADDED_WORD": "#1E6A50", "DIFF_REMOVED_WORD": "#70284E"},
                 {"BRAND": "#5C4E8A", "BRAND_SHIMMER": "#B0506A", "ACCENT": "#1F659C", "TEXT": "#1A1828", "DIM": "#5E5A70", "SUBTLE": "#8E8AA2", "USER_BG": "#F0ECF6", "PROMPT_BORDER": "#8E8AA2", "SUCCESS": "#1E6E4A", "ERROR": "#B8264F", "DIFF_ADDED_BG": "#EAF7EB", "DIFF_REMOVED_BG": "#FCF1F3", "DIFF_ADDED_WORD": "#CFEDD4", "DIFF_REMOVED_WORD": "#FADFE4"},
                 strip_dark=("#7E7EA4", "#A39CC4", "#D4B0C4", "#F4C8B4", "#FFFAF8"),
                 strip_light=("#FCE6CC", "#E8BCBC", "#BCA6C8", "#8C90BC", "#22383C"),
                 marks_dark={"a": "#8A5A3A", "b": "#F4F2FA", "c": "#FCE6CC"},
                 marks_light={"a": "#6A3A2A", "b": "#8C90BC", "c": "#B0506A"},
                 listed=False),
    "cabin-day": Look("Snow cabin, day", "A log cabin in snowy pines on a clear day", "cabin",
                 {"BRAND": "#6AA8DA", "BRAND_SHIMMER": "#C4DEF2", "ACCENT": "#F2B85A", "TEXT": "#F4F8FC", "DIM": "#9AA8BA", "SUBTLE": "#26364A", "USER_BG": "#16243A", "PROMPT_BORDER": "#5A7090", "SUCCESS": "#7FE0B4", "ERROR": "#FF7A90", "DIFF_ADDED_BG": "#0E2E24", "DIFF_REMOVED_BG": "#36142A", "DIFF_ADDED_WORD": "#1E6A50", "DIFF_REMOVED_WORD": "#70284E"},
                 {"BRAND": "#2A64B0", "BRAND_SHIMMER": "#4284C6", "ACCENT": "#8A5008", "TEXT": "#121C28", "DIM": "#566478", "SUBTLE": "#8290A6", "USER_BG": "#E8EEF6", "PROMPT_BORDER": "#8290A6", "SUCCESS": "#1E6E4A", "ERROR": "#B8264F", "DIFF_ADDED_BG": "#EAF7EB", "DIFF_REMOVED_BG": "#FCF1F3", "DIFF_ADDED_WORD": "#CFEDD4", "DIFF_REMOVED_WORD": "#FADFE4"},
                 strip_dark=("#2A64B0", "#4284C6", "#84BAE2", "#D6E4F4", "#FFFFFF"),
                 strip_light=("#C4DEF2", "#84BAE2", "#4284C6", "#2A64B0", "#122A26"),
                 marks_dark={"a": "#8A5A3A", "b": "#F4F8FC", "c": "#C4DEF2"},
                 marks_light={"a": "#6A3A2A", "b": "#84BAE2", "c": "#2A64B0"},
                 listed=False),
    "cabin-night": Look("Snow cabin, night", "A log cabin in snowy pines under the moon", "cabin",
                 {"BRAND": "#7C92C0", "BRAND_SHIMMER": "#FFC46A", "ACCENT": "#FFC46A", "TEXT": "#F0F2F8", "DIM": "#98A0B8", "SUBTLE": "#262E44", "USER_BG": "#161C30", "PROMPT_BORDER": "#5A6688", "SUCCESS": "#7FE0B4", "ERROR": "#FF7A90", "DIFF_ADDED_BG": "#0E2E24", "DIFF_REMOVED_BG": "#36142A", "DIFF_ADDED_WORD": "#1E6A50", "DIFF_REMOVED_WORD": "#70284E"},
                 {"BRAND": "#2E426C", "BRAND_SHIMMER": "#A8620E", "ACCENT": "#8A5008", "TEXT": "#141828", "DIM": "#565E78", "SUBTLE": "#848CA8", "USER_BG": "#E8ECF6", "PROMPT_BORDER": "#848CA8", "SUCCESS": "#1E6E4A", "ERROR": "#B8264F", "DIFF_ADDED_BG": "#EAF7EB", "DIFF_REMOVED_BG": "#FCF1F3", "DIFF_ADDED_WORD": "#CFEDD4", "DIFF_REMOVED_WORD": "#FADFE4"},
                 strip_dark=("#0B1630", "#2E426C", "#5E76A2", "#8AA0C8", "#FFC46A"),
                 strip_light=("#FFE6A0", "#8AA0C8", "#4A628E", "#2E426C", "#0B1630"),
                 marks_dark={"a": "#5A3A2A", "b": "#C8D4EC", "c": "#FFC46A"},
                 marks_light={"a": "#4A2A1A", "b": "#8AA0C8", "c": "#A8620E"},
                 listed=False),
    "desert-day": Look("Desert, day", "Sculpted dunes under the sun", "desert",
                 {"BRAND": "#D69238", "BRAND_SHIMMER": "#FCE49E", "ACCENT": "#7FB0E8", "TEXT": "#FAF6EE", "DIM": "#AEA28C", "SUBTLE": "#3A3020", "USER_BG": "#261F14", "PROMPT_BORDER": "#7E6A48", "SUCCESS": "#7FE0B4", "ERROR": "#FF7A90", "DIFF_ADDED_BG": "#0E2E24", "DIFF_REMOVED_BG": "#36142A", "DIFF_ADDED_WORD": "#1E6A50", "DIFF_REMOVED_WORD": "#70284E"},
                 {"BRAND": "#94501E", "BRAND_SHIMMER": "#C47A2C", "ACCENT": "#2A5CA0", "TEXT": "#22180C", "DIM": "#665A46", "SUBTLE": "#9C8E72", "USER_BG": "#F8F0E2", "PROMPT_BORDER": "#9C8E72", "SUCCESS": "#1E6E4A", "ERROR": "#B8264F", "DIFF_ADDED_BG": "#EAF7EB", "DIFF_REMOVED_BG": "#FCF1F3", "DIFF_ADDED_WORD": "#CFEDD4", "DIFF_REMOVED_WORD": "#FADFE4"},
                 strip_dark=("#94501E", "#C47A2C", "#E4A848", "#F6D27A", "#FFF2C8"),
                 strip_light=("#FCE49E", "#EEBE5E", "#D69238", "#AE6424", "#4A88C6"),
                 marks_dark={"a": "#D69238", "b": "#FFF2C8", "c": "#94501E"},
                 marks_light={"a": "#C47A2C", "b": "#D69238", "c": "#94501E"},
                 listed=False),
    "desert-twilight": Look("Desert, twilight", "Dunes under a bright star at dusk", "desert",
                 {"BRAND": "#C8704E", "BRAND_SHIMMER": "#F8A848", "ACCENT": "#8AA0E0", "TEXT": "#F8F2F0", "DIM": "#AA9CA0", "SUBTLE": "#3A2A2C", "USER_BG": "#26191C", "PROMPT_BORDER": "#7E6066", "SUCCESS": "#7FE0B4", "ERROR": "#FF7A90", "DIFF_ADDED_BG": "#0E2E24", "DIFF_REMOVED_BG": "#36142A", "DIFF_ADDED_WORD": "#1E6A50", "DIFF_REMOVED_WORD": "#70284E"},
                 {"BRAND": "#9A5238", "BRAND_SHIMMER": "#C8704E", "ACCENT": "#2C3A90", "TEXT": "#22140F", "DIM": "#68544E", "SUBTLE": "#9E8880", "USER_BG": "#F6EEEA", "PROMPT_BORDER": "#9E8880", "SUCCESS": "#1E6E4A", "ERROR": "#B8264F", "DIFF_ADDED_BG": "#EAF7EB", "DIFF_REMOVED_BG": "#FCF1F3", "DIFF_ADDED_WORD": "#CFEDD4", "DIFF_REMOVED_WORD": "#FADFE4"},
                 strip_dark=("#0F1A42", "#433F74", "#824230", "#C8704E", "#F8A848"),
                 strip_light=("#C4D0F4", "#A8B6EC", "#D89466", "#9A5238", "#2C3A70"),
                 marks_dark={"a": "#C8704E", "b": "#F4F2FF", "c": "#824230"},
                 marks_light={"a": "#C8704E", "b": "#2C3A70", "c": "#9A5238"},
                 listed=False),
    "desert-night": Look("Desert, night", "Dunes under the Milky Way and a crescent moon", "desert",
                 {"BRAND": "#7E90AA", "BRAND_SHIMMER": "#D0DAF8", "ACCENT": "#F4D08A", "TEXT": "#F2F4F8", "DIM": "#98A0B4", "SUBTLE": "#262C3C", "USER_BG": "#161A28", "PROMPT_BORDER": "#5A6480", "SUCCESS": "#7FE0B4", "ERROR": "#FF7A90", "DIFF_ADDED_BG": "#0E2E24", "DIFF_REMOVED_BG": "#36142A", "DIFF_ADDED_WORD": "#1E6A50", "DIFF_REMOVED_WORD": "#70284E"},
                 {"BRAND": "#526380", "BRAND_SHIMMER": "#7C8AB8", "ACCENT": "#8A5008", "TEXT": "#141824", "DIM": "#566074", "SUBTLE": "#848EA4", "USER_BG": "#E8ECF4", "PROMPT_BORDER": "#848EA4", "SUCCESS": "#1E6E4A", "ERROR": "#B8264F", "DIFF_ADDED_BG": "#EAF7EB", "DIFF_REMOVED_BG": "#FCF1F3", "DIFF_ADDED_WORD": "#CFEDD4", "DIFF_REMOVED_WORD": "#FADFE4"},
                 strip_dark=("#0C1430", "#223056", "#46547E", "#7E90AA", "#F4F2E4"),
                 strip_light=("#B8C4EC", "#7E90AA", "#526380", "#28344E", "#0C1430"),
                 marks_dark={"a": "#7E90AA", "b": "#F4F2E4", "c": "#46547E"},
                 marks_light={"a": "#7C8AB8", "b": "#28344E", "c": "#526380"},
                 listed=False),
})


@dataclass(frozen=True)
class Cycle:
    """A scene that follows the time of day: its name in /config, a line on it, and the look it takes from each hour
    on, until the next, by the hour the window opens."""

    label: str
    description: str
    hours: tuple[tuple[int, str], ...]


AUTO = "auto"
OFF = "off"
DEFAULT_SCENE = AUTO
# The scenes that follow the time of day, in the order /config lists them, before the looks of one picture.
CYCLES: Mapping[str, Cycle] = MappingProxyType({
    AUTO: Cycle("Auto", "By the time of day: blossom by day, the meadow in the evening, the Milky Way at night",
                ((0, "violet"), (6, "sakura"), (17, "golden"), (20, "violet"))),
    "cabin": Cycle("Snow cabin", "A log cabin in snowy pines: dawn, then day, and the moon from 6 in the evening",
                   ((0, "cabin-night"), (6, "cabin-dawn"), (9, "cabin-day"), (18, "cabin-night"))),
    "desert": Cycle("Desert", "Dunes: the sun by day, a bright star at dusk, the Milky Way at night",
                    ((0, "desert-night"), (7, "desert-day"), (17, "desert-twilight"), (20, "desert-night"))),
})
AUTO_HOURS = CYCLES[AUTO].hours
# The names a look sets besides its own, each from one of them: they are the same colour in every palette.
LOOK_ALSO = {"METER_FILL": "ACCENT", "SCROLLBAR": "SUBTLE", "BYPASS": "ERROR", "CODE_INLINE": "ACCENT"}
# The working line's glyphs, by family. Each is plain text and one cell wide, as `WORKING_FRAMES` (below).
FAMILY_FRAMES: Mapping[str, tuple[str, ...]] = MappingProxyType({
    "blossom": ("·", "✿", "❀", "✿"),
    "meadow": ("·", "✢", "✶", "✸", "✹", "✺", "✹", "✸", "✶", "✢"),
    "night": ("·", "+", "✦", "✧", "✦", "+"),
    "lighthouse": ("·", "∗", "✶", "✺", "✶", "∗"),
    "fjord": ("·", "⋆", "✧", "✦", "✧", "⋆"),
    "rain": ("╱", "╱", "·", "∘", "◌"),
    "alien": ("·", "∗", "✦", "✧", "✶", "✧", "✦", "∗"),
    "fireflies": ("·", "⋆", "✧", "✦", "✧", "⋆"),
    "deer": ("·", "∗", "✻", "❋", "✻", "∗"),
    "cabin": ("·", "∗", "❅", "❆", "❅", "∗"),
    "desert": ("·", "+", "✢", "✦", "✢", "+"),
})


def cycle_look(cycle: str, hour: int) -> str:
    """The look a scene that follows the time of day (`CYCLES`) takes at an hour of the day, 0 to 23."""
    hours = CYCLES[cycle].hours
    found = hours[0][1]
    for start, key in hours:
        if hour >= start:
            found = key
    return found


def auto_look(hour: int) -> str:
    """The look `auto` takes at an hour of the day, 0 to 23."""
    return cycle_look(AUTO, hour)

# The colour names, set by `use` (the default theme's at import).
BRAND: str
BRAND_SHIMMER: str
TEXT: str
DIM: str
SUBTLE: str
PROMPT_BORDER: str
ACCENT: str
PLAN: str
ACCEPT_EDITS: str
SHELL: str
SUCCESS: str
ERROR: str
WARNING: str
BYPASS: str
DIFF_ADDED_BG: str
DIFF_REMOVED_BG: str
DIFF_ADDED_WORD: str
DIFF_REMOVED_WORD: str
USER_BG: str
SELECTION_BG: str
METER_FILL: str
METER_EMPTY: str
SCROLLBAR: str
TASK_COLOURS: tuple[str, ...]
CODE: str
CODE_INLINE: str
FOREGROUND: str
LINK: str
LIST_MARK: str
TEXTUAL_THEME: str  # Textual's own theme that goes with this one

# --- Glyphs ----------------------------------------------------------------------------------------

BULLET = "●"
RESULT = "⎿"
THINKING = "✻"
MARK = (" ▄▀▀▀▄ ", "▄█▄▄▄█▄", "▀ ▀ ▀ ▀")  # abc's mark in the header, a bridge: one line for each of the header's
# What the working line says while a turn runs, and the line that closes it: a pair a turn, taken in order. Add a pair
# to have the words change from turn to turn.
WORKING_WORDS = (("Working", "Worked"),)
# Every glyph here is plain text: none has an emoji form, which a terminal may draw in colour (U+2733, the
# eight-spoked asterisk, was a frame, and Windows Terminal can draw it as a green emoji; `test_chat_plain_glyphs.py`).
MARK_FRAMES = ("·", "✢", "✶", "✻", "✽")  # with no scene; a scene's family has its own (`FAMILY_FRAMES`)
WORKING_FRAMES: tuple[str, ...] = MARK_FRAMES  # the frames in use, set by `use`
STRIP: tuple[str, ...] = ()  # the working strip's colours of the look in use, none with no look; set by `use`
POINTER = "❯"
PLAN_ICON = "⏸"
FAST_ICON = "⏵⏵"
MARKER = "※"

# --- Mode styles -----------------------------------------------------------------------------------
# The contract names plan mode (`plan_mode_id`) but not the others, so a mode is styled by its id
# and label: the first mode is the default, plan is plan, a mode that accepts edits is purple and a
# mode that bypasses or skips permissions is red. Anything else is shown by name in the default look.

MODE_DEFAULT = "default"
MODE_PLAN = "plan"
MODE_ACCEPT = "accept"
MODE_BYPASS = "bypass"
MODE_OTHER = "other"

MODE_COLOURS: dict[str, str]  # a mode's style -> its colour, built by `use`


def mode_style(mode_id: str | None, label: str, *, is_first: bool, plan_mode_id: str | None) -> str:
    words = f"{mode_id or ''} {label}".lower()
    if plan_mode_id is not None and mode_id == plan_mode_id:
        return MODE_PLAN
    if "bypass" in words or "skip" in words or "danger" in words or "yolo" in words or "full access" in words:
        return MODE_BYPASS
    if "accept" in words or "auto edit" in words or "autoedit" in words:
        return MODE_ACCEPT
    if is_first:
        return MODE_DEFAULT
    return MODE_OTHER


def _mode_colours() -> dict[str, str]:
    return {
        MODE_DEFAULT: DIM,
        MODE_PLAN: PLAN,
        MODE_ACCEPT: ACCEPT_EDITS,
        MODE_BYPASS: BYPASS,
        MODE_OTHER: DIM,
    }


# --- Switching -------------------------------------------------------------------------------------

_current = DEFAULT_THEME
_look: str | None = None  # the scene's look in use (`LOOKS`), or None: no scene


def current() -> str:
    """The name of the theme in use."""
    return _current


def look() -> str | None:
    """The key of the scene's look in use, or None when no scene is."""
    return _look


def use(name: str) -> bool:
    """Makes `name` the theme in use: the module's colour names take its palette's values, with the scene's look in use
    over them, and what is made from them (`MODE_COLOURS`, `CSS`, `WORKING_FRAMES`) is built again. False, and nothing
    changes, for a name abc has no theme of."""
    global _current, TEXTUAL_THEME, MODE_COLOURS, CSS, WORKING_FRAMES, STRIP
    found = THEMES.get(name)
    if found is None:
        return False
    globals().update(found.colours)
    over = LOOKS.get(_look) if _look is not None else None
    if over is not None:
        colours = over.light if found.textual == "textual-light" else over.dark
        globals().update(colours)
        globals().update({also: colours[source] for also, source in LOOK_ALSO.items()})
    WORKING_FRAMES = FAMILY_FRAMES[over.family] if over is not None else MARK_FRAMES
    if over is None:
        STRIP = ()
    else:
        STRIP = over.strip_light if found.textual == "textual-light" else over.strip_dark
    _current, TEXTUAL_THEME = name, found.textual
    MODE_COLOURS = _mode_colours()
    CSS = _css()
    return True


def use_look(key: str | None) -> bool:
    """Puts the scene's look `key` over the theme in use, or takes it off with None, and builds again what is made from
    the colours (`use`). False, and nothing changes, for a key abc has no look of."""
    global _look
    if key is not None and key not in LOOKS:
        return False
    _look = key
    return use(_current)


def _css() -> str:
    """The stylesheet, from the colours in use."""
    return f"""
Screen {{
    background: ansi_default;
    color: {TEXT};
    layers: base;
    scrollbar-size-vertical: 1;
    scrollbar-color: {SCROLLBAR};
    scrollbar-color-hover: {DIM};
    scrollbar-color-active: {DIM};
    scrollbar-background: ansi_default;
    scrollbar-background-hover: ansi_default;
    scrollbar-background-active: ansi_default;
    scrollbar-corner-color: ansi_default;
}}

#transcript {{
    height: 1fr;
    scrollbar-size-vertical: 1;
    scrollbar-color: {SCROLLBAR};
    scrollbar-background: ansi_default;
    background: ansi_default;
    padding: 0 1 0 0;
}}

Transcript {{
    layers: floor default;
}}
Transcript > .floor {{
    layer: floor;
    width: 1;
    height: 100%;
    background: ansi_default;
}}

TranscriptBlock {{
    height: auto;
    width: 1fr;
}}

.row {{
    height: auto;
    width: 1fr;
    margin: 1 0 0 0;
}}
.row.nested {{
    margin: 0;
}}
.row.folded {{
    height: 0;
    margin: 0;
    overflow: hidden;
}}

WelcomeBox {{
    width: 1fr;
    height: auto;
    text-wrap: nowrap;
    text-overflow: ellipsis;
}}

UserRow {{
    background: {USER_BG};
    color: {TEXT};
    padding: 0 1 0 0;
}}

AssistantRow {{
    layout: horizontal;
}}
AssistantRow > .gutter {{
    width: 2;
    height: 1;
    color: {TEXT};
}}
AssistantRow > Markdown {{
    width: 1fr;
    height: auto;
    padding: 0;
    margin: 0;
    background: ansi_default;
    color: {TEXT};
}}
AssistantRow Markdown > MarkdownParagraph {{
    margin: 0 0 1 0;
}}
AssistantRow Markdown > MarkdownBlock:last-child {{
    margin-bottom: 0;
}}
AssistantRow MarkdownH1, AssistantRow MarkdownH2, AssistantRow MarkdownH3,
AssistantRow MarkdownH4, AssistantRow MarkdownH5, AssistantRow MarkdownH6 {{
    content-align: left top;
    background: ansi_default;
    color: {TEXT};
    text-style: bold;
    margin: 0 0 1 0;
    width: 1fr;
}}
AssistantRow MarkdownH1 {{
    text-style: bold underline;
}}
AssistantRow MarkdownFence {{
    margin: 0 0 1 0;
    padding: 0 1;
    background: ansi_default;
    border-left: vkey {SCROLLBAR};
}}
AssistantRow MarkdownBlockQuote {{
    background: ansi_default;
    border-left: outer {DIM};
}}
AssistantRow MarkdownBulletList, AssistantRow MarkdownOrderedList {{
    margin: 0 0 1 0;
}}
AssistantRow MarkdownBullet {{
    color: {DIM};
}}
AssistantRow MarkdownHorizontalRule {{
    border-bottom: solid {SCROLLBAR};
}}
MarkdownFence {{
    color: {CODE};
}}
/* Textual's light look paints a table's background (`white 30%`, laid over black): none, in either theme */
MarkdownTable {{
    background: ansi_default;
}}
/* Textual's dark header colour ($primary, #0178D4) is 4.6:1 on black and under 4.5:1 on a dark grey terminal: dark
takes its own blue of the same family */
MarkdownTableContent > .header:dark {{
    color: {LIST_MARK};
}}
MarkdownBlock > .code_inline {{
    color: {CODE_INLINE};
}}
Markdown * {{
    link-color: {LINK};
}}

StepRow {{
    layout: vertical;
}}
StepRow > .head {{
    height: auto;
}}
StepRow > .result {{
    height: auto;
    color: {DIM};
}}
StepRow > .diff {{
    height: auto;
    padding: 0 0 0 5;
}}
StepRow > .kids {{
    height: auto;
    padding: 0 0 0 2;
}}

ThinkingRow {{
    color: {DIM};
    text-style: italic;
}}

NoticeRow {{
    color: {DIM};
}}
ErrorRow {{
    color: {ERROR};
}}
MarkerRow {{
    color: {DIM};
    text-style: italic;
}}

#transcript.away {{
    display: none;
}}
#subhead {{
    height: 1;
    display: none;
    padding: 0 1 0 0;
    color: {DIM};
}}
#subhead.on {{
    display: block;
}}
#subview {{
    height: 1fr;
    display: none;
    scrollbar-size-vertical: 1;
    scrollbar-color: {SCROLLBAR};
    scrollbar-background: ansi_default;
    background: ansi_default;
    padding: 0 1 0 0;
}}
#subview.on {{
    display: block;
}}

#bottom {{
    height: auto;
    dock: bottom;
}}

#working {{
    height: 1;
    margin: 1 0 0 0;
    display: none;
}}
#working.on {{
    display: block;
}}

#queued {{
    height: auto;
    color: {DIM};
    display: none;
    padding: 0 0 0 2;
}}
#queued.on {{
    display: block;
    margin: 1 0 0 0;
}}

#shortcuts {{
    height: auto;
    display: none;
    margin: 1 0 0 0;
}}
#shortcuts.on {{
    display: block;
}}

#menu {{
    height: auto;
    display: none;
    padding: 0 1;
}}
#menu.on {{
    display: block;
}}

#prompt-box {{
    height: auto;
    border-top: solid {PROMPT_BORDER};
    border-bottom: solid {PROMPT_BORDER};
    margin: 1 0 0 0;
    layout: horizontal;
}}
#prompt-box.hidden {{ display: none; }}
#prompt-box.stripped {{
    border-top: none;
    margin: 0;
}}
#prompt-strip {{
    height: 1;
    margin: 1 0 0 0;
    display: none;
}}
#prompt-strip.on {{ display: block; }}
#prompt-box > .caret {{
    width: 2;
    height: 1;
    color: {TEXT};
}}

PromptArea {{
    height: auto;
    max-height: 10;
    min-height: 1;
    width: 1fr;
    border: none;
    padding: 0;
    background: ansi_default;
    color: {FOREGROUND};
    scrollbar-size-vertical: 1;
}}
PromptArea .text-area--placeholder {{
    color: {DIM};
}}
PromptArea:focus {{
    border: none;
    background: ansi_default;
}}
PromptArea .text-area--cursor-line {{
    background: ansi_default;
}}

ChoiceBox, ApprovalBox {{
    height: auto;
    border-top: solid {ACCENT};
    padding: 0 1;
    margin: 1 0 0 0;
    display: none;
}}
DottedRule {{
    height: 1;
}}
DottedRule.under {{
    margin: 0 0 1 0;
}}
ApprovalBox > .title {{
    margin: 0 0 1 0;
}}
ChoiceBox.on, ApprovalBox.on {{
    display: block;
}}
ApprovalBox > .detail-scroll {{
    height: auto;
    max-height: 16;
}}
ApprovalBox Markdown {{
    background: ansi_default;
    color: {FOREGROUND};
    padding: 0 1;
    margin: 0;
}}
ApprovalBox MarkdownBullet {{
    color: {LIST_MARK};
}}
ApprovalBox Markdown > MarkdownBlock:last-child {{
    margin-bottom: 0;
}}
ApprovalBox MarkdownH1, ApprovalBox MarkdownH2, ApprovalBox MarkdownH3 {{
    content-align: left top;
    background: ansi_default;
    color: {TEXT};
    text-style: bold;
    margin: 0 0 1 0;
}}
ApprovalBox > PromptArea, ApprovalBox > .edit {{
    border: round {DIM};
    color: {FOREGROUND};
    max-height: 8;
    margin: 0 0 1 0;
}}
/* Textual paints the box behind its text box ($surface), the track of the scrollbars abc gives no colours of its own,
and a matching bracket ($foreground 30%, laid over black): dark keeps the look it had, light draws on the terminal's
background, with the screen's scrollbar and a pale mark behind the bracket */
ApprovalBox > .edit:light, ApprovalBox > .edit:light .text-area--cursor-line {{
    background: ansi_default;
}}
ApprovalBox > .edit:light .text-area--matching-bracket {{
    background: {USER_BG};
}}
/* The cursor's cell in a text box. abc runs Textual with the terminal's own colours, so Textual's rule for that
(`:ansi`) turns the cell's colours round (reverse) and its light rule gives the colours a block takes unturned: drawn
turned round, by the bytes abc writes, the block was a pale grey on white (#E7E7E7, 1.24 to 1), and in dark #121212
on black (1.12 to 1). In both: not turned round, a block of the text colour with the character under it in the
colour behind a user message */
PromptArea .text-area--cursor, ApprovalBox > .edit .text-area--cursor {{
    color: {USER_BG};
    background: {TEXT};
    text-style: none;
}}
ApprovalBox > .edit:light, ApprovalBox > .detail-scroll:light, PromptArea:light {{
    scrollbar-color: {SCROLLBAR};
    scrollbar-color-hover: {DIM};
    scrollbar-color-active: {DIM};
    scrollbar-background: ansi_default;
    scrollbar-background-hover: ansi_default;
    scrollbar-background-active: ansi_default;
}}

#footer {{
    height: 1;
    layout: horizontal;
    padding: 0 2;
}}
#footer > .left {{
    width: 1fr;
    height: 1;
}}
#footer > .right {{
    width: auto;
    height: 1;
    color: {DIM};
}}

#tasks {{
    height: auto;
    max-height: 8;
    padding: 0 2;
}}
TaskRow {{
    height: 1;
    color: {DIM};
}}
TaskRow:focus {{
    background: {USER_BG};
}}
/* In dark no band behind a focused row: the task colours, the dim parts and a failed row's red read at 4.5:1 only on a
background near black, which would not show. The pointer in place of the bullet marks the row */
TaskRow:focus:dark {{
    background: ansi_default;
}}
TaskRow.gone {{
    display: none;
}}

Screen > .screen--selection {{
    background: {SELECTION_BG};
}}
/* In dark selected text is drawn in TEXT, as terminals do (a link keeps LINK): most of dark's colours do not read on
the selection */
Screen:dark > .screen--selection {{
    color: {TEXT};
}}
"""


CSS: str  # the stylesheet, built by `use`
use(DEFAULT_THEME)
