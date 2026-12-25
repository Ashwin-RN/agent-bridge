//! The prompt's text: typing, moving, selecting, undo. Positions are bytes into the text, always between graphemes.

use crate::style::Palette;
use ratatui::buffer::Buffer;
use ratatui::layout::Rect;
use ratatui::style::Style;
use unicode_segmentation::{GraphemeCursor, UnicodeSegmentation};
use unicode_width::UnicodeWidthStr;

#[derive(Clone, Default)]
struct Past {
    text: String,
    at: usize,
}

#[derive(Default)]
pub struct Editor {
    pub text: String,
    pub at: usize,
    pub from: Option<usize>,                 // where a selection started
    pub hidden: Vec<std::ops::Range<usize>>, // spans drawn as dots: a key's value
    pub held: Option<(usize, usize)>,        // a span drawn as selected wherever the cursor is: vim's visual modes
    undo: Vec<Past>,
    redo: Vec<Past>,
    typing: bool,          // the last change was typing: the next letter joins its undo step
    column: Option<usize>, // the cell Up and Down keep to
    top: usize,            // the first line in view
    width: usize,          // the width it was last laid out at
    group: Option<bool>,   // the changes are one undo step until it ends; true once that step is kept
    /// The lines `layout` found, for the `draw` of the same frame.
    laid: Option<Vec<Seg>>,
}

pub struct Seg {
    pub start: usize,
    pub end: usize,
    pub hard: bool, // a line break follows
}

const UNDO_MOST: usize = 200;

impl Editor {
    fn keep(&mut self, typing: bool) {
        if !(typing && self.typing) && self.group != Some(true) {
            self.undo.push(Past { text: self.text.clone(), at: self.at });
            if self.undo.len() > UNDO_MOST {
                self.undo.remove(0);
            }
        }
        if self.group.is_some() {
            self.group = Some(true);
        }
        self.redo.clear();
        self.typing = typing;
        self.column = None;
    }
    pub fn set(&mut self, text: &str) {
        self.keep(false);
        self.text = text.to_string();
        self.at = self.text.len();
        (self.from, self.held) = (None, None);
    }
    pub fn take(&mut self) -> String {
        let text = std::mem::take(&mut self.text);
        *self = Editor::default();
        text
    }
    pub fn selection(&self) -> Option<(usize, usize)> {
        self.held.or(self.picked())
    }
    /// What is selected with Shift.
    fn picked(&self) -> Option<(usize, usize)> {
        self.from.filter(|f| *f != self.at).map(|f| (f.min(self.at), f.max(self.at)))
    }
    fn cut_range(&mut self, a: usize, b: usize) {
        self.text.replace_range(a..b, "");
        self.at = a;
        self.from = None;
    }

    pub fn insert(&mut self, s: &str) {
        let s: String = s.chars().filter(|c| !c.is_control() || matches!(c, '\n' | '\t')).collect();
        let s = s.as_str();
        let one = s.chars().count() == 1 && s != "\n" && s != " ";
        let picked = self.picked();
        self.keep(one && picked.is_none());
        if let Some((a, b)) = picked {
            self.cut_range(a, b);
        }
        self.from = None;
        self.text.insert_str(self.at, s);
        self.at += s.len();
    }

    /// Puts `with` in place of the text from `a` to `b`; the cursor goes after it.
    pub fn splice(&mut self, a: usize, b: usize, with: &str) {
        if a == b && with.is_empty() {
            return;
        }
        self.keep(false);
        self.text.replace_range(a..b, with);
        (self.at, self.from) = (a + with.len(), None);
    }
    /// While on, the changes made are one undo step; turning it off says whether any was made.
    pub fn one_step(&mut self, on: bool) -> bool {
        std::mem::replace(&mut self.group, on.then_some(false)) == Some(true)
    }

