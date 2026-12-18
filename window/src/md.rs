//! Markdown to styled lines. An answer grows a few letters at a time: only its last block is worked out again, the
//! blocks before it are kept as they were drawn. Code that gets its colours later is worked out again by itself.

use crate::code::Coloured;
use crate::style::{Ln, Palette, clean, wrap};
use pulldown_cmark::{Alignment, CodeBlockKind, Event, HeadingLevel, Options, Parser, Tag, TagEnd};
use ratatui::style::{Modifier, Style};
use std::collections::HashMap;
use std::ops::Range;
use unicode_segmentation::UnicodeSegmentation;
use unicode_width::UnicodeWidthStr;

type Runs = Vec<(Style, String)>;

fn options() -> Options {
    Options::ENABLE_TABLES | Options::ENABLE_STRIKETHROUGH | Options::ENABLE_TASKLISTS
}

/// One answer's Markdown, laid out at a width.
#[derive(Default)]
pub struct Md {
    pub src: String,
    width: usize,
    kept: Vec<Ln>,  // the lines of the blocks that are whole
    kept_to: usize, // where they end in `src`
    /// Blocks in `kept` whose code has colours to come: where they are in `src`, and their lines in `kept`.
    waiting: Vec<(Range<usize>, Range<usize>)>,
    tail: Vec<Ln>,        // the last block's
    tail_waits: bool,     // its code has colours to come
    shown: Option<usize>, // how much of `src` the lines above show
    coloured: bool,       // colours came for the blocks waiting in `kept`
    codes: Codes,
}

/// The code blocks of an answer, by where they start in it.
#[derive(Default)]
struct Codes {
    blocks: HashMap<usize, Coloured>,
    waits: bool, // a block drawn since this was last cleared is to get more of its colours
}

static BLANK: Ln = Ln { runs: Vec::new(), fill: None, joined: None };

impl Md {
    pub fn new(src: &str) -> Md {
        Md { src: src.to_string(), ..Default::default() }
    }
    pub fn push(&mut self, more: &str) {
        self.src.push_str(more);
    }
    /// All of it is laid out again at the next `layout`, with the colours there are by then.
    pub fn redo(&mut self) {
        (self.shown, self.kept_to) = (None, 0);
        self.kept.clear();
        self.waiting.clear();
        (self.tail_waits, self.coloured) = (false, false);
    }
    /// Some code got colours: the blocks that wait for them are laid out again at the next `layout`, and no others.
    pub fn recolour(&mut self) {
        self.coloured = !self.waiting.is_empty();
        if self.tail_waits {
            self.shown = None;
        }
    }
    /// Whether some of its code has colours to come.
    pub fn waits(&self) -> bool {
        self.tail_waits || !self.waiting.is_empty()
    }

    /// Brings the lines up to date with the text at `width`; returns how many there are.
    pub fn layout(&mut self, width: usize, palette: &Palette) -> usize {
        if width != self.width {
            self.redo();
            self.width = width;
        }
        if std::mem::take(&mut self.coloured) {
            self.colour_kept(palette);
        }
        if self.shown == Some(self.src.len()) {
            return self.len();
        }
        let from = self.kept_to;
        // where each block at the top level starts: all but the last do not change any more
        let mut depth = 0;
        let mut starts = vec![from];
        let mut events = Parser::new_ext(&self.src[from..], options()).into_offset_iter();
        // a link may be defined in another block than its own: with such a definition the blocks are kept together
        let alone = events.reference_definitions().iter().next().is_none();
        for (event, range) in &mut events {
            if depth == 0 && !matches!(event, Event::End(_)) {
                // an indented block's range starts after its indent: go back to the start of the line
                let at = from + range.start;
                starts.push(self.src[..at].rfind('\n').map_or(0, |n| n + 1).max(from));
            }
            match event {
                Event::Start(_) => depth += 1,
                Event::End(_) => depth -= 1,
                _ => {}
            }
        }
        starts.dedup();
        let last = starts[starts.len() - 1];
        // a line still being written may yet turn out to belong to the block before it, as a table's next row does
        if last > from && self.src[last..].contains('\n') {
            // each block by itself, so that colours that come later lay out only the one they are for
            if alone {
                starts.windows(2).for_each(|block| self.keep(block[0]..block[1], palette));
            } else {
                self.keep(from..last, palette);
            }
            self.kept_to = last;
        }
        (self.tail, self.tail_waits) = self.lay(self.kept_to..self.src.len(), palette);
        self.shown = Some(self.src.len());
        self.len()
    }

