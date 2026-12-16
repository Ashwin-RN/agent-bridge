//! Colours by name, and the styled lines everything is drawn from.

use ratatui::buffer::Buffer;
use ratatui::style::{Color, Modifier, Style};
use std::collections::HashMap;
use unicode_segmentation::UnicodeSegmentation;
use unicode_width::UnicodeWidthStr;

/// A run of text with its style in words: a colour's name in the palette, `on:NAME` for the background, and b, i, u, s
/// (bold, italic, underline, struck). Rows keep these, so a new theme only lays them out again.
pub type Run = (String, &'static str);

pub fn hex(s: &str) -> Option<Color> {
    let n = u32::from_str_radix(s.strip_prefix('#').filter(|s| s.len() == 6)?, 16).ok()?;
    Some(Color::Rgb((n >> 16) as u8, (n >> 8) as u8, n as u8))
}

#[derive(Clone, Default)]
pub struct Palette(pub HashMap<String, Color>);

impl Palette {
    pub fn get(&self, name: &str) -> Color {
        self.0.get(name).copied().unwrap_or(Color::Reset)
    }
    pub fn fg(&self, name: &str) -> Style {
        Style::new().fg(self.get(name))
    }
    pub fn style(&self, words: &str) -> Style {
        words.split_whitespace().fold(Style::new(), |style, word| match word {
            "b" => style.add_modifier(Modifier::BOLD),
            "i" => style.add_modifier(Modifier::ITALIC),
            "u" => style.add_modifier(Modifier::UNDERLINED),
            "s" => style.add_modifier(Modifier::CROSSED_OUT),
            word => match word.strip_prefix("on:") {
                Some(back) => style.bg(self.get(back)),
                None => style.fg(self.get(word)),
            },
        })
    }
    pub fn runs(&self, runs: &[Run]) -> Vec<(Style, String)> {
        runs.iter().map(|(text, style)| (self.style(style), clean(text))).collect()
    }
}

/// One line of the screen: runs of text with their styles. `fill` is laid behind the whole width. `joined`: the line
/// goes on from the one above, which was wrapped there at this blank (or inside a word): copying puts it back.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct Ln {
    pub runs: Vec<(Style, String)>,
    pub fill: Option<Style>,
    pub joined: Option<&'static str>,
}

impl Ln {
    pub fn of(style: Style, text: impl Into<String>) -> Ln {
        Ln { runs: vec![(style, text.into())], ..Default::default() }
    }
    pub fn push(&mut self, style: Style, text: &str) {
        if text.is_empty() {
            return;
        }
        match self.runs.last_mut() {
            Some((last, s)) if *last == style => s.push_str(text),
            _ => self.runs.push((style, text.to_string())),
        }
    }
    pub fn width(&self) -> usize {
        self.runs.iter().map(|(_, s)| s.width()).sum()
    }
    #[cfg(test)]
    pub fn text(&self) -> String {
        self.runs.iter().map(|(_, s)| s.as_str()).collect()
    }
    /// Draws the line from (x, y), at most `width` cells.
    pub fn draw(&self, buf: &mut Buffer, x: u16, y: u16, width: u16) {
        if let Some(fill) = self.fill {
            for cx in x..(x + width).min(buf.area.right()) {
                if let Some(cell) = buf.cell_mut((cx, y)) {
                    cell.set_style(fill);
                }
            }
        }
        let mut at = x;
        let end = x.saturating_add(width);
        for (style, text) in &self.runs {
            if at >= end {
                break;
            }
            (at, _) = buf.set_stringn(at, y, text, (end - at) as usize, *style);
        }
    }
}

/// Text as it may go to the screen: a tab becomes spaces, and no control character is left.
pub fn clean(text: &str) -> String {
    if !text.bytes().any(|b| b < 0x20 || b == 0x7f || b == 0xc2) {
        return text.to_string();
    }
    let mut out = String::with_capacity(text.len() + 8);
    for c in text.chars() {
        match c {
            '\t' => out.push_str("    "),
            c if c.is_control() => {}
            c => out.push(c),
        }
    }
    out
}

/// Runs broken into lines of at most `width` cells, between words where it can be. `first` goes before the first line
/// and `rest` before each later one; both count in the width. The blanks at a break are dropped.
pub fn wrap(runs: &[(Style, String)], width: usize, first: &Ln, rest: &Ln) -> Vec<Ln> {
    let mut w = Wrap {
        width,
        rest,
        out: Vec::new(),
        line: first.clone(),
        used: first.width(),
        bare: true,
        gap: Vec::new(),
        word: Vec::new(),
    };
    for (style, text) in runs {
        // a word may go on over several runs (`**bold**text`): it is placed when a blank ends it
        for piece in text.split_inclusive(' ') {
            let word = piece.trim_end_matches(' ');
            if !word.is_empty() {
                w.word.push((*style, word));
            }
            if word.len() < piece.len() {
                w.place();
                w.gap.push((*style, &piece[word.len()..]));
            }
        }
    }
    w.place();
    w.out.push(w.line);
    w.out
}