    pub fn left(&self, at: usize) -> usize {
        GraphemeCursor::new(at, self.text.len(), true).prev_boundary(&self.text, 0).ok().flatten().unwrap_or(0)
    }
    pub fn right(&self, at: usize) -> usize {
        GraphemeCursor::new(at, self.text.len(), true)
            .next_boundary(&self.text, 0)
            .ok()
            .flatten()
            .unwrap_or(self.text.len())
    }
    pub fn word_left(&self, at: usize) -> usize {
        let mut letters = self.text[..at].graphemes(true).rev().peekable();
        let skipped = std::iter::from_fn(|| letters.next_if(|g| !in_word(g))).map(str::len).sum::<usize>();
        at - skipped - letters.take_while(|g| in_word(g)).map(str::len).sum::<usize>()
    }
    pub fn word_right(&self, at: usize) -> usize {
        let mut letters = self.text[at..].graphemes(true).peekable();
        let skipped = std::iter::from_fn(|| letters.next_if(|g| !in_word(g))).map(str::len).sum::<usize>();
        at + skipped + letters.take_while(|g| in_word(g)).map(str::len).sum::<usize>()
    }
    pub fn line_start(&self, at: usize) -> usize {
        self.text[..at].rfind('\n').map_or(0, |n| n + 1)
    }
    pub fn line_end(&self, at: usize) -> usize {
        self.text[at..].find('\n').map_or(self.text.len(), |n| at + n)
    }

    pub fn go(&mut self, to: usize, select: bool) {
        self.from = if select { self.from.or(Some(self.at)) } else { None };
        self.at = to.min(self.text.len());
        self.typing = false;
        self.column = None;
    }
    /// Deletes from the cursor to `to`, or the selection when there is one.
    pub fn delete_to(&mut self, to: usize) {
        let (a, b) = self.picked().unwrap_or((self.at.min(to), self.at.max(to)));
        if a == b {
            return;
        }
        self.keep(false);
        self.cut_range(a, b);
    }
    pub fn undo(&mut self) {
        if let Some(past) = self.undo.pop() {
            self.redo.push(Past { text: std::mem::replace(&mut self.text, past.text), at: self.at });
            self.at = past.at;
            (self.from, self.typing, self.column) = (None, false, None);
        }
    }
    pub fn redo(&mut self) {
        if let Some(next) = self.redo.pop() {
            self.undo.push(Past { text: std::mem::replace(&mut self.text, next.text), at: self.at });
            self.at = next.at;
            (self.from, self.typing, self.column) = (None, false, None);
        }
    }

    /// The text as lines of at most `width` cells.
    pub fn segs(&self, width: usize) -> Vec<Seg> {
        let width = width.max(2);
        let mut out = Vec::new();
        let mut start = 0;
        for line in self.text.split('\n') {
            let end = start + line.len();
            let (mut from, mut used, mut space) = (start, 0, None);
            for (i, g) in line.grapheme_indices(true) {
                let at = start + i;
                let w = cells(g);
                if used + w > width {
                    let cut = space.filter(|s| *s > from && *s <= at).unwrap_or(at);
                    out.push(Seg { start: from, end: cut, hard: false });
                    from = cut;
                    used = self.text[cut..at].graphemes(true).map(cells).sum();
                    space = None;
                }
                used += w;
                if g == " " {
                    space = Some(at + 1);
                }
            }
            out.push(Seg { start: from, end, hard: true });
            start = end + 1;
        }
        out
    }
    fn seg_of(&self, segs: &[Seg], at: usize) -> usize {
        segs.iter().position(|s| at >= s.start && (at < s.end || (at == s.end && s.hard))).unwrap_or(segs.len() - 1)
    }
    /// Up or down a line as drawn; false when there is none that way.
    pub fn vertical(&mut self, way: i64, select: bool) -> bool {
        let segs = self.segs(self.width);
        let here = self.seg_of(&segs, self.at);
        let there = here as i64 + way;
        if there < 0 || there >= segs.len() as i64 {
            return false;
        }
        let column =
            self.column.unwrap_or_else(|| self.text[segs[here].start..self.at].graphemes(true).map(cells).sum());
        let seg = &segs[there as usize];
        let to = self.at_cell(seg, column);
        self.go(to, select);
        self.column = Some(column);
        true
    }
    fn at_cell(&self, seg: &Seg, column: usize) -> usize {
        let mut used = 0;
        for (i, g) in self.text[seg.start..seg.end].grapheme_indices(true) {
            let w = cells(g);
            if used + w > column {
                return seg.start + i;
            }
            used += w;
        }
        if seg.hard || seg.end == seg.start { seg.end } else { self.left(seg.end) }
    }
    /// The cursor goes to a cell of the text as drawn.
    pub fn click(&mut self, x: usize, y: usize) {
        let segs = self.segs(self.width);
        let seg = &segs[(self.top + y).min(segs.len() - 1)];
        self.go(self.at_cell(seg, x), false);
    }
    /// Lays the text out at `width`, its last cell left for the cursor after a full line; returns how many lines of it are shown.
    pub fn layout(&mut self, width: usize, most: usize) -> usize {
        self.width = width.saturating_sub(1);
        let segs = self.segs(self.width);
        let lines = segs.len().clamp(1, most);
        self.laid = Some(segs);
        lines
    }

