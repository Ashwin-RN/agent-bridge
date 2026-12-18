//! The conversation: rows laid out once and kept, so a frame costs only what is in view and a piece of an answer only
//! the paragraph it is in.

use crate::code::{Coloured, Line, lang_of};
use crate::diff::Line as DiffLine;
use crate::md::Md;
use crate::scene::Scene;
use crate::style::{Ln, Palette, Run, cut, wrap};
use ratatui::buffer::Buffer;
use ratatui::layout::Rect;
use ratatui::style::Style;
use unicode_width::UnicodeWidthStr;

const GUTTER: &str = "● ";
/// Cells before a diff.
const DIFF_INDENT: usize = 5;

/// What a row is made of, kept with its colours' names, so that a new theme only lays it out again.
pub enum Part {
    /// Styled lines: `hang` is how far a wrapped line is moved in, `wrap: false` cuts a long line with an ellipsis.
    Text {
        lines: Vec<Vec<Run>>,
        hang: usize,
        wrap: bool,
    },
    Answer(Box<Md>),
    Diff {
        lines: Vec<DiffLine>,
        code: Coloured,
    },
    /// The header: words beside the skin's small picture.
    Head(Vec<Vec<Run>>),
    /// The opening scene, over the whole width.
    Scene,
}

/// What rows draw that moves by itself.
pub struct Art<'a> {
    pub picture: &'a [Ln],
    pub scene: Option<&'a Scene>,
    pub scene_rows: usize, // 0 in a window too small for it
}

impl Part {
    /// `path`: the file, whose ending names its language.
    pub fn diff(lines: Vec<DiffLine>, path: &str) -> Part {
        Part::Diff { lines, code: Coloured::new(lang_of(path)) }
    }
    pub fn answer() -> Part {
        Part::Answer(Box::default())
    }
}

pub struct Row {
    pub id: u64,
    pub parts: Vec<Part>,
    pub top: usize, // blank lines above it
    pub indent: u16,
    pub bg: Option<&'static str>,
    laid: Vec<Vec<Ln>>, // the lines of each part; an answer keeps its own
    height: usize,      // with the blank lines above it
    width: u16,         // the width it was laid out at; 0: not laid out
    waits: bool,        // some of its code has colours to come
}

impl Row {
    pub fn new(id: u64, parts: Vec<Part>) -> Row {
        Row { id, parts, top: 1, indent: 0, bg: None, laid: Vec::new(), height: 0, width: 0, waits: false }
    }
}

#[derive(Default)]
pub struct Transcript {
    rows: Vec<Row>,
    starts: Vec<usize>, // where each row begins, in lines; good as far as `good`
    good: usize,
    total: usize,
    width: u16,
    height: u16,
    top: usize,
    scene_rows: usize,
    pub away: bool,                    // scrolled up: new text does not move what is in view
    picked: Option<[(usize, u16); 2]>, // the selected text: the lines and cells where it starts and where it is now
}

pub const WHEEL: i64 = 3;

impl Transcript {
    /// The row, which is laid out again from here on.
    fn touch(&mut self, id: u64) -> Option<&mut Row> {
        let at = self.rows.iter().rposition(|r| r.id == id)?;
        self.good = self.good.min(at);
        let row = &mut self.rows[at];
        row.width = 0;
        Some(row)
    }

    pub fn put(&mut self, row: Row) {
        self.rows.push(row);
    }
    pub fn put_after(&mut self, id: u64, row: Row) {
        let at = self.rows.iter().rposition(|r| r.id == id).map_or(self.rows.len(), |at| at + 1);
        self.good = self.good.min(at);
        self.rows.insert(at, row);
    }
    pub fn set(&mut self, id: u64, parts: Vec<Part>) {
        if let Some(row) = self.touch(id) {
            row.parts = parts;
        }
    }
    /// Other words for the first lines of a row.
    pub fn set_first(&mut self, id: u64, first: Part) {
        if let Some(part) = self.touch(id).and_then(|r| r.parts.first_mut()) {
            *part = first;
        }
    }
    /// The words of the header.
    pub fn set_head(&mut self, lines: Vec<Vec<Run>>) {
        let head = |r: &&Row| matches!(r.parts[..], [Part::Head(_)]);
        if let Some(id) = self.rows.iter().find(head).map(|r| r.id) {
            self.set(id, vec![Part::Head(lines)]);
        }
    }
    /// More of an answer.
    pub fn add(&mut self, id: u64, more: &str) {
        if let Some(Part::Answer(md)) = self.touch(id).and_then(|r| r.parts.last_mut()) {
            md.push(more);
        }
    }
    /// The whole of an answer, in place of what the pieces built.
    pub fn whole(&mut self, id: u64, text: &str) {
        if let Some(Part::Answer(md)) = self.touch(id).and_then(|r| r.parts.last_mut())
            && md.src != text
        {
            **md = Md::new(text);
        }
    }