struct Wrap<'a> {
    width: usize,
    rest: &'a Ln,
    out: Vec<Ln>,
    line: Ln,
    used: usize,
    bare: bool,                 // the line has nothing but its prefix
    gap: Vec<(Style, &'a str)>, // the blanks before the word
    word: Vec<(Style, &'a str)>,
}

impl Wrap<'_> {
    /// `blank`: what stood at the break.
    fn next_line(&mut self, blank: &'static str) {
        let next = Ln { joined: Some(blank), ..self.rest.clone() };
        self.used = next.width();
        self.out.push(std::mem::replace(&mut self.line, next));
        self.bare = true;
    }
    fn put(&mut self, style: Style, text: &str) {
        self.line.push(style, text);
        self.used += text.width();
        self.bare = false;
    }
    fn place(&mut self) {
        let wide = |runs: &[(Style, &str)]| runs.iter().map(|(_, t)| t.width()).sum::<usize>();
        if self.word.is_empty() {
            return; // blanks alone wait for the word after them
        }
        let gap = std::mem::take(&mut self.gap);
        if !self.bare && self.used + wide(&gap) + wide(&self.word) > self.width {
            self.next_line(" ");
        } else {
            gap.iter().for_each(|(style, blank)| self.put(*style, blank));
        }
        for (style, text) in std::mem::take(&mut self.word) {
            if self.used + text.width() <= self.width {
                self.put(style, text);
                continue;
            }
            for g in text.graphemes(true) {
                if !self.bare && self.used + g.width() > self.width {
                    self.next_line("");
                }
                self.put(style, g);
            }
        }
    }
}

/// One line cut to `width` cells, the last one an ellipsis when something was cut.
pub fn cut(runs: &[(Style, String)], width: usize) -> Ln {
    let total: usize = runs.iter().map(|(_, s)| s.width()).sum();
    let mut line = Ln::default();
    if total <= width {
        for (style, text) in runs {
            line.push(*style, text);
        }
        return line;
    }
    let mut left = width.saturating_sub(1);
    for (style, text) in runs {
        for g in text.graphemes(true) {
            let w = g.width();
            if w > left {
                line.push(*style, "…");
                return line;
            }
            line.push(*style, g);
            left -= w;
        }
    }
    line
}

/// What a program wrote, as a terminal would leave it: escape sequences out (one cut off at the end too), and a line
/// written over after a carriage return as it was last.
pub fn printed(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let mut line = 0; // where the line being written starts
    let mut chars = text.chars().peekable();
    while let Some(c) = chars.next() {
        match c {
            '\x1b' => match chars.next() {
                Some('[') => while chars.next().is_some_and(|c| !('@'..='~').contains(&c)) {},
                Some(']' | 'P' | 'X' | '^' | '_') => {
                    while let Some(c) = chars.next() {
                        if c == '\x07' || (c == '\x1b' && chars.next_if_eq(&'\\').is_some()) {
                            break;
                        }
                    }
                }
                Some(' '..='/') => while chars.next().is_some_and(|c| (' '..='/').contains(&c)) {},
                _ => {}
            },
            '\u{9b}' => while chars.next().is_some_and(|c| !('@'..='~').contains(&c)) {},
            '\r' if chars.peek().is_some_and(|c| *c != '\n') => out.truncate(line),
            '\n' => {
                out.push('\n');
                line = out.len();
            }
            '\t' => out.push('\t'),
            c if c.is_control() => {}
            c => out.push(c),
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    fn plain(text: &str, width: usize, rest: &str) -> Vec<String> {
        wrap(&[(Style::new(), text.into())], width, &Ln::default(), &Ln::of(Style::new(), rest))
            .iter()
            .map(Ln::text)
            .collect()
    }

    #[test]
    fn wraps_between_words_and_drops_the_blank_at_the_break() {
        assert_eq!(plain("one two three", 8, ""), ["one two", "three"]);
        assert_eq!(plain("one two three", 8, "  "), ["one two", "  three"]);
    }

    #[test]
    fn a_word_longer_than_the_line_is_broken_and_no_letter_is_lost() {
        let text = "abcdefghijklmnopqrstuvwxyz and more";
        let lines = plain(text, 10, " ");
        assert!(lines.iter().all(|l| l.width() <= 10), "{lines:?}");
        assert_eq!(lines.concat().replace(' ', ""), text.replace(' ', ""));
    }

    #[test]
    fn a_word_in_two_styles_is_not_broken_between_them() {
        let bold = Style::new().add_modifier(Modifier::BOLD);
        let got = wrap(&[(Style::new(), "aaa bb".into()), (bold, "cc".into())], 6, &Ln::default(), &Ln::default());
        assert_eq!(got.iter().map(Ln::text).collect::<Vec<_>>(), ["aaa", "bbcc"]);
    }

    #[test]
    fn wide_letters_count_two_cells() {
        for line in plain("日本語のテキストをここで折り返す", 7, "") {
            assert!(line.width() <= 7);
        }
    }

    #[test]
    fn a_programs_output_is_what_a_terminal_would_show() {
        assert_eq!(printed("\x1b[32mok\x1b[0m\r\n10%\r50%\rdone\n\x1b]0;title\x07end\x1b[3"), "ok\ndone\nend");
        // an escape inside an escape never leaves a live one behind
        assert!(!printed("x\x1b\x1b[0m[31my").contains('\x1b'));
    }

    #[test]
    fn no_control_character_goes_to_the_screen() {
        assert_eq!(clean("a\x1b[31mb\tc\u{9b}d\r"), "a[31mb    cd");
    }
}