    /// A whole block goes after those kept, a blank line between.
    fn keep(&mut self, block: Range<usize>, palette: &Palette) {
        let (lines, waits) = self.lay(block.clone(), palette);
        if lines.is_empty() {
            return;
        }
        if !self.kept.is_empty() {
            self.kept.push(Ln::default());
        }
        let at = self.kept.len();
        self.kept.extend(lines);
        if waits {
            self.waiting.push((block, at..self.kept.len()));
        }
    }

    /// The lines of `range`, and whether some of its code has colours to come.
    fn lay(&mut self, range: Range<usize>, palette: &Palette) -> (Vec<Ln>, bool) {
        self.codes.waits = false;
        let lines = render(&self.src, range, self.width, palette, &mut self.codes);
        (lines, self.codes.waits)
    }

    /// The blocks in `kept` that waited for colours are laid out again, each in its own place.
    fn colour_kept(&mut self, palette: &Palette) {
        let mut moved = 0; // lines a block before gained or lost; colours alone change none
        for (src, lines) in std::mem::take(&mut self.waiting) {
            let at = lines.start.saturating_add_signed(moved);
            let (new, waits) = self.lay(src.clone(), palette);
            moved += new.len() as isize - lines.len() as isize;
            let now = at..at + new.len();
            self.kept.splice(at..at + lines.len(), new);
            if waits {
                self.waiting.push((src, now));
            }
        }
    }

    fn gap(&self) -> usize {
        usize::from(!self.kept.is_empty() && !self.tail.is_empty())
    }
    pub fn len(&self) -> usize {
        self.kept.len() + self.gap() + self.tail.len()
    }
    pub fn line(&self, at: usize) -> Option<&Ln> {
        let kept = self.kept.len();
        if at < kept {
            self.kept.get(at)
        } else if self.gap() == 1 && at == kept {
            Some(&BLANK)
        } else {
            self.tail.get(at - kept - self.gap())
        }
    }
}

fn lang(kind: &CodeBlockKind) -> String {
    match kind {
        CodeBlockKind::Fenced(words) => words.to_string(),
        CodeBlockKind::Indented => String::new(),
    }
}

struct Table {
    align: Vec<Alignment>,
    rows: Vec<Vec<Runs>>,
}

struct Writer<'a> {
    palette: &'a Palette,
    width: usize,
    out: Vec<Ln>,
    runs: Runs, // the paragraph being gathered
    styles: Vec<Style>,
    before: Vec<(Ln, bool)>, // what goes before each line, outermost first; true: a quote's bar
    mark: Option<Ln>,        // the list mark the next line starts with, in place of the last of `before`
    lists: Vec<Option<u64>>,
    loose: bool, // a blank line is due before the next block
    links: Vec<String>,
    table: Option<Table>,
}

/// The lines of the whole blocks in `range` of `src`, with one blank line between two.
fn render(src: &str, range: Range<usize>, width: usize, palette: &Palette, codes: &mut Codes) -> Vec<Ln> {
    let mut w = Writer {
        palette,
        width,
        out: Vec::new(),
        runs: Vec::new(),
        styles: vec![palette.fg("TEXT")],
        before: Vec::new(),
        mark: None,
        lists: Vec::new(),
        loose: false,
        links: Vec::new(),
        table: None,
    };
    let start = range.start;
    let mut fence: Option<(String, String)> = None;
    for (event, at) in Parser::new_ext(&src[range], options()).into_offset_iter() {
        match (&mut fence, event) {
            (Some((_, body)), Event::Text(t)) => body.push_str(&t),
            (Some((lang, body)), Event::End(TagEnd::CodeBlock)) => {
                w.code(lang, body, start + at.start, codes);
                fence = None;
            }
            (Some(_), _) => {}
            (None, Event::Start(Tag::CodeBlock(kind))) => {
                w.paragraph();
                fence = Some((lang(&kind), String::new()));
            }
            (None, event) => w.event(event),
        }
    }
    w.paragraph();
    w.out
}

