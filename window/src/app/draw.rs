//! How the window is drawn: from the bottom up, what is under the conversation takes its lines and the conversation the
//! rest. What can be clicked is noted as it is drawn.

use super::{App, words};
use crate::dialog::{Sheet, in_view};
use crate::editor::Editor;
use crate::facts::Mode;
use crate::prompt::Prompt;
use crate::settings;
use crate::style::{Ln, Palette, Run};
use crate::transcript::{Art, text_lines};
use crate::vim::Vim;
use ratatui::Frame;
use ratatui::buffer::Buffer;
use ratatui::layout::{Position, Rect};
use ratatui::style::{Color, Style};
use std::time::Instant;
use unicode_width::UnicodeWidthStr;

const PROMPT_MOST: usize = 10;
const TASKS_MOST: usize = 8;
/// The conversation's lines that stay in view over a dialog.
const KEPT_LINES: u16 = 3;
const POINTER: &str = "❯ ";
/// How far the working word's bright spot, the strip's bead and its band go in a frame.
const SHIMMER: f32 = 1.4;
const BEAD: usize = 3;
const DRIFT: f32 = 0.6;

/// What is drawn somewhere and can be clicked.
#[derive(Clone, Copy)]
pub enum Hit {
    Conversation,
    Prompt,
    Menu(usize),
    Task(usize),
    Spot(usize),
}

impl App {
    pub fn draw(&mut self, frame: &mut Frame) {
        let area = frame.area();
        if area.is_empty() {
            return;
        }
        let buf = frame.buffer_mut();
        let width = area.width as usize;
        // The theme's page under everything: on the terminal's own, light's text would be black on black.
        buf.set_style(area, self.skin.palette.fg("TEXT").bg(self.skin.palette.get("PAGE")));

        let lit = self.pointer.map(|at| (at, self.skin.palette.get("USER_BG")));
        let mut under = Stack { buf, area, hits: Vec::new(), lit };
        let shown = self.tasks.shown();
        let at = self.tasks.at.and_then(|n| shown.iter().position(|s| *s == n)).unwrap_or(0);
        let rows = in_view(at, shown.len(), TASKS_MOST);
        for n in shown[rows].iter().rev() {
            under.line(&self.tasks.line(*n, width, &self.skin.palette), Some(Hit::Task(*n)));
        }
        let asked = self.dialog.is_some() || !self.asks.is_empty();
        if !asked || self.flash.is_some() {
            under.line(&self.footer(width), None);
        }
        let most = under.area.height.saturating_sub(KEPT_LINES) as usize;
        let palette = &self.skin.palette;
        let (private, talks) = (self.private_open(), self.talking());
        if talks {
            let sheet = self.chat.draw(width.saturating_sub(4).max(1), most, palette);
            under.sheet(&sheet, Some(&mut self.chat.editor), palette);
        } else if let Some(ask) = self.asks.front_mut().filter(|_| !private) {
            let sheet = ask.draw(width.saturating_sub(4).max(1), most, palette);
            under.sheet(&sheet, Some(&mut ask.editor), palette);
        } else if let Some(dialog) = &mut self.dialog {
            let sheet = dialog.draw(width.saturating_sub(4).max(1), most, palette, &self.facts);
            under.sheet(&sheet, dialog.editor(), palette);
        } else {
            let strip = self.working.is_some() && settings::saved(&self.facts, &["strip"]).as_deref() != Some("off");
            let edge = if strip && !self.skin.strip.is_empty() {
                strip_line(&self.skin.strip, self.frame, width)
            } else {
                Ln::of(palette.fg(border(self.facts.mode().0)), "─".repeat(width))
            };
            prompt_box(&mut under, &mut self.prompt, &edge, palette, border(self.facts.mode().0));
            let (menu, first) = self.prompt.menu_lines(width, palette);
            for (n, line) in menu.iter().enumerate().rev() {
                under.line(line, Some(Hit::Menu(first + n)));
            }
            for line in self.prompt.shortcut_lines(palette).iter().rev() {
                under.line(line, None);
            }
        }
        if private && !self.asks.is_empty() {
            let waits = Ln::of(palette.fg("WARNING"), "  Your agent asks something: Esc closes this and shows it");
            under.line(&waits, None);
        }
        let waiting = |texts: &[String], mark: &str| -> Vec<Vec<Run>> {
            let line =
                |t: &String| vec![(format!("  {POINTER}{}", t.replace('\n', " ")), "DIM"), (mark.into(), "SUBTLE")];
            texts.iter().map(line).collect()
        };
        let lines = if talks {
            Vec::new()
        } else if let Some(n) = self.tasks.open {
            waiting(&self.tasks.list[n].waiting, " · on its way")
        } else {
            let mut lines = waiting(&self.steering, " · going into this turn");
            lines.extend(waiting(&self.queued, ""));
            lines
        };
        for line in text_lines(&lines, width, 0, false, palette).iter().rev() {
            under.line(line, None);
        }
        if let Some(since) = if talks { self.chat.since } else { self.working } {
            under.line(&Ln::default(), None);
            under.line(&self.working_line(since), None);
        } else if let Some(at) = self.resuming.as_ref().filter(|_| !talks) {
            let mut line = Ln::of(palette.fg("BRAND"), format!("Resuming at {at}"));
            line.push(palette.fg("DIM"), &format!(" · {} to cancel", self.esc()));
            under.line(&Ln::default(), None);
            under.line(&line, None);
        }
        under.line(&Ln::default(), None);

        let Stack { area: mut view, mut hits, .. } = under;
        let rows = self.scene.as_ref().map_or(0, |s| s.rows(area.width, area.height)) as usize;
        let (scene, scene_rows) =
            if talks || self.tasks.open.is_some() { (None, 0) } else { (self.scene.as_ref(), rows) };
        let art = Art { picture: self.skin.picture(self.frame), scene, scene_rows };
        if let Some(n) = self.tasks.open.filter(|_| !talks && !view.is_empty()) {
            self.tasks.head(n, width, palette).draw(buf, view.x, view.y, view.width);
            (view.y, view.height) = (view.y + 1, view.height - 1);
        }
        let painter = match self.tasks.open {
            _ if talks => &mut self.chat.painter,
            Some(n) => &mut self.tasks.list[n].painter,
            None => &mut self.painter,
        };
        painter.view.layout(view.width, view.height, palette, &art);
        painter.view.draw(buf, view, palette, &art);
        hits.push((view, Hit::Conversation));
        self.hits = hits;
    }