    /// The theme changed: every row is laid out again.
    pub fn redo(&mut self) {
        self.again(|_| true, Md::redo);
    }
    /// Some code got its colours: the rows that wait for them are laid out again, an answer only where its code is.
    pub fn coloured(&mut self) {
        self.again(|row| row.waits, Md::recolour);
    }
    fn again(&mut self, which: impl Fn(&Row) -> bool, answer: fn(&mut Md)) {
        for (n, row) in self.rows.iter_mut().enumerate().filter(|(_, row)| which(row)) {
            row.width = 0;
            self.good = self.good.min(n);
            for part in &mut row.parts {
                if let Part::Answer(md) = part {
                    answer(md);
                }
            }
        }
    }

    /// Whether the scene or the header is in view.
    pub fn art_shows(&self) -> bool {
        let moves = |p: &Part| matches!(p, Part::Head(_) | Part::Scene);
        self.at(self.top).is_some_and(|(n, _)| self.rows[n].parts.iter().any(moves))
    }

    /// Lays out what has changed at this size and settles where the view stands.
    pub fn layout(&mut self, width: u16, height: u16, palette: &Palette, art: &Art) {
        let anchor = if self.away && width != self.width { self.at(self.top) } else { None };
        if width != self.width || art.scene_rows != self.scene_rows {
            self.good = 0;
            self.scene_rows = art.scene_rows;
            self.rows.iter_mut().filter(|r| matches!(r.parts[..], [Part::Scene])).for_each(|r| r.width = 0);
        }
        (self.width, self.height) = (width, height);
        self.starts.resize(self.rows.len(), 0);
        let from = self.good.min(self.rows.len());
        let mut at = if from == 0 { 0 } else { self.starts[from - 1] + self.rows[from - 1].height };
        let mut was_at = at;
        for n in from..self.rows.len() {
            let row = &mut self.rows[n];
            let was = row.height;
            if row.width != width {
                row.lay(width, palette, art.scene_rows);
            }
            // a row above the view that grew or shrank moves the view with it, so the text in view stays
            if self.away && anchor.is_none() && was_at + was <= self.top && was != row.height {
                self.top = (self.top + row.height).saturating_sub(was);
                was_at += row.height;
            } else {
                was_at += was;
            }
            self.starts[n] = at;
            at += row.height;
        }
        self.good = self.rows.len();
        self.total = at;
        if let Some((row, line)) = anchor {
            self.top = self.starts[row] + line.min(self.rows[row].height.saturating_sub(1));
        }
        let most = self.most();
        if !self.away || self.top >= most {
            self.top = most;
            self.away = false;
        }
    }

    fn most(&self) -> usize {
        self.total.saturating_sub(self.height as usize)
    }
    /// The row a line is in, and the line within it.
    fn at(&self, line: usize) -> Option<(usize, usize)> {
        let n = self.starts.partition_point(|s| *s <= line).checked_sub(1)?;
        (line < self.starts[n] + self.rows[n].height).then(|| (n, line - self.starts[n]))
    }

    pub fn scroll(&mut self, by: i64) {
        self.top = (self.top as i64 + by).clamp(0, self.most() as i64) as usize;
        self.away = self.top < self.most();
    }
    pub fn page(&mut self, way: i64) {
        self.scroll(way * (self.height as i64 - 2).max(1));
    }
    pub fn follow(&mut self) {
        self.away = false;
        self.top = self.most();
    }

    // --- the mouse: cells are counted from the view's corner ---