fn join(line: &mut Ln, more: &Ln) {
    for (style, text) in &more.runs {
        line.push(*style, text);
    }
}

impl Writer<'_> {
    fn style(&self) -> Style {
        self.styles.last().copied().unwrap_or_default()
    }
    fn text(&mut self, style: Style, text: &str) {
        self.runs.push((style, clean(text)));
    }

    /// The prefixes of the next lines: for the first (with a list's mark, once) and for the rest.
    fn prefixes(&mut self) -> (Ln, Ln) {
        let mut rest = Ln::default();
        self.before.iter().for_each(|(part, _)| join(&mut rest, part));
        let Some(mark) = self.mark.take() else { return (rest.clone(), rest) };
        let mut first = Ln::default();
        self.before[..self.before.len().saturating_sub(1)].iter().for_each(|(part, _)| join(&mut first, part));
        join(&mut first, &mark);
        (first, rest)
    }

    fn blank(&mut self) {
        if self.loose && !self.out.is_empty() {
            let mut line = Ln::default();
            self.before.iter().filter(|(_, bar)| *bar).for_each(|(part, _)| join(&mut line, part));
            self.out.push(line);
        }
        self.loose = false;
    }

    fn paragraph(&mut self) {
        if self.runs.is_empty() {
            return;
        }
        self.blank();
        let runs = std::mem::take(&mut self.runs);
        let (mut first, rest) = self.prefixes();
        for part in runs.split(|(_, t)| t == "\n") {
            self.out.append(&mut wrap(part, self.width, &first, &rest));
            first = rest.clone();
        }
    }

    fn code(&mut self, lang: &str, body: &str, at: usize, codes: &mut Codes) {
        self.blank();
        let bar = self.palette.fg("SCROLLBAR");
        // the fence's first line may have been drawn before all of the language's name was there
        let block = codes.blocks.entry(at).or_insert_with(|| Coloured::new(lang));
        if !block.is_for(lang) {
            *block = Coloured::new(lang);
        }
        let (lines, waits) = block.lines(body);
        codes.waits |= waits;
        let run = |(colour, text): (Option<&str>, String)| (self.palette.fg(colour.unwrap_or("CODE")), text);
        let mut lines: Vec<Runs> = lines.into_iter().map(|l| l.into_iter().map(run).collect()).collect();
        let (first, rest) = self.prefixes();
        while lines.len() > 1 && lines.last().is_some_and(|l| l.iter().all(|(_, t)| t.trim().is_empty())) {
            lines.pop();
        }
        if lines.is_empty() {
            lines.push(Vec::new());
        }
        for (n, line) in lines.iter().enumerate() {
            let mut a = if n == 0 { first.clone() } else { rest.clone() };
            let mut b = rest.clone();
            a.push(bar, "▏ ");
            b.push(bar, "▏ ");
            self.out.append(&mut wrap_code(line, self.width, &a, &b));
        }
        self.loose = true;
    }

    fn event(&mut self, event: Event) {
        let style = self.style();
        match event {
            Event::Text(t) => {
                // a link to a file on this computer is its text, in the colour of code: never a link to open
                let file = self.links.last().is_some_and(|l| l.to_lowercase().starts_with("file:"));
                let style = if file { self.palette.fg("CODE_INLINE") } else { style };
                self.text(style, &t);
            }
            Event::Code(t) => self.text(style.fg(self.palette.get("CODE_INLINE")), &t),
            Event::SoftBreak => self.text(style, " "),
            Event::HardBreak => self.runs.push((style, "\n".into())),
            Event::Html(t) | Event::InlineHtml(t) => {
                for (n, line) in t.split('\n').enumerate() {
                    if n > 0 {
                        self.runs.push((style, "\n".into()));
                    }
                    if !line.is_empty() {
                        self.text(style, line);
                    }
                }
            }
            Event::Rule => {
                self.paragraph();
                self.blank();
                let (mut line, _) = self.prefixes();
                let room = self.width.saturating_sub(line.width());
                line.push(self.palette.fg("SCROLLBAR"), &"─".repeat(room));
                self.out.push(line);
                self.loose = true;
            }
            Event::TaskListMarker(done) => self.text(self.palette.fg("DIM"), if done { "☑ " } else { "☐ " }),
            Event::Start(tag) => self.start(tag),
            Event::End(tag) => self.end(tag),
            _ => {}
        }
    }

    fn start(&mut self, tag: Tag) {
        let style = self.style();
        match tag {
            Tag::Paragraph => self.paragraph(),
            Tag::HtmlBlock => self.paragraph(),
            Tag::Heading { level, .. } => {
                self.paragraph();
                let bold = style.add_modifier(Modifier::BOLD);
                self.styles.push(if level == HeadingLevel::H1 {
                    bold.add_modifier(Modifier::UNDERLINED)
                } else {
                    bold
                });
            }
            Tag::BlockQuote(_) => {
                self.paragraph();
                self.blank();
                self.before.push((Ln::of(self.palette.fg("DIM"), "▌ "), true));
            }
            Tag::List(start) => {
                self.paragraph();
                if self.lists.is_empty() {
                    self.blank();
                }
                self.lists.push(start);
            }
            Tag::Item => {
                self.paragraph();
                self.loose = false;
                let depth = self.lists.len().max(1) - 1;
                let mark = match self.lists.last_mut() {
                    Some(Some(n)) => {
                        *n += 1;
                        format!("{}. ", *n - 1)
                    }
                    _ => ["• ", "◦ ", "▪ "][depth % 3].to_string(),
                };
                self.before.push((Ln::of(Style::new(), " ".repeat(mark.width())), false));
                self.mark = Some(Ln::of(self.palette.fg("DIM"), mark));
            }
            Tag::Emphasis => self.styles.push(style.add_modifier(Modifier::ITALIC)),
            Tag::Strong => self.styles.push(style.add_modifier(Modifier::BOLD)),
            Tag::Strikethrough => self.styles.push(style.add_modifier(Modifier::CROSSED_OUT)),
            Tag::Link { dest_url, .. } | Tag::Image { dest_url, .. } => {
                self.links.push(dest_url.to_string());
                self.styles.push(style.fg(self.palette.get("LINK")).add_modifier(Modifier::UNDERLINED));
            }
            Tag::Table(align) => {
                self.paragraph();
                self.blank();
                self.table = Some(Table { align, rows: Vec::new() });
            }
            Tag::TableHead | Tag::TableRow => {
                if matches!(tag, Tag::TableHead) {
                    self.styles.push(self.palette.fg("LIST_MARK").add_modifier(Modifier::BOLD));
                }
                if let Some(table) = self.table.as_mut() {
                    table.rows.push(Vec::new());
                }
            }
            _ => {}
        }
    }

    fn end(&mut self, tag: TagEnd) {
        match tag {
            TagEnd::Paragraph | TagEnd::HtmlBlock => {
                self.paragraph();
                self.loose = true;
            }
            TagEnd::Heading(_) => {
                self.styles.pop();
                self.paragraph();
                self.loose = true;
            }
            TagEnd::BlockQuote(_) => {
                self.paragraph();
                self.before.pop();
                self.loose = true;
            }
            TagEnd::Item => {
                self.paragraph();
                if self.mark.is_some() {
                    let (line, _) = self.prefixes(); // an item with nothing in it yet
                    self.out.push(line);
                }
                self.before.pop();
                self.loose = false;
            }
            TagEnd::List(_) => {
                self.lists.pop();
                self.loose = self.lists.is_empty();
            }
            TagEnd::Emphasis | TagEnd::Strong | TagEnd::Strikethrough | TagEnd::TableHead => {
                self.styles.pop();
            }
            TagEnd::Link | TagEnd::Image => {
                self.styles.pop();
                // where it leads, for the terminal to open: it knows only an address it can see
                let to = self.links.pop().filter(|to| to.starts_with("http"));
                let said: String = self.runs.iter().map(|(_, text)| text.as_str()).collect();
                if let Some(to) = to.filter(|to| !said.ends_with(to.trim_end_matches('/'))) {
                    self.text(self.palette.fg("LINK"), &format!(" ({to})"));
                }
            }
            TagEnd::TableCell => {
                let mut cell = std::mem::take(&mut self.runs);
                cell.iter_mut().filter(|(_, text)| text == "\n").for_each(|(_, text)| *text = " ".into());
                if let Some(row) = self.table.as_mut().and_then(|t| t.rows.last_mut()) {
                    row.push(cell);
                }
            }
            TagEnd::Table => {
                if let Some(table) = self.table.take() {
                    self.draw_table(&table);
                }
                self.loose = true;
            }
            _ => {}
        }
    }

    fn draw_table(&mut self, table: &Table) {
        let count = table.rows.iter().map(Vec::len).max().unwrap_or(0);
        if count == 0 {
            return;
        }
        let mut widths = vec![1; count];
        for row in &table.rows {
            for (n, cell) in row.iter().enumerate() {
                widths[n] = widths[n].max(cell.iter().map(|(_, t)| t.width()).sum());
            }
        }
        let (first, rest) = self.prefixes();
        let room = self.width.saturating_sub(rest.width() + 2 * (count - 1)).max(count);
        let mut over = widths.iter().sum::<usize>().saturating_sub(room);
        while over > 0 {
            // the widest column gives a cell at a time until the table fits
            let Some(most) = widths.iter_mut().max().filter(|w| **w > 1) else { break };
            *most -= 1;
            over -= 1;
        }
        let none = Runs::new();
        for (n, row) in table.rows.iter().enumerate() {
            let cells: Vec<Vec<Ln>> =
                (0..count).map(|c| wrap(row.get(c).unwrap_or(&none), widths[c], &BLANK, &BLANK)).collect();
            for y in 0..cells.iter().map(Vec::len).max().unwrap_or(1) {
                let mut line = if n == 0 && y == 0 { first.clone() } else { rest.clone() };
                for (c, cell) in cells.iter().enumerate() {
                    if c > 0 {
                        line.push(Style::new(), "  ");
                    }
                    let spare = widths[c].saturating_sub(cell.get(y).map_or(0, Ln::width));
                    let left = match table.align.get(c) {
                        Some(Alignment::Right) => spare,
                        Some(Alignment::Center) => spare / 2,
                        _ => 0,
                    };
                    line.push(Style::new(), &" ".repeat(left));
                    if let Some(ln) = cell.get(y) {
                        join(&mut line, ln);
                    }
                    line.push(Style::new(), &" ".repeat(spare - left));
                }
                self.out.push(line);
            }
            if n == 0 {
                let mut line = rest.clone();
                let total = widths.iter().sum::<usize>() + 2 * (count - 1);
                line.push(self.palette.fg("SCROLLBAR"), &"─".repeat(total));
                self.out.push(line);
            }
        }
    }
}