    /// What Esc has to be pressed for to reach the agent: vim takes the first one while text is typed.
    fn esc(&self) -> &'static str {
        if !self.talking() && self.prompt.vim.as_ref().is_some_and(Vim::types) { "esc esc" } else { "esc" }
    }

    fn working_line(&self, since: Instant) -> Ln {
        let (palette, glyphs) = (&self.skin.palette, &self.skin.glyphs);
        let mut line = Ln::of(palette.fg("BRAND"), format!("{} ", glyphs[self.frame % glyphs.len()]));
        let word = "Working…";
        let spot = (self.frame as f32 * SHIMMER) % (word.width() as f32 + 8.0) - 4.0;
        for (n, c) in word.chars().enumerate() {
            let bright = self.skin.scene.is_some() && (n as f32 - spot).abs() < 1.5;
            line.push(palette.fg(if bright { "BRAND_SHIMMER" } else { "BRAND" }), c.encode_utf8(&mut [0; 4]));
        }
        line.push(palette.fg("DIM"), &format!(" ({}s · {} to interrupt)", since.elapsed().as_secs(), self.esc()));
        line
    }

    fn footer(&self, width: usize) -> Ln {
        let (palette, facts) = (&self.skin.palette, &self.facts);
        let (mode, label) = facts.mode();
        let dim = |text: &str| Ln::of(palette.fg("DIM"), format!("  {text}"));
        let mut left = if let Some((text, _)) = &self.flash {
            dim(text)
        } else if self.prompt.searching() {
            dim("type to search · ctrl+r or ↑/↓ move · enter take it · esc back")
        } else if self.prompt.editor.text.starts_with('!') {
            dim("! shell: runs here at once, and the agent sees the result with your next message")
        } else if let Some(task) = self.tasks.open.map(|n| &self.tasks.list[n]).filter(|task| task.told.messages) {
            dim(&format!("enter sends to {} · esc back", task.name()))
        } else if self.tasks.at.is_some() {
            dim("↑/↓ move · enter open · x stop · esc back")
        } else {
            let (mark, name) = match mode {
                Mode::Asks => ("", if label.is_empty() || label == "default" { "manual mode" } else { &label }),
                Mode::Plan => ("‖ ", "plan mode"),
                _ => ("⏵⏵ ", label.as_str()),
            };
            let mut line = Ln::of(palette.fg(colour(mode)), format!("  {mark}{name} on"));
            let more = if !self.queued.is_empty() {
                "ctrl+enter sends it now".into()
            } else if let Some(vim) = &self.prompt.vim {
                vim.mode().to_string()
            } else if mode == Mode::Asks {
                "? for shortcuts".into()
            } else {
                "shift+tab to change".to_string()
            };
            line.push(palette.fg("DIM"), &format!(" · {more}"));
            line
        };
        let fast = facts.ready.capabilities.fast.as_ref().map_or("fast", |f| &f.label);
        let fast = (facts.ready.fast == Some(true)).then(|| fast.to_string());
        let context = facts.context_left().map(|n| format!("{n}% context left"));
        let right = words([Some(facts.model_label()), fast, facts.ready.effort.clone(), context], " · ");
        let gap = width.saturating_sub(2 + left.width() + right.width()).max(2);
        left.push(palette.fg("DIM"), &format!("{}{right}", " ".repeat(gap)));
        left
    }
}