    /// The row the button went down and up on, with nothing selected in between.
    pub fn clicked(&self, y: u16) -> Option<u64> {
        let still = self.picked.is_some() && self.selection().is_none();
        self.at(self.top + y as usize).filter(|_| still).map(|(n, _)| self.rows[n].id)
    }
    /// The button went down here.
    pub fn press(&mut self, x: u16, y: u16) {
        self.picked = Some([(self.top + y as usize, x); 2]);
    }
    /// The mouse was dragged here; at an edge the text scrolls on.
    pub fn drag(&mut self, x: u16, y: u16) {
        if y == 0 || y + 1 >= self.height {
            self.scroll(if y == 0 { -1 } else { 1 });
        }
        let here = (self.top + y as usize, x);
        if let Some(picked) = &mut self.picked {
            picked[1] = here;
        }
    }
    pub fn unpick(&mut self) {
        self.picked = None;
    }
    /// The selection from its first cell to its last; None when the mouse was not moved.
    fn selection(&self) -> Option<[(usize, u16); 2]> {
        self.picked.filter(|[a, b]| a != b).map(|[a, b]| if a <= b { [a, b] } else { [b, a] })
    }
    /// The cells of a line that are selected.
    fn picked_cells(&self, line: usize) -> Option<(u16, u16)> {
        let [(first, from), (last, to)] = self.selection()?;
        let from = if line == first { from } else { 0 };
        let to = if line == last { to + 1 } else { self.width };
        (first..=last).contains(&line).then_some((from, to))
    }
    /// The selected text, with no break where a line was only wrapped.
    pub fn picked_text(&self, palette: &Palette, art: &Art) -> Option<String> {
        let [(first, _), (last, _)] = self.selection()?;
        let mut text = String::new();
        for line in first..=last {
            let Some((n, at)) = self.at(line) else { break };
            let (row, area) = (&self.rows[n], Rect::new(0, 0, self.width, 1));
            let mut buf = Buffer::empty(area);
            let drawn = at.checked_sub(row.top);
            if let Some(at) = drawn {
                row.draw_line(&mut buf, 0, 0, self.width, at, palette, art);
            }
            let joined = drawn.and_then(|at| row.line(at)).and_then(|l| l.joined).filter(|_| line > first);
            let (from, to) = self.picked_cells(line)?;
            let mut x = from;
            let mut said = String::new();
            while x < to.min(self.width) {
                let symbol = buf[(x, 0)].symbol();
                said.push_str(symbol);
                x += (symbol.width() as u16).max(1);
            }
            match joined {
                Some(blank) => text.extend([blank, said.trim()]),
                None => {
                    text.push_str(if line > first { "\n" } else { "" });
                    text.push_str(said.trim_end());
                }
            }
        }
        Some(text)
    }

    pub fn draw(&self, buf: &mut Buffer, area: Rect, palette: &Palette, art: &Art) {
        let Some((mut n, mut line)) = self.at(self.top) else { return };
        let mut y = area.y;
        while y < area.bottom() && n < self.rows.len() {
            let row = &self.rows[n];
            while line < row.height && y < area.bottom() {
                if let Some(line) = line.checked_sub(row.top) {
                    row.draw_line(buf, area.x, y, self.width, line, palette, art);
                }
                if let Some((from, to)) = self.picked_cells(self.top + (y - area.y) as usize) {
                    let cells = Rect::new(area.x + from, y, to.saturating_sub(from), 1).intersection(area);
                    buf.set_style(cells, Style::new().bg(palette.get("SELECTION_BG")));
                }
                line += 1;
                y += 1;
            }
            n += 1;
            line = 0;
        }
        let h = area.height as usize;
        if self.total > h && !area.is_empty() {
            let size = (h * h / self.total).clamp(1, h);
            let at = (h - size) * self.top / self.most().max(1);
            for k in at..at + size {
                buf.set_string(area.right() - 1, area.y + k as u16, "▐", palette.fg("SCROLLBAR"));
            }
        }
    }
}

impl Row {
    /// Its lines, for a part that is drawn outside the conversation.
    pub fn lines(&mut self, width: u16, palette: &Palette) -> Vec<Ln> {
        if self.width != width || self.waits {
            self.lay(width, palette, 0);
        }
        let answer = |part: &Part| match part {
            Part::Answer(md) => (0..md.len()).filter_map(|n| md.line(n)).cloned().collect(),
            _ => Vec::new(),
        };
        self.parts.iter().zip(&self.laid).flat_map(|(p, laid)| laid.iter().cloned().chain(answer(p))).collect()
    }