/// Code is broken at the window's edge, blanks and all.
fn wrap_code(runs: &[(Style, String)], width: usize, first: &Ln, rest: &Ln) -> Vec<Ln> {
    let mut out = Vec::new();
    let mut line = first.clone();
    let mut used = line.width();
    let room = width.max(used + 1);
    for (style, text) in runs {
        let wide = text.width();
        if used + wide <= room {
            line.push(*style, text);
            used += wide;
            continue;
        }
        for g in text.graphemes(true) {
            if used + g.width() > room {
                out.push(std::mem::replace(&mut line, rest.clone()));
                line.joined = Some("");
                used = line.width();
            }
            line.push(*style, g);
            used += g.width();
        }
    }
    out.push(line);
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use ratatui::style::Color;

    fn lines(md: &Md) -> Vec<String> {
        (0..md.len()).map(|i| md.line(i).unwrap().text().trim_end().to_string()).collect()
    }
    fn texts(src: &str, width: usize) -> Vec<String> {
        let mut md = Md::new(src);
        md.layout(width, &Palette::default());
        lines(&md)
    }

    const SAMPLE: &str = "# Title\n\nSome *text* that is **long enough** to be wrapped here.\n\n- one\n- two with `code`\n  - inner\n- three\n\n1. first\n2. second\n\n```python\ndef f(x):\n    return x\n\nprint(f(1))\n```\n\n> quoted\n> words\n\n| a | b |\n|---|--:|\n| 1 | 22 |\n\n    indented code\n\nEnd [link](http://x.y).\n";

    #[test]
    fn blocks_have_one_blank_line_between_them() {
        assert_eq!(texts("# T\n\npara\n\n- a\n- b\n\nend", 40), ["T", "", "para", "", "• a", "• b", "", "end"]);
    }

    #[test]
    fn an_answer_in_pieces_is_drawn_at_each_step_as_the_whole_of_it_so_far() {
        for size in [1, 3, 7, 16, 50] {
            let mut md = Md::default();
            let chars: Vec<char> = SAMPLE.chars().collect();
            for piece in chars.chunks(size) {
                md.push(&piece.iter().collect::<String>());
                md.layout(30, &Palette::default());
                assert_eq!(lines(&md), texts(&md.src, 30), "pieces of {size}: {:?}", md.src);
            }
        }
    }

    #[test]
    fn no_line_is_wider_than_the_window() {
        for width in [10, 24, 60] {
            for line in texts(SAMPLE, width) {
                assert!(line.width() <= width, "{width}: {line:?}");
            }
        }
    }

    #[test]
    fn code_that_gets_its_colours_is_laid_out_again_by_itself_as_the_whole_would_be() {
        crate::code::held::hold();
        let names = ["TEXT", "CODE", "SCROLLBAR", "DIM", "SUCCESS", "SHELL", "WARNING", "ACCEPT_EDITS", "LIST_MARK"];
        let palette = Palette(names.iter().zip(1..).map(|(n, i)| (n.to_string(), Color::Indexed(i))).collect());
        let src = "Some words.\n\n```python\ndef f(x):\n    return x\n```\n\n- a list\n\n  ```rust\n  fn g() {}\n  \
                   ```\n\nMore words.\n\n```python\nn = 12\n";
        // the colours come; true when the words before the code stayed as they were drawn
        let colour = |md: &mut Md| {
            assert!(md.waits() && !md.waiting.is_empty() && md.tail_waits, "code waits, kept and in the last block");
            let first = std::mem::replace(&mut md.kept[0], Ln::of(Style::new(), "not laid out again"));
            crate::code::held::colour();
            md.recolour();
            md.layout(30, &palette);
            let stayed = md.line(0).unwrap().text() == "not laid out again";
            md.kept[0] = first;
            stayed
        };
        let mut md = Md::default();
        for piece in src.chars().collect::<Vec<_>>().chunks(4) {
            md.push(&piece.iter().collect::<String>());
            md.layout(30, &palette);
        }
        assert!(colour(&mut md), "an answer that came in pieces");
        let mut whole = Md::new(src);
        whole.layout(30, &palette);
        assert!(colour(&mut whole), "an answer that came whole");
        let mut anew = Md::new(src); // all of it laid out again with its colours
        anew.layout(30, &palette);
        crate::code::held::colour();
        anew.redo();
        anew.layout(30, &palette);
        let drawn = |md: &Md| (0..md.len()).map(|n| md.line(n).unwrap().clone()).collect::<Vec<_>>();
        assert_eq!(drawn(&md), drawn(&anew));
        assert_eq!(drawn(&whole), drawn(&anew));
        assert!(!md.waits() && !whole.waits());
        let coloured =
            |text: &str, colour| drawn(&md).iter().any(|l| l.runs.contains(&(palette.fg(colour), text.into())));
        assert!(coloured("f", "SUCCESS") && coloured("g", "SUCCESS") && coloured("12", "ACCEPT_EDITS"));
    }

    #[test]
    fn a_link_defined_in_another_block_of_a_whole_answer_leads_there() {
        let src = "[r]: http://x.y\n\nSee [a][r].\n\nMore.\n\nEnd.\n";
        assert_eq!(texts(src, 60), ["See a (http://x.y).", "", "More.", "", "End."]);
    }

    #[test]
    fn a_list_item_wraps_under_its_own_text() {
        assert_eq!(texts("- aaa bbb ccc", 9), ["• aaa bbb", "  ccc"]);
    }

    #[test]
    fn a_web_link_shows_where_it_leads_and_a_file_is_no_link() {
        let said = |text: &str| texts(text, 80).concat();
        assert!(said("[the docs](https://a.b/c)").contains("the docs (https://a.b/c)"));
        assert_eq!(said("<https://a.b/c>").matches("https://a.b/c").count(), 1);
        assert!(!said("[a.py](file:///C:/a.py)").contains("file:"));
    }
}