/// What is under the conversation, put on from the bottom up.
struct Stack<'a> {
    buf: &'a mut Buffer,
    area: Rect, // what is left over it
    hits: Vec<(Rect, Hit)>,
    lit: Option<(Position, Color)>, // where the pointer is, and what a row it can click is lit with
}

impl Stack<'_> {
    /// The place of the next `lines` lines.
    fn take(&mut self, lines: u16) -> Rect {
        let lines = lines.min(self.area.height);
        self.area.height -= lines;
        Rect::new(self.area.x, self.area.bottom(), self.area.width, lines)
    }
    fn line(&mut self, line: &Ln, hit: Option<Hit>) {
        let place = self.take(1);
        if place.height == 1 {
            line.draw(self.buf, place.x, place.y, place.width);
            self.click(place, hit);
        }
    }
    fn click(&mut self, place: Rect, hit: Option<Hit>) {
        let Some(hit) = hit else { return };
        if let Some((_, colour)) = self.lit.filter(|(at, _)| place.contains(*at)) {
            self.buf.set_style(place, Style::new().bg(colour));
        }
        self.hits.push((place, hit));
    }
    /// A dialog under its rule, two cells in from both edges.
    fn sheet(&mut self, sheet: &Sheet, editor: Option<&mut Editor>, palette: &Palette) {
        let place = self.take(sheet.lines.len() as u16 + 1);
        let rule = Ln::of(palette.fg(sheet.colour.unwrap_or("ACCENT")), "─".repeat(place.width as usize));
        rule.draw(self.buf, place.x, place.y, place.width);
        let inner = Rect::new(place.x + 2, place.y + 1, place.width.saturating_sub(4), place.height.saturating_sub(1));
        for (n, line) in sheet.lines.iter().enumerate().take(inner.height as usize) {
            line.draw(self.buf, inner.x, inner.y + n as u16, inner.width);
        }
        for (line, cells, pick) in &sheet.spots {
            let spot = Rect::new(inner.x + cells.start as u16, inner.y + *line as u16, cells.len() as u16, 1);
            self.click(spot.intersection(inner), Some(Hit::Spot(*pick)));
        }
        if let Some((editor, (at, lines))) = editor.zip(sheet.editor) {
            let box_ = Rect::new(inner.x, inner.y + at as u16, inner.width, lines as u16).intersection(inner);
            editor.draw(self.buf, box_, palette);
        }
    }
}

fn prompt_box(under: &mut Stack, prompt: &mut Prompt, edge: &Ln, palette: &Palette, border: &str) {
    let room = under.area.width.saturating_sub(POINTER.width() as u16);
    let lines = prompt.editor.layout(room as usize, PROMPT_MOST) as u16;
    under.line(&Ln::of(palette.fg(border), "─".repeat(under.area.width as usize)), None);
    let place = under.take(lines);
    under.line(edge, None);
    if place.height == 0 {
        return;
    }
    Ln::of(palette.fg("TEXT"), POINTER).draw(under.buf, place.x, place.y, place.width);
    let text = Rect::new(place.right() - room, place.y, room, place.height);
    under.hits.push((text, Hit::Prompt));
    let cursor = prompt.editor.draw(under.buf, text, palette);
    if prompt.editor.text.is_empty() {
        let hint = prompt.hint();
        // the cursor stands on the hint's first letter
        let (first, rest) = hint.split_at(hint.chars().next().map_or(0, char::len_utf8));
        Ln::of(palette.fg("DIM"), rest).draw(under.buf, cursor.0 + 1, cursor.1, room.saturating_sub(1));
        Ln::of(Style::new(), first).draw(under.buf, cursor.0, cursor.1, 1);
    }
}

/// The prompt's top edge while abc works: a band of the scene's colours that drifts, and a bright bead over it.
fn strip_line(colours: &[Color], frame: usize, width: usize) -> Ln {
    let many = colours.len();
    let bead = (frame * BEAD) % (width + 20);
    let mut line = Ln::default();
    for x in 0..width {
        let colour = match bead.abs_diff(x + 10) {
            0..2 => colours[many - 1],
            2..5 => colours[many.saturating_sub(2)],
            _ => {
                let along = ((x as f32 + frame as f32 * DRIFT) % width as f32) / width as f32;
                colours[(along * many.saturating_sub(2) as f32) as usize]
            }
        };
        line.push(Style::new().fg(colour), "▀");
    }
    line
}

/// The colour of a mode's name, and of the prompt's edges under it.
fn colour(mode: Mode) -> &'static str {
    match mode {
        Mode::Asks | Mode::Other => "DIM",
        Mode::Plan => "PLAN",
        Mode::Accepts => "ACCEPT_EDITS",
        Mode::Bypasses => "BYPASS",
    }
}
fn border(mode: Mode) -> &'static str {
    if matches!(mode, Mode::Asks | Mode::Other) { "PROMPT_BORDER" } else { colour(mode) }
}