    fn lay(&mut self, width: u16, palette: &Palette, scene_rows: usize) {
        let room = width.saturating_sub(self.indent + 1).max(4) as usize; // a cell is left for the scrollbar
        self.laid.clear();
        (self.height, self.waits) = (0, false);
        for part in &mut self.parts {
            let lines = match part {
                Part::Answer(md) => {
                    self.height += md.layout(room.saturating_sub(GUTTER.width()).max(4), palette).max(1);
                    self.waits |= md.waits();
                    Vec::new()
                }
                Part::Text { lines, hang, wrap } => text_lines(lines, room, *hang, *wrap, palette),
                Part::Head(lines) => lines.iter().map(|l| Ln { runs: palette.runs(l), ..Default::default() }).collect(),
                Part::Diff { lines, code } => {
                    let (lines, waits) = diff_lines(lines, code, room, palette);
                    self.waits |= waits;
                    lines
                }
                Part::Scene => vec![Ln::default(); scene_rows],
            };
            self.height += lines.len();
            self.laid.push(lines);
        }
        if self.height > 0 {
            self.height += self.top;
        }
        self.width = width;
    }

    /// The part a line of the row is in, and the line within it.
    fn part_at(&self, mut at: usize) -> Option<(&Part, &[Ln], usize)> {
        for (part, lines) in self.parts.iter().zip(&self.laid) {
            let len = if let Part::Answer(md) = part { md.len().max(1) } else { lines.len() };
            if at < len {
                return Some((part, lines, at));
            }
            at -= len;
        }
        None
    }
    fn line(&self, at: usize) -> Option<&Ln> {
        let (part, lines, at) = self.part_at(at)?;
        if let Part::Answer(md) = part { md.line(at) } else { lines.get(at) }
    }

    #[allow(clippy::too_many_arguments)]
    fn draw_line(&self, buf: &mut Buffer, x: u16, y: u16, width: u16, at: usize, palette: &Palette, art: &Art) {
        let x = x + self.indent;
        let width = width.saturating_sub(self.indent + 1);
        if let Some(bg) = self.bg {
            buf.set_style(Rect::new(x, y, width, 1).intersection(buf.area), Style::new().bg(palette.get(bg)));
        }
        let Some((part, _, within)) = self.part_at(at) else { return };
        let mut before = 0;
        match part {
            Part::Head(_) => {
                if let Some(mark) = art.picture.get(within) {
                    mark.draw(buf, x, y, width);
                    before = mark.width() as u16;
                }
            }
            Part::Answer(_) => {
                if within == 0 {
                    Ln::of(palette.fg("TEXT"), GUTTER).draw(buf, x, y, width);
                }
                before = GUTTER.width() as u16;
            }
            Part::Scene => {
                if let Some(scene) = art.scene {
                    scene.draw_line(buf, x, y, width + 1, within);
                }
            }
            Part::Text { .. } | Part::Diff { .. } => {}
        }
        if let Some(line) = self.line(at) {
            line.draw(buf, x + before, y, width.saturating_sub(before));
        }
    }
}

pub fn text_lines(lines: &[Vec<Run>], room: usize, hang: usize, wraps: bool, palette: &Palette) -> Vec<Ln> {
    let rest = Ln::of(Style::new(), " ".repeat(hang));
    let mut out = Vec::new();
    for line in lines {
        let styled = palette.runs(line);
        if wraps {
            out.append(&mut wrap(&styled, room, &Ln::default(), &rest));
        } else {
            out.push(cut(&styled, room));
        }
    }
    out
}