    /// Draws the text with a block for the cursor, as the `layout` just before laid it out; returns where the
    /// cursor is.
    pub fn draw(&mut self, buf: &mut Buffer, area: Rect, palette: &Palette) -> (u16, u16) {
        let segs = self.laid.take().unwrap_or_else(|| self.segs(self.width));
        if area.is_empty() {
            return (area.x, area.y);
        }
        let here = self.seg_of(&segs, self.at);
        let h = area.height.max(1) as usize;
        self.top = self.top.min(here).max((here + 1).saturating_sub(h)).min(segs.len().saturating_sub(h));
        let text = palette.fg("FOREGROUND");
        let picked = text.bg(palette.get("SELECTION_BG"));
        let block = Style::new().fg(palette.get("USER_BG")).bg(palette.get("CURSOR"));
        let selection = self.selection();
        let mut cursor = (area.x, area.y);
        for (y, seg) in segs.iter().enumerate().skip(self.top).take(h) {
            let row = area.y + (y - self.top) as u16;
            let mut x = area.x;
            for (i, g) in self.text[seg.start..seg.end].grapheme_indices(true) {
                let at = seg.start + i;
                let w = cells(g) as u16;
                if x + w > area.right() {
                    break;
                }
                let style = if at == self.at {
                    block
                } else if selection.is_some_and(|(a, b)| at >= a && at < b) {
                    picked
                } else {
                    text
                };
                if at == self.at {
                    cursor = (x, row);
                }
                let hidden = self.hidden.iter().any(|span| span.contains(&at));
                let seen = if g == "\t" { "    " } else { g };
                buf.set_string(x, row, if hidden { "•" } else { seen }, style);
                x += w;
            }
            if y == here && self.at == seg.end {
                cursor = (x.min(area.right().saturating_sub(1)), row);
                buf.set_string(cursor.0, row, " ", block);
            }
        }
        cursor
    }
}

/// Whether a letter is one of a word's.
fn in_word(g: &str) -> bool {
    g.starts_with(|c: char| c.is_alphanumeric() || c == '_')
}

pub fn cells(g: &str) -> usize {
    if g == "\t" { 4 } else { g.width() }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn undo_takes_back_a_word_typed_and_redo_gives_it_again() {
        let mut e = Editor::default();
        for c in "hello there".chars() {
            e.insert(&c.to_string());
        }
        let whole = e.text.clone();
        e.undo();
        assert!(whole.starts_with(&e.text) && e.text.len() < whole.len());
        while !e.text.is_empty() {
            e.undo();
        }
        for _ in 0..5 {
            e.redo();
        }
        assert_eq!(e.text, whole);
    }

    #[test]
    fn deleting_takes_a_whole_letter_however_it_is_made() {
        let mut e = Editor::default();
        e.insert("a👩‍👩‍👧é");
        e.delete_to(e.left(e.at));
        assert_eq!(e.text, "a👩‍👩‍👧");
        e.delete_to(e.left(e.at));
        assert_eq!(e.text, "a");
    }

    #[test]
    fn up_and_down_keep_to_the_column_over_wrapped_lines() {
        let mut e = Editor::default();
        e.insert("aaaa bbbb cccc\nx\ndddd eeee");
        let w = 10;
        e.layout(w, 9);
        assert_eq!(
            e.segs(w).iter().map(|s| &e.text[s.start..s.end]).collect::<Vec<_>>(),
            ["aaaa bbbb ", "cccc", "x", "dddd eeee"]
        );
        assert!(e.vertical(-1, false) && e.vertical(-1, false) && e.vertical(-1, false));
        assert_eq!(&e.text[e.at..e.at + 1], " ");
        assert!(!e.vertical(-1, false));
        assert!(e.vertical(1, false) && e.vertical(1, false) && e.vertical(1, false));
        assert_eq!(e.at, e.text.len());
    }
}