fn diff_lines(lines: &[DiffLine], code: &mut Coloured, room: usize, palette: &Palette) -> (Vec<Ln>, bool) {
    let digits = lines.iter().filter_map(|l| l.number).max().map_or(1, |n| n.to_string().len());
    let source: String = lines.iter().map(|l| l.text.clone() + "\n").collect();
    let (code, waits) = code.lines(&source);
    let wide = room.saturating_sub(DIFF_INDENT).max(4);
    let draw = |(line, code): (&DiffLine, Line)| {
        let (back, mark) = match line.sign {
            '+' => (Style::new().bg(palette.get("DIFF_ADDED_BG")), palette.fg("SUCCESS")),
            '-' => (Style::new().bg(palette.get("DIFF_REMOVED_BG")), palette.fg("ERROR")),
            _ => (Style::new(), palette.fg("DIM")),
        };
        let number = line.number.map(|n| n.to_string()).unwrap_or_default();
        let mut body = vec![(back.patch(mark), format!("{number:>digits$} {} ", line.sign))];
        body.extend(code.into_iter().map(|(colour, text)| (back.patch(palette.fg(colour.unwrap_or("TEXT"))), text)));
        let body = cut(&body, wide);
        let spare = wide.saturating_sub(body.width());
        let mut out = Ln::of(Style::new(), " ".repeat(DIFF_INDENT));
        out.runs.extend(body.runs);
        out.push(back, &" ".repeat(spare));
        out
    };
    (lines.iter().zip(code).map(draw).collect(), waits)
}

#[cfg(test)]
mod tests {
    use super::*;

    const NONE: Art = Art { picture: &[], scene: None, scene_rows: 0 };

    fn row(id: u64, text: &str) -> Row {
        Row::new(id, vec![Part::Answer(Box::new(Md::new(text)))])
    }
    fn screen(t: &Transcript, w: u16, h: u16) -> Vec<String> {
        let area = Rect::new(0, 0, w, h);
        let mut buf = Buffer::empty(area);
        t.draw(&mut buf, area, &Palette::default(), &NONE);
        (0..h).map(|y| (0..w - 1).map(|x| buf[(x, y)].symbol()).collect::<String>().trim_end().to_string()).collect()
    }
    fn ten() -> Transcript {
        let mut t = Transcript::default();
        (0..10).for_each(|n| t.put(row(n, &format!("row {n}"))));
        t.layout(20, 5, &Palette::default(), &NONE);
        t
    }

    #[test]
    fn the_view_follows_new_text_until_scrolled_up_and_then_stays() {
        let p = Palette::default();
        let mut t = ten();
        assert_eq!(screen(&t, 20, 5).last().unwrap(), "● row 9");
        t.scroll(-6);
        let seen = screen(&t, 20, 5);
        t.put(row(10, "new"));
        t.add(9, " and more of it, over two lines");
        t.layout(20, 5, &p, &NONE);
        assert_eq!(screen(&t, 20, 5), seen);
        t.follow();
        assert_eq!(screen(&t, 20, 5).last().unwrap(), "● new");
    }

    #[test]
    fn a_row_above_the_view_that_grows_does_not_move_the_text_in_view() {
        let p = Palette::default();
        let mut t = ten();
        t.scroll(-4);
        let seen = screen(&t, 20, 5);
        t.whole(1, "a\n\nb\n\nc");
        t.add(0, "\n\nmore");
        t.layout(20, 5, &p, &NONE);
        assert_eq!(screen(&t, 20, 5), seen);
        t.put_after(1, row(50, "one more above"));
        t.layout(20, 5, &p, &NONE);
        assert_eq!(screen(&t, 20, 5), seen);
    }

    #[test]
    fn dragged_over_text_is_copied_without_the_breaks_of_wrapping() {
        let p = Palette::default();
        let mut t = Transcript::default();
        t.put(row(1, "one two three four\n\nlast"));
        t.layout(12, 9, &p, &NONE);
        assert_eq!(t.picked_text(&p, &NONE), None);
        t.press(2, 1);
        t.drag(5, 5);
        assert_eq!(t.picked_text(&p, &NONE).unwrap(), "one two three four\n\n  last");
    }

    #[test]
    fn pieces_and_the_whole_text_draw_the_same_and_so_does_a_new_theme() {
        let p = Palette::default();
        let (mut a, mut b) = (Transcript::default(), Transcript::default());
        let text = "one two three\n\n- four\n- five";
        a.put(row(1, text));
        b.put(row(1, ""));
        for c in text.chars() {
            b.add(1, &c.to_string());
            b.layout(12, 9, &p, &NONE);
        }
        b.whole(1, text);
        a.layout(12, 9, &p, &NONE);
        b.layout(12, 9, &p, &NONE);
        assert_eq!(screen(&a, 12, 9), screen(&b, 12, 9));
        b.redo();
        b.layout(12, 9, &p, &NONE);
        assert_eq!(screen(&a, 12, 9), screen(&b, 12, 9));
    }
}
