//! Vim keys for the prompt: insert, normal, visual and visual line modes over the `Editor`'s text and cursor.
//! A command is read as count, operator, count, then a motion, a text object or a command of its own, and done once
//! it is whole. Each command is one undo step, and `.` repeats the last change with what was typed in it.

use crate::editor::{Editor, cells};
use crossterm::event::{KeyCode, KeyEvent, KeyModifiers};
use unicode_segmentation::UnicodeSegmentation;

/// The largest count taken, so that no key holds the window up.
const MOST: usize = 10_000;
/// The most a put or a counted insertion adds, in bytes.
const MOST_ADDED: usize = 1 << 20;
/// What `>` and `<` move a line by, in spaces.
const SHIFT: usize = 2;
const DEL: char = '\x7f';

#[derive(Clone, Copy, PartialEq, Default)]
enum Mode {
    #[default]
    Insert,
    Normal,
    Visual,
    VisualLine,
}

/// How an operator takes a motion: up to where it goes, with that letter, or the whole lines between.
#[derive(Clone, Copy, PartialEq)]
enum Kind {
    Exclusive,
    Inclusive,
    Lines,
}

#[derive(Clone, Default)]
struct Cmd {
    count: Option<usize>,
    op: Option<char>, // d c y > <, and ~ u U for g~ gu gU
    what: Vec<char>,  // the motion, the object or the command
}

/// What an insertion did where it began: letters taken before and after that point, and the text put in.
#[derive(Clone, Default, PartialEq)]
struct Typed {
    before: usize,
    after: usize,
    text: String,
}

/// A change, for `.`: its command, what was typed after it, and the visual mode and size it was done over.
#[derive(Clone, Default)]
struct Change {
    cmd: Cmd,
    typed: Option<Typed>,
    size: Option<(Mode, usize)>,
}

/// An insertion under way: the text and cursor when it began, the change that began it and its count.
struct Insert {
    start: String,
    at: usize,
    change: Change,
    count: usize,
    moved: bool, // a move came: what is typed after it is an insertion of its own
    again: bool, // this is that insertion
}

#[derive(Default)]
pub struct Vim {
    mode: Mode,
    keys: Vec<char>,            // a half-typed command
    anchor: usize,              // the other end of a visual selection
    register: (String, bool),   // what was yanked or deleted last, and whether it is whole lines
    find: Option<(char, char)>, // the last f F t T and its letter, for ; and ,
    want: Option<usize>,        // the column j and k keep to; usize::MAX after $
    last: Option<Change>,
    doing: Change, // the command running now
    insert: Option<Insert>,
}

impl Vim {
    /// One key; false when it is the window's. In insert mode every key but Esc is; in the others Enter, keys
    /// with Ctrl or Alt, and Down or Up with nothing pending but a count on the last or first line, for the later
    /// or earlier message.
    pub fn key(&mut self, e: &mut Editor, key: KeyEvent) -> bool {
        if key.code == KeyCode::Esc {
            return self.escape(e);
        }
        if self.mode == Mode::Insert {
            self.note(e, key);
            return false;
        }
        if !e.text.is_char_boundary(self.anchor) {
            self.anchor = e.at; // the window changed the text under a selection
        }
        self.settle(e);
        // f t F T r wait for a letter: another key drops the command and is used up
        let awaits = matches!(self.keys.last(), Some('f' | 't' | 'F' | 'T' | 'r'));
        let c = match letter(key) {
            Some(c) if !awaits || matches!(key.code, KeyCode::Char(_) | KeyCode::Tab) => c,
            other => {
                self.keys.clear();
                return other.is_some();
            }
        };
        let digits = self.keys.iter().all(char::is_ascii_digit);
        let edge = match c {
            'k' => e.line_start(e.at) == 0,
            'j' => e.line_end(e.at) == e.text.len(),
            _ => false,
        };
        if edge && digits && self.mode == Mode::Normal {
            self.keys.clear();
            return false;
        }
        if c == DEL && digits && !self.keys.is_empty() {
            self.keys.pop(); // Delete takes back a count's last digit
            return true;
        }
        self.keys.push(c);
        if let Some(cmd) = parse(&self.keys, self.mode != Mode::Normal) {
            self.keys.clear();
            self.run(e, cmd);
        } else if self.keys.len() > 16 {
            self.keys.clear();
        }
        self.settle(e);
        true
    }

    /// Esc: true when it was vim's, leaving insert or a visual mode or dropping a half-typed command.
    pub fn escape(&mut self, e: &mut Editor) -> bool {
        let was = (self.mode, self.keys.is_empty());
        self.keys.clear();
        match self.mode {
            Mode::Insert => self.leave_insert(e),
            Mode::Visual | Mode::VisualLine => self.mode = Mode::Normal,
            Mode::Normal => {}
        }
        self.settle(e);
        was != (Mode::Normal, true)
    }

    /// Back to insert mode with nothing pending, for a prompt the window emptied.
    pub fn start_typing(&mut self) {
        (self.mode, self.insert, self.want) = (Mode::Insert, None, None);
        self.keys.clear();
    }

    /// The window put other text in: an insertion under way began in text that is gone, and is not kept for `.`.
    pub fn replaced(&mut self) {
        self.insert = None;
    }

    /// Whether a letter goes into the text.
    pub fn types(&self) -> bool {
        self.mode == Mode::Insert
    }

    /// The footer's word for the mode.
    pub fn mode(&self) -> &'static str {
        match self.mode {
            Mode::Insert => "-- INSERT --",
            Mode::Normal => "-- NORMAL --",
            Mode::Visual => "-- VISUAL --",
            Mode::VisualLine => "-- VISUAL LINE --",
        }
    }

    /// The cursor stays on a letter in normal mode, and the editor shows a visual mode's span.
    fn settle(&mut self, e: &mut Editor) {
        e.held = matches!(self.mode, Mode::Visual | Mode::VisualLine).then(|| self.picked(e));
        if self.mode == Mode::Normal && e.at == e.line_end(e.at) && e.at > e.line_start(e.at) {
            e.go(e.left(e.at), false);
        }
    }

    /// An insert-mode key, before the window does it. A move ends what `.` repeats; what is typed after it is an
    /// insertion of its own.
    fn note(&mut self, e: &Editor, key: KeyEvent) {
        let fresh =
            || Insert { start: e.text.clone(), at: e.at, change: typing(), count: 1, moved: false, again: false };
        let ins = self.insert.get_or_insert_with(fresh);
        if ins.moved {
            *ins = Insert { again: true, ..fresh() };
        }
        if matches!(
            key.code,
            KeyCode::Left | KeyCode::Right | KeyCode::Up | KeyCode::Down | KeyCode::Home | KeyCode::End
        ) {
            ins.moved = true;
            let typed = typed(&ins.start, ins.at, &e.text);
            if typed != Typed::default() {
                self.last = Some(Change { typed: Some(typed), ..ins.change.clone() });
            }
        }
    }

    fn insert_at(&mut self, e: &mut Editor, at: usize, count: usize) {
        e.go(at, false);
        self.mode = Mode::Insert;
        let change = self.doing.clone();
        self.insert = Some(Insert { start: e.text.clone(), at, change, count, moved: false, again: false });
    }

    /// Esc in insert mode: the text typed goes in `count` times, is kept for `.`, and the cursor steps back.
    fn leave_insert(&mut self, e: &mut Editor) {
        if let Some(ins) = self.insert.take() {
            let typed = typed(&ins.start, ins.at, &e.text);
            let more = match ins.change.cmd.what[..] {
                ['o' | 'O'] => format!("\n{}", typed.text),
                _ => typed.text.clone(),
            };
            if ins.count > 1 && !typed.text.is_empty() && more.len() * ins.count < MOST_ADDED {
                e.splice(e.at, e.at, &more.repeat(ins.count - 1));
            }
            if !(ins.again && typed == Typed::default()) {
                self.last = Some(Change { typed: Some(typed), ..ins.change });
            }
        }
        e.one_step(false);
        self.mode = Mode::Normal;
        if e.at > e.line_start(e.at) {
            e.go(e.left(e.at), false);
        }
    }

    /// A whole command, as one undo step; one that changed the text is kept for `.`.
    fn run(&mut self, e: &mut Editor, cmd: Cmd) {
        let size = (self.mode != Mode::Normal).then(|| self.size(e));
        self.doing = Change { cmd: cmd.clone(), typed: None, size };
        e.one_step(true);
        self.exec(e, &cmd);
        if self.mode != Mode::Insert && e.one_step(false) && cmd.what != ['.'] {
            self.last = Some(self.doing.clone());
        }
    }

    fn exec(&mut self, e: &mut Editor, cmd: &Cmd) {
        let want = self.want.take();
        if self.mode != Mode::Normal {
            return self.visual(e, cmd, want);
        }
        let (op, what) = match cmd.what[..] {
            _ if cmd.op.is_some() => (cmd.op, &cmd.what[..]),
            ['x' | DEL] => (Some('d'), &['l'][..]),
            ['X'] => (Some('d'), &['h'][..]),
            ['D'] => (Some('d'), &['$'][..]),
            ['C'] => (Some('c'), &['$'][..]),
            ['s'] => (Some('c'), &['l'][..]),
            ['S'] => (Some('c'), &['_'][..]),
            ['Y'] => (Some('y'), &['_'][..]),
            _ => (None, &cmd.what[..]),
        };
        if let Some(op) = op {
            return self.operator(e, op, what, cmd.count, want);
        }
        let (n, at) = (cmd.count.unwrap_or(1), e.at);
        let (ls, le) = (e.line_start(at), e.line_end(at));
        match cmd.what[..] {
            ['i'] => self.insert_at(e, at, n),
            ['a'] => self.insert_at(e, if at < le { e.right(at) } else { at }, n),
            ['I'] => self.insert_at(e, ls + blanks(&e.text[ls..le]), n),
            ['A'] => self.insert_at(e, le, n),
            ['o'] => {
                e.splice(le, le, "\n");
                self.insert_at(e, le + 1, n);
            }
            ['O'] => {
                e.splice(ls, ls, "\n");
                self.insert_at(e, ls, n);
            }
            ['v'] => self.select(e, Mode::Visual, n),
            ['V'] => self.select(e, Mode::VisualLine, n),
            [p @ ('p' | 'P')] => self.put(e, p == 'p', n),
            ['J'] => self.join(e, at, n.max(2) - 1),
            ['u'] => (0..n).for_each(|_| e.undo()),
            ['.'] => self.repeat(e, cmd.count),
            ['~'] => {
                let b = (0..n).fold(at, |x, _| if x < le { e.right(x) } else { x });
                let s = recase(&e.text[at..b], '~');
                e.splice(at, b, &s);
            }
            ['r', c] => {
                let b = (0..n).try_fold(at, |x, _| (x < le).then(|| e.right(x)));
                if let Some(b) = b {
                    let s = c.to_string().repeat(n);
                    e.splice(at, b, &s);
                    e.go(at + s.len() - c.len_utf8(), false);
                }
            }
            _ => {
                if let Some((to, _)) = self.motion(e, &cmd.what, n, cmd.count.is_some(), None, want) {
                    e.go(to, false);
                }
            }
        }
    }

    /// An operator over a motion or a text object, with vim's rules for where it starts and ends.
    fn operator(&mut self, e: &mut Editor, op: char, what: &[char], count: Option<usize>, want: Option<usize>) {
        let (n, at) = (count.unwrap_or(1), e.at);
        let span = match *what {
            [o @ ('i' | 'a'), c] => object(e, at, o == 'a', c, n).map(|(a, b)| (a, b, Kind::Exclusive)),
            _ => self.motion(e, what, n, count.is_some(), Some(op), want).map(|(to, k)| (at.min(to), at.max(to), k)),
        };
        let Some((a, mut b, mut kind)) = span else { return };
        if kind == Kind::Inclusive {
            b = e.right(b);
        } else if kind == Kind::Exclusive && b > a && b == e.line_start(b) && e.text[a..b].contains('\n') {
            // an end at a line's start ends the line before; from the indent on it takes whole lines
            b -= 1;
            if in_indent(e, a) {
                kind = Kind::Lines;
            }
        }
        let rest_blank = e.text[b..e.line_end(b)].trim().is_empty();
        if op == 'd' && kind != Kind::Lines && e.text[a..b].contains('\n') && rest_blank && in_indent(e, a) {
            kind = Kind::Lines; // as vim: a delete over lines that leaves only blanks takes the lines
        }
        self.apply(e, op, a, b, kind == Kind::Lines, 1);
    }

    /// Does `op` over the text from `a` to `b`, or over the whole lines they are in; `n` times for a shift.
    fn apply(&mut self, e: &mut Editor, op: char, a: usize, b: usize, lines: bool, n: usize) {
        let lines = lines || op == '>' || op == '<';
        let (x, y) = if lines { (e.line_start(a), e.line_end(b)) } else { (a, b) };
        let cut = e.text[x..y].to_string();
        if op != 'y' {
            e.go(if lines { first_letter(e, x) } else { a }, false); // where undo puts the cursor back
        }
        match op {
            'y' => {
                self.register = (cut, lines);
                e.go(a, false);
            }
            'd' | 'c' => {
                if lines || x < y {
                    self.register = (cut, lines);
                }
                if lines && op == 'd' {
                    // the lines go with a line break: the one after them, or for the last lines the one before
                    let (x, y) = if y < e.text.len() { (x, y + 1) } else { (x.saturating_sub(1), y) };
                    e.splice(x, y, "");
                    e.go(first_letter(e, e.line_start(x)), false);
                } else {
                    e.splice(x, y, "");
                    if op == 'c' {
                        self.insert_at(e, x, 1);
                    }
                }
            }
            '>' | '<' => {
                let by = (SHIFT * n) as isize * if op == '>' { 1 } else { -1 };
                let s: Vec<String> = cut.split('\n').map(|line| shifted(line, by)).collect();
                e.splice(x, y, &s.join("\n"));
                e.go(first_letter(e, x), false);
            }
            _ => {
                e.splice(x, y, &recase(&cut, op));
                e.go(x, false);
            }
        }
    }

    fn visual(&mut self, e: &mut Editor, cmd: &Cmd, want: Option<usize>) {
        let n = cmd.count.unwrap_or(1);
        let (a, b) = self.picked(e);
        let (lo, hi) = (self.anchor.min(e.at), self.anchor.max(e.at));
        let lines = self.mode == Mode::VisualLine;
        match cmd.what[..] {
            ['o' | 'O'] => {
                let at = e.at;
                e.go(self.anchor, false);
                self.anchor = at;
            }
            [v @ ('v' | 'V')] => {
                let to = if v == 'v' { Mode::Visual } else { Mode::VisualLine };
                self.mode = if self.mode == to { Mode::Normal } else { to };
            }
            [c @ ('d' | 'x' | DEL | 'X' | 'D' | 'y' | 'Y' | 'c' | 's' | 'C' | 'S' | '~' | 'u' | 'U' | '>' | '<')] => {
                let op = match c {
                    'x' | DEL | 'X' | 'D' => 'd',
                    'Y' => 'y',
                    's' | 'C' | 'S' => 'c',
                    _ => c,
                };
                self.mode = Mode::Normal;
                if lines || "XDYCS".contains(c) {
                    self.apply(e, op, e.line_start(lo), hi, true, n);
                } else {
                    self.apply(e, op, a, b, false, n);
                }
            }
            ['J'] => {
                self.mode = Mode::Normal;
                self.join(e, lo, e.text[lo..hi].matches('\n').count().max(1));
            }
            ['r', c] => {
                self.mode = Mode::Normal;
                let s: String = e.text[a..b].graphemes(true).map(|g| if g == "\n" { '\n' } else { c }).collect();
                e.splice(a, b, &s);
                e.go(a, false);
            }
            [p @ ('p' | 'P')] => self.replace(e, a, b, lines, p == 'p', n),
            [o @ ('i' | 'a'), c] => self.extend(e, o == 'a', c, n),
            _ => {
                if let Some((to, _)) = self.motion(e, &cmd.what, n, cmd.count.is_some(), None, want) {
                    e.go(to, false);
                }
            }
        }
    }

    /// The span a visual mode covers: the letters from the anchor to the cursor, or their whole lines.
    fn picked(&self, e: &Editor) -> (usize, usize) {
        let (a, b) = (self.anchor.min(e.at), self.anchor.max(e.at));
        if self.mode == Mode::VisualLine { (e.line_start(a), e.line_end(b)) } else { (a, e.right(b)) }
    }

    /// A visual mode's size, for `.` to take as much again: in letters, or in lines.
    fn size(&self, e: &Editor) -> (Mode, usize) {
        let (a, b) = self.picked(e);
        let span = &e.text[a..b];
        let n =
            if self.mode == Mode::VisualLine { span.matches('\n').count() + 1 } else { span.graphemes(true).count() };
        (self.mode, n)
    }

    /// Starts a visual mode at the cursor over `size` letters or lines.
    fn select(&mut self, e: &mut Editor, mode: Mode, size: usize) {
        (self.mode, self.anchor) = (mode, e.at);
        let to = match mode {
            Mode::VisualLine => line_off(e, e.at, size as i64 - 1).map_or(e.at, |l| at_col(e, l, col(e, e.at), false)),
            _ => (1..size).fold(e.at, |x, _| e.right(x)),
        };
        e.go(to, false);
    }

    /// A text object in a visual mode: the selection becomes it, or grows by it.
    fn extend(&mut self, e: &mut Editor, around: bool, c: char, n: usize) {
        self.mode = Mode::Visual;
        let (lo, hi) = self.picked(e);
        let one = self.anchor == e.at;
        let found = if !one && matches!(c, 'w' | 'W') {
            object(e, e.right(e.at), around, c, n).map(|(_, b)| (lo, b))
        } else {
            // a bracketed object no bigger than the selection gives way to the one around it
            let tries = if matches!(c, 'w' | 'W' | '"' | '\'') { 1 } else { MOST };
            (n..n + tries).map_while(|k| object(e, e.at, around, c, k)).find(|&(a, b)| one || a < lo || b > hi)
        };
        if let Some((a, b)) = found.filter(|(a, b)| b > a) {
            self.anchor = a;
            e.go(e.left(b), false);
        }
    }

    /// `p` or `P` after the cursor or before it, `n` times; whole lines go below or above its line.
    fn put(&mut self, e: &mut Editor, after: bool, n: usize) {
        let (reg, lines) = self.register.clone();
        if (reg.is_empty() && !lines) || reg.len() * n > MOST_ADDED {
            return;
        }
        if lines {
            let block = vec![reg.as_str(); n].join("\n");
            let at = if after { e.line_end(e.at) } else { e.line_start(e.at) };
            e.splice(at, at, &if after { format!("\n{block}") } else { format!("{block}\n") });
            e.go(first_letter(e, if after { at + 1 } else { at }), false);
        } else {
            let at = if after && e.at < e.line_end(e.at) { e.right(e.at) } else { e.at };
            let block = reg.repeat(n);
            e.splice(at, at, &block);
            e.go(if block.contains('\n') { at } else { e.left(at + block.len()) }, false);
        }
    }

    /// `p` or `P` over a selection: the register in its place; `p` keeps what it took in the register.
    fn replace(&mut self, e: &mut Editor, a: usize, b: usize, lines: bool, keep: bool, n: usize) {
        let (reg, reg_lines) = self.register.clone();
        if (reg.is_empty() && !reg_lines) || reg.len() * n > MOST_ADDED {
            return;
        }
        self.mode = Mode::Normal;
        if keep {
            self.register = (e.text[a..b].to_string(), lines);
        }
        let block = if reg_lines { vec![reg.as_str(); n].join("\n") } else { reg.repeat(n) };
        if lines || !reg_lines {
            e.splice(a, b, &block);
            let to = if lines {
                first_letter(e, a)
            } else if block.contains('\n') {
                a
            } else {
                e.left(a + block.len())
            };
            e.go(to, false);
        } else {
            e.splice(a, b, &format!("\n{block}\n"));
            e.go(a + 1, false);
        }
    }

    /// Joins the line at `at` with the `joins` lines below it, as many as there are, a space between.
    fn join(&mut self, e: &mut Editor, at: usize, joins: usize) {
        let ls = e.line_start(at);
        let Some(last) = line_off(e, ls, joins as i64) else { return };
        let le = e.line_end(last);
        let (mut out, mut cursor) = (String::new(), 0);
        for (i, line) in e.text[ls..le].split('\n').enumerate() {
            if i > 0 {
                let line = line.trim_start_matches([' ', '\t']);
                cursor = out.len();
                if !(out.is_empty() || out.ends_with([' ', '\t']) || line.is_empty() || line.starts_with(')')) {
                    out.push(' ');
                }
                out.push_str(line);
            } else {
                out.push_str(line);
            }
        }
        e.splice(ls, le, &out);
        e.go(ls + cursor, false);
    }

    /// `.`: the last change again, with `count` in place of its own, over as much text as a visual one took.
    fn repeat(&mut self, e: &mut Editor, count: Option<usize>) {
        let Some(last) = self.last.clone() else { return };
        if let Some((mode, size)) = last.size {
            self.select(e, mode, size);
        }
        self.run(e, Cmd { count: count.or(last.cmd.count), ..last.cmd });
        if let (Some(typed), Mode::Insert) = (&last.typed, self.mode) {
            let a = (0..typed.before).fold(e.at, |x, _| e.left(x));
            let b = (0..typed.after).fold(e.at, |x, _| e.right(x));
            e.splice(a, b, &typed.text);
            self.leave_insert(e);
        }
    }

    /// Where a motion goes from the cursor and how an operator takes it; None when it cannot go.
    fn motion(
        &mut self,
        e: &Editor,
        what: &[char],
        n: usize,
        counted: bool,
        op: Option<char>,
        want: Option<usize>,
    ) -> Option<(usize, Kind)> {
        use Kind::*;
        let at = e.at;
        let (ls, le) = (e.line_start(at), e.line_end(at));
        let visual = self.mode != Mode::Normal;
        let (to, kind) = match *what {
            ['h'] => ((0..n).fold(at, |x, _| if x > ls { e.left(x) } else { x }), Exclusive),
            // with an operator l may reach the line's end, so that x takes the last letter
            ['l' | ' '] if op.is_some() => {
                return Some(((0..n).fold(at, |x, _| if x < le { e.right(x) } else { x }), Exclusive));
            }
            ['l' | ' '] => ((0..n).fold(at, |x, _| if x < e.left(le) { e.right(x) } else { x }), Exclusive),
            [j @ ('j' | 'k' | '_')] => {
                let way = match j {
                    'j' => n as i64,
                    'k' => -(n as i64),
                    _ => n as i64 - 1,
                };
                let line = line_off(e, at, way)?;
                let want = want.unwrap_or_else(|| col(e, at));
                self.want = Some(want);
                return Some((at_col(e, line, want, visual && want == usize::MAX), Lines));
            }
            // cw changes to the word's end, as ce
            [w @ ('w' | 'W')] if op == Some('c') && class(e, at, w == 'W') != 0 => {
                (word_end(e, at, n, w == 'W', true), Inclusive)
            }
            [w @ ('w' | 'W')] => (word_on(e, at, n, w == 'W', op.is_some()), Exclusive),
            [w @ ('e' | 'E')] => (word_end(e, at, n, w == 'E', false), Inclusive),
            [w @ ('b' | 'B')] => (word_back(e, at, n, w == 'B'), Exclusive),
            ['0'] => (ls, Exclusive),
            ['^'] => (first_letter(e, ls), Exclusive),
            ['$'] => {
                let line = line_off(e, at, n as i64 - 1)?;
                let end = e.line_end(line);
                self.want = Some(usize::MAX);
                return Some(match () {
                    _ if end == line => (line, Exclusive),
                    _ if visual => (end, Inclusive),
                    _ => (e.left(end), Inclusive),
                });
            }
            ['g', 'g'] | ['G'] => {
                let line = match what[0] {
                    _ if counted => line_off(e, 0, n as i64 - 1).unwrap_or(0),
                    'g' => 0,
                    _ => e.line_start(e.text.len()),
                };
                return Some((first_letter(e, line), Lines));
            }
            ['%'] if counted => {
                let lines = e.text.matches('\n').count() + 1;
                let line = line_off(e, 0, (n * lines).div_ceil(100) as i64 - 1).unwrap_or(0);
                return Some((first_letter(e, line), Lines));
            }
            ['%'] => (partner(e, at + e.text[at..le].find(['(', ')', '[', ']', '{', '}'])?)?, Inclusive),
            [p @ ('{' | '}')] => (paragraph(e, at, n, p == '}'), Exclusive),
            [f @ ('f' | 't' | 'F' | 'T'), c] => {
                self.find = Some((f, c));
                return find(e, at, f, c, n, false);
            }
            [again @ (';' | ',')] => {
                let (f, c) = self.find?;
                let f = if again == ',' { (f as u8 ^ 0x20) as char } else { f }; // the other way: F for f
                return find(e, at, f, c, n, true);
            }
            _ => return None,
        };
        // a word motion that runs onto a line's end stops on its last letter, and takes it
        if matches!(what, ['w' | 'W' | 'e' | 'E'])
            && to > at
            && to == e.line_end(to)
            && to > e.line_start(to)
            && !visual
        {
            return Some((e.left(to), Inclusive));
        }
        // with an operator a motion that cannot move still takes the letter it is on
        (to != at || (op.is_some() && kind == Inclusive)).then_some((to, kind))
    }
}

/// The key as vim reads it; None for the window's keys.
fn letter(key: KeyEvent) -> Option<char> {
    let held = |m| key.modifiers.contains(m);
    let (ctrl, alt) = (held(KeyModifiers::CONTROL), held(KeyModifiers::ALT));
    Some(match key.code {
        // Ctrl and Alt together are AltGr when what they give is no plain letter
        KeyCode::Char(c) if ctrl == alt && !(ctrl && c.is_ascii_alphanumeric()) => c,
        KeyCode::Left | KeyCode::Backspace => 'h',
        KeyCode::Right => 'l',
        KeyCode::Up => 'k',
        KeyCode::Down => 'j',
        KeyCode::Home => '0',
        KeyCode::End => '$',
        KeyCode::Delete => DEL,
        KeyCode::Tab => '\t',
        _ => return None,
    })
}

/// The command the keys make; None while it needs more.
fn parse(keys: &[char], visual: bool) -> Option<Cmd> {
    let (first, i) = count(keys, 0);
    let (op, i) = match keys[i..] {
        [] | ['g'] => return None,
        [c @ ('d' | 'c' | 'y' | '>' | '<'), ..] if !visual => (Some(c), i + 1),
        ['g', c @ ('~' | 'u' | 'U'), ..] if !visual => (Some(c), i + 2),
        _ => (None, i),
    };
    let (second, i) = if op.is_some() { count(keys, i) } else { (None, i) };
    let mut what = keys[i..].to_vec();
    let need = match what.first() {
        None => return None,
        Some(c) if Some(*c) == op => {
            what = vec!['_']; // dd, cc, yy, >>, g~~: whole lines
            1
        }
        Some('f' | 't' | 'F' | 'T' | 'g') => 2,
        Some('r') if op.is_none() => 2,
        Some('i' | 'a') if op.is_some() || visual => 2,
        _ => 1,
    };
    if what.len() < need {
        return None;
    }
    let count = (first.is_some() || second.is_some()).then(|| (first.unwrap_or(1) * second.unwrap_or(1)).min(MOST));
    Some(Cmd { count, op, what })
}

fn count(keys: &[char], mut i: usize) -> (Option<usize>, usize) {
    let mut n = None;
    while let Some(d) = keys.get(i).and_then(|c| c.to_digit(10)).filter(|d| *d > 0 || n.is_some()) {
        n = Some((n.unwrap_or(0) * 10 + d as usize).min(MOST));
        i += 1;
    }
    (n, i)
}

/// What `typing` into `start`, from `at`, made of it: found by what the two texts share at either end.
fn typed(start: &str, at: usize, now: &str) -> Typed {
    let same = |a: (char, char)| a.0 == a.1;
    let p: usize = start[..at].chars().zip(now.chars()).take_while(|&x| same(x)).map(|(c, _)| c.len_utf8()).sum();
    let tail = start[at..].chars().rev().zip(now[p..].chars().rev());
    let s: usize = tail.take_while(|&x| same(x)).map(|(c, _)| c.len_utf8()).sum();
    Typed {
        before: start[p..at].graphemes(true).count(),
        after: start[at..start.len() - s].graphemes(true).count(),
        text: now[p..now.len() - s].to_string(),
    }
}

/// The change of an insertion begun with no command: `i`.
fn typing() -> Change {
    Change { cmd: Cmd { what: vec!['i'], ..Cmd::default() }, ..Change::default() }
}

/// The start of the line `way` lines from `at`'s, as far as there are; None when there is none that way at all.
fn line_off(e: &Editor, at: usize, way: i64) -> Option<usize> {
    let mut ls = e.line_start(at);
    for i in 0..way.unsigned_abs() {
        let le = e.line_end(ls);
        let next = if way > 0 { (le < e.text.len()).then(|| le + 1) } else { (ls > 0).then(|| e.line_start(ls - 1)) };
        match next {
            Some(next) => ls = next,
            None if i == 0 => return None,
            None => break,
        }
    }
    Some(ls)
}

/// The cell `at` is in, on its line.
fn col(e: &Editor, at: usize) -> usize {
    e.text[e.line_start(at)..at].graphemes(true).map(cells).sum()
}

/// The letter at cell `col` of the line at `ls`, or when it is shorter its last letter (its end, with `past`).
fn at_col(e: &Editor, ls: usize, col: usize, past: bool) -> usize {
    let le = e.line_end(ls);
    let mut used = 0;
    for (i, g) in e.text[ls..le].grapheme_indices(true) {
        used += cells(g);
        if used > col {
            return ls + i;
        }
    }
    if past || le == ls { le } else { e.left(le) }
}

fn blanks(s: &str) -> usize {
    s.len() - s.trim_start_matches([' ', '\t']).len()
}

/// The first letter of the line at `ls` that is no blank, or its last letter when there is none.
fn first_letter(e: &Editor, ls: usize) -> usize {
    let le = e.line_end(ls);
    let at = ls + blanks(&e.text[ls..le]);
    if at == le && le > ls { e.left(le) } else { at }
}

fn in_indent(e: &Editor, at: usize) -> bool {
    e.text[e.line_start(at)..at].chars().all(|c| c == ' ' || c == '\t')
}

/// The letter at `at` for the word motions: 0 a blank or a line's end, 1 punctuation, 2 a word's letter; in a
/// big word all but blanks are one.
fn class(e: &Editor, at: usize, big: bool) -> u8 {
    match e.text[at..].chars().next() {
        None => 0,
        Some(c) if c.is_whitespace() => 0,
        _ if big => 1,
        Some(c) if c.is_alphanumeric() || c == '_' => 2,
        _ => 1,
    }
}

/// One letter on, as vim's `inc`: 0 within the line, 2 onto its end, 1 onto the next line; None at the text's end.
fn inc(e: &Editor, at: &mut usize) -> Option<u8> {
    match e.text[*at..].chars().next()? {
        '\n' => {
            *at += 1;
            Some(1)
        }
        _ => {
            *at = e.right(*at);
            Some(if *at == e.text.len() || e.text[*at..].starts_with('\n') { 2 } else { 0 })
        }
    }
}

/// One letter back; onto the line before lands on its end. False at the text's start.
fn dec(e: &Editor, at: &mut usize) -> bool {
    let back = *at > 0;
    *at = if back && e.text.as_bytes()[*at - 1] == b'\n' { *at - 1 } else { e.left(*at) };
    back
}

fn empty_line(e: &Editor, at: usize) -> bool {
    e.line_start(at) == at && e.line_end(at) == at
}

/// `w`: on `n` words; an empty line is one. With an operator the last word stops at its line's end, so that
/// `dw` leaves the line break. At the text's end it stays there.
fn word_on(e: &Editor, mut at: usize, n: usize, big: bool, op: bool) -> usize {
    for left in (0..n).rev() {
        let stop = op && left == 0;
        let ends = |at: &mut usize| inc(e, at).is_none_or(|i| i >= 1 && stop);
        let (was, last_line) = (class(e, at, big), e.line_end(at) == e.text.len());
        if inc(e, &mut at).is_none_or(|i| i >= 1 && (last_line || stop)) {
            return at;
        }
        // the rest of this word, then the blanks after it
        while was != 0 && class(e, at, big) == was {
            if ends(&mut at) {
                return at;
            }
        }
        while class(e, at, big) == 0 && !empty_line(e, at) {
            if ends(&mut at) {
                return at;
            }
        }
    }
    at
}

/// `b`: back `n` words.
fn word_back(e: &Editor, mut at: usize, n: usize, big: bool) -> usize {
    'words: for _ in 0..n {
        if !dec(e, &mut at) {
            return at;
        }
        while class(e, at, big) == 0 {
            if empty_line(e, at) {
                continue 'words;
            }
            if !dec(e, &mut at) {
                return at;
            }
        }
        let was = class(e, at, big);
        while class(e, at, big) == was {
            if !dec(e, &mut at) {
                return at;
            }
        }
        inc(e, &mut at);
    }
    at
}

/// `e`: to the end of the `n`th word on; with `stop` one already at a word's end counts that word (`cw`).
fn word_end(e: &Editor, mut at: usize, n: usize, big: bool, mut stop: bool) -> usize {
    for _ in 0..n {
        let was = class(e, at, big);
        if inc(e, &mut at).is_none() {
            return at;
        }
        if class(e, at, big) != was || was == 0 {
            if stop && was != 0 {
                dec(e, &mut at);
                stop = false;
                continue;
            }
            while class(e, at, big) == 0 {
                if inc(e, &mut at).is_none() {
                    return at;
                }
            }
        }
        let c = class(e, at, big);
        while class(e, at, big) == c {
            inc(e, &mut at);
        }
        dec(e, &mut at);
        stop = false;
    }
    at
}

/// `f`, `t`, `F` or `T` to the `n`th `c` on the line; for `;` and `,` (`again`) t and T pass a `c` right by the
/// cursor.
fn find(e: &Editor, at: usize, f: char, c: char, n: usize, again: bool) -> Option<(usize, Kind)> {
    let (ls, le) = (e.line_start(at), e.line_end(at));
    let mut hits = e.text[ls..le].match_indices(c).map(|(i, _)| ls + i);
    let till = f == 't' || f == 'T';
    if f == 'f' || f == 't' {
        let from = if till && again { e.right(at) } else { at };
        let hit = hits.filter(|h| *h > from).nth(n - 1)?;
        Some((if till { e.left(hit) } else { hit }, Kind::Inclusive))
    } else {
        let from = if till && again { e.left(at) } else { at };
        let hit = hits.by_ref().filter(|h| *h < from).nth_back(n - 1)?;
        Some((if till { e.right(hit) } else { hit }, Kind::Exclusive))
    }
}

/// `}` or `{`: the `n`th empty line on after a line with text, or the text's end or start.
fn paragraph(e: &Editor, at: usize, n: usize, down: bool) -> usize {
    let mut line = e.line_start(at);
    for _ in 0..n {
        let mut text = e.line_end(line) > line;
        loop {
            let Some(next) = line_off(e, line, if down { 1 } else { -1 }) else {
                return if down { e.text.len() } else { 0 };
            };
            line = next;
            let empty = e.line_end(line) == line;
            if empty && text {
                break;
            }
            text |= !empty;
        }
    }
    line
}

/// The bracket that closes or opens the one at `at`.
fn partner(e: &Editor, at: usize) -> Option<usize> {
    let c = e.text[at..].chars().next()?;
    let pair = ["()", "[]", "{}"].into_iter().find(|p| p.contains(c))?.as_bytes();
    let (open, close) = (pair[0] as char, pair[1] as char);
    let mut depth = 0;
    let mut closes = |ch: char| {
        depth += (ch == open) as i32 - (ch == close) as i32;
        depth == 0
    };
    if c == open {
        e.text[at..].char_indices().find(|&(_, ch)| closes(ch)).map(|(i, _)| at + i)
    } else {
        e.text[..=at].char_indices().rev().find(|&(_, ch)| closes(ch)).map(|(i, _)| i)
    }
}

/// The span of a text object at `at`: a word, a quoted text or a bracketed one; `around` takes its blanks, quotes
/// or brackets too.
fn object(e: &Editor, at: usize, around: bool, c: char, n: usize) -> Option<(usize, usize)> {
    match c {
        'w' | 'W' => Some(word_object(e, at, around, c == 'W', n)),
        '"' | '\'' => quoted(e, at, c, around),
        '(' | ')' | 'b' => block(e, at, '(', ')', n, around),
        '[' | ']' => block(e, at, '[', ']', n, around),
        '{' | '}' | 'B' => block(e, at, '{', '}', n, around),
        _ => None,
    }
}

/// `iw` takes `n` runs of one class on the line; `aw` a word and the blanks after it, or before it when there
/// are none after and they are no indent.
fn word_object(e: &Editor, at: usize, around: bool, big: bool, n: usize) -> (usize, usize) {
    let (ls, le) = (e.line_start(at), e.line_end(at));
    let kind = |x| class(e, x, big);
    let run_end = |mut x: usize| {
        let c = kind(x);
        while x < le && kind(x) == c {
            x = e.right(x);
        }
        x
    };
    let run_start = |mut x: usize| {
        let c = kind(x);
        while x > ls && kind(e.left(x)) == c {
            x = e.left(x);
        }
        x
    };
    let blank = kind(at) == 0;
    let (mut a, mut b) = (run_start(at), at);
    for _ in 0..n {
        if b >= le {
            break;
        }
        b = run_end(b);
        if around && b < le && (blank || kind(b) == 0) {
            b = run_end(b);
        }
    }
    if around && !blank && b > a && kind(e.left(b)) != 0 && a > ls && kind(e.left(a)) == 0 {
        let before = run_start(e.left(a));
        a = if before > ls { before } else { a };
    }
    (a, b)
}

/// The quoted text on the line around the cursor, or the first after it; `around` takes the quotes and the blanks
/// after them, or before them when there are none after.
fn quoted(e: &Editor, at: usize, q: char, around: bool) -> Option<(usize, usize)> {
    let (ls, le) = (e.line_start(at), e.line_end(at));
    let line = &e.text[ls..le];
    let escaped = |i: usize| line[..i].chars().rev().take_while(|&b| b == '\\').count() % 2 == 1;
    let quotes: Vec<usize> = line.match_indices(q).map(|(i, _)| i).filter(|&i| !escaped(i)).map(|i| ls + i).collect();
    let before = quotes.iter().filter(|&&x| x < at).count();
    let first = before - before % 2; // quotes pair up from the line's start
    let (open, close) = (*quotes.get(first)?, *quotes.get(first + 1)?);
    if !around {
        return Some((open + 1, close));
    }
    let end = close + 1 + blanks(&e.text[close + 1..le]);
    let start = if end > close + 1 { open } else { e.text[ls..open].trim_end_matches([' ', '\t']).len() + ls };
    Some((start, end))
}

/// The text between the `n`th bracket pair around the cursor, or the first pair after it on the line. Inside
/// brackets on lines of their own it is the lines between.
fn block(e: &Editor, at: usize, open: char, close: char, n: usize, around: bool) -> Option<(usize, usize)> {
    let (mut depth, mut left, mut start) = (0, n, None);
    for (i, c) in e.text[..e.right(at)].char_indices().rev() {
        if c == close && i != at {
            depth += 1;
        } else if c == open && depth > 0 {
            depth -= 1;
        } else if c == open {
            left -= 1;
            if left == 0 {
                start = Some(i);
                break;
            }
        }
    }
    let start = match start {
        Some(s) => s,
        None if n == 1 => at + e.text[at..e.line_end(at)].find(open)?,
        None => return None,
    };
    let end = partner(e, start)?;
    if around {
        return Some((start, end + 1));
    }
    let a = start + 1 + e.text[start + 1..].starts_with('\n') as usize;
    let ls = e.line_start(end);
    let b = if ls > a && e.text[ls..end].trim().is_empty() { ls } else { end };
    Some((a, b.max(a)))
}

/// A line moved right (`by` > 0) or left by `by` cells of indent, made of spaces; an empty line stays.
fn shifted(line: &str, by: isize) -> String {
    if line.is_empty() {
        return String::new();
    }
    let body = line.trim_start_matches([' ', '\t']);
    let indent: usize = line[..line.len() - body.len()].graphemes(true).map(cells).sum();
    " ".repeat(indent.saturating_add_signed(by)) + body
}

/// `~` swaps each letter's case, `u` makes it small, `U` capital.
fn recase(s: &str, op: char) -> String {
    let up = |c: char| op == 'U' || (op == '~' && c.is_lowercase());
    s.chars().map(|c| if up(c) { c.to_uppercase().collect::<String>() } else { c.to_lowercase().collect() }).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Keys as written in the tables: letters, and <esc> <cr> <bs> <del> <left> <up> <down> <home> <end>.
    fn keys(mut s: &str) -> Vec<KeyEvent> {
        let named = [
            ("<esc>", KeyCode::Esc),
            ("<cr>", KeyCode::Enter),
            ("<bs>", KeyCode::Backspace),
            ("<del>", KeyCode::Delete),
            ("<left>", KeyCode::Left),
            ("<up>", KeyCode::Up),
            ("<down>", KeyCode::Down),
            ("<home>", KeyCode::Home),
            ("<end>", KeyCode::End),
        ];
        let mut out = Vec::new();
        while let Some(c) = s.chars().next() {
            if let Some((name, code)) = named.iter().find(|(name, _)| s.starts_with(name)) {
                out.push(KeyEvent::from(*code));
                s = &s[name.len()..];
            } else {
                out.push(KeyEvent::from(KeyCode::Char(c)));
                s = &s[c.len_utf8()..];
            }
        }
        out
    }

    fn editor(text: &str, at: usize) -> Editor {
        let mut e = Editor::default();
        (e.text, e.at) = (text.to_string(), at);
        e
    }

    /// The text with `|` at the cursor, from `before` in normal mode after `keys`; the window does the keys vim
    /// leaves to it, as `prompt::edit` does.
    fn after(before: &str, keys_: &str) -> (String, Vim, Vec<bool>) {
        let mut e = editor(&before.replace('|', ""), before.find('|').unwrap());
        let mut vim = Vim { mode: Mode::Normal, ..Vim::default() };
        let mut took = Vec::new();
        for key in keys(keys_) {
            took.push(vim.key(&mut e, key));
            if !took[took.len() - 1] {
                match key.code {
                    KeyCode::Char(c) => e.insert(c.encode_utf8(&mut [0; 4])),
                    KeyCode::Enter => e.insert("\n"),
                    KeyCode::Backspace => e.delete_to(e.left(e.at)),
                    KeyCode::Left => e.go(e.left(e.at), false),
                    _ => {}
                }
            }
        }
        let mut shown = e.text.clone();
        shown.insert(e.at, '|');
        (shown, vim, took)
    }

    /// Each row: the text with `|` at the cursor, the keys, and the text after them, back in normal mode.
    fn check(rows: &[(&str, &str, &str)]) {
        let wrong: Vec<String> = rows
            .iter()
            .filter_map(|(before, keys, want)| {
                let (got, vim, _) = after(before, keys);
                let got = if vim.mode == Mode::Normal { got } else { format!("{got} {}", vim.mode()) };
                (got != *want).then(|| format!("{before:?} {keys}: {got:?}, not {want:?}"))
            })
            .collect();
        assert!(wrong.is_empty(), "\n{}", wrong.join("\n"));
    }

    #[test]
    fn left_right_up_and_down() {
        check(&[
            ("ab|cd", "h", "a|bcd"),
            ("ab|cd", "5h", "|abcd"),
            ("ab|cd", "9l", "abc|d"),
            ("ab|cd", " ", "abc|d"),
            ("ab|cd", "<bs><left>", "|abcd"),
            ("ab|c\ndef", " ", "ab|c\ndef"),
            ("abcd\nef|", "<up>", "a|bcd\nef"),
            ("ab|cd\nef\nghij", "jj", "abcd\nef\ngh|ij"),
            ("abcd\nef\nghi|j", "5k", "abc|d\nef\nghij"),
            ("ab|cd\n\nghij", "jj", "abcd\n\ngh|ij"),
            ("abc|d\nx\nabcdef", "$jj", "abcd\nx\nabcde|f"),
            ("a界|b\nabcdef", "j", "a界b\nabc|def"),
            ("|", "lh", "|"),
        ]);
    }

    #[test]
    fn word_motions() {
        check(&[
            ("|foo bar baz", "2w", "foo bar |baz"),
            ("|foo bar baz", "9w", "foo bar ba|z"),
            ("|foo.bar baz", "w", "foo|.bar baz"),
            ("|foo.bar baz", "W", "foo.bar |baz"),
            ("foo b|ar\n\nbaz", "w", "foo bar\n|\nbaz"),
            ("foo |bar\n  baz", "w", "foo bar\n  |baz"),
            ("fo|o bar", "e", "foo ba|r"),
            ("fo|o\n\n bar", "e", "foo\n\n ba|r"),
            ("|foo.bar", "E", "foo.ba|r"),
            ("foo\n\n|bar", "b", "foo\n|\nbar"),
            ("foo.bar b|az", "2b", "foo.|bar baz"),
            ("x y\n|z", "b", "x |y\nz"),
            ("é|tat ok", "w", "état |ok"),
            ("|e\u{301}te ok", "w", "e\u{301}te |ok"),
        ]);
    }

    #[test]
    fn line_motions() {
        check(&[
            ("  ab|c  ", "0", "|  abc  "),
            ("  ab|c  ", "^", "  |abc  "),
            ("  ab|c  ", "$", "  abc | "),
            ("  a|bc\nde\nf", "2$", "  abc\nd|e\nf"),
            ("ab|c", "<home>", "|abc"),
            ("|abc", "<end>", "ab|c"),
            ("ab\n  c|d\nef", "gg", "|ab\n  cd\nef"),
            ("ab|\n  cd\n  ef", "G", "ab\n  cd\n  |ef"),
            ("ab\n  cd\n|ef", "2G", "ab\n  |cd\nef"),
            ("a|b\ncd\nef\ngh", "50%", "ab\n|cd\nef\ngh"),
            ("|a\nb\n\nc\n\nd", "}", "a\nb\n|\nc\n\nd"),
            ("|a\nb\n\nc\n\nd", "2}", "a\nb\n\nc\n|\nd"),
            ("a\n\nb\nc|", "{", "a\n|\nb\nc"),
        ]);
    }

    #[test]
    fn find_and_its_repeats() {
        check(&[
            ("|a,b,c,d", "2f,", "a,b|,c,d"),
            ("|a,b,c,d", "9f,", "|a,b,c,d"),
            ("a,b,c,|d", "2F,", "a,b|,c,d"),
            ("a|,b,c,d", "t,", "a,|b,c,d"),
            ("|a,b,c,d", "f,;,", "a|,b,c,d"),
            ("|a,b,c,d", "t,;", "a,|b,c,d"),
            ("a,b,c,|d", "T,;", "a,b,|c,d"),
            ("|a,b,c,d", "f,2;", "a,b,c|,d"),
            ("|a界b界c", "f界;", "a界b|界c"),
            ("|abc", "f<left>l", "a|bc"),
        ]);
    }

    #[test]
    fn percent_goes_to_the_partner_bracket() {
        check(&[
            ("|(a [b] c)", "%", "(a [b] c|)"),
            ("(a [b] c|)", "%", "|(a [b] c)"),
            ("x |y (a) b", "%", "x y (a|) b"),
            ("|{\n  a\n}", "%", "{\n  a\n|}"),
            ("|((a)", "%", "|((a)"),
        ]);
    }

    #[test]
    fn insert_commands_and_their_counts() {
        check(&[
            ("abc |def", "ix<esc>", "abc |xdef"),
            ("abc |def", "ax<esc>", "abc d|xef"),
            ("  abc |def", "Ix<esc>", "  |xabc def"),
            ("abc |def", "Ax<esc>", "abc def|x"),
            ("abc |def\nghi", "ox<esc>", "abc def\n|x\nghi"),
            ("abc\n|def", "Ox<esc>", "abc\n|x\ndef"),
            ("|", "ox<esc>", "\n|x"),
            ("abc |def", "3ix<esc>", "abc xx|xdef"),
            ("abc |def", "2ox<esc>", "abc def\nx\n|x"),
            ("abc |def", "3Ox<esc>", "x\nx\n|x\nabc def"),
            ("abc |def", "i<esc>", "abc| def"),
            ("abc |def", "ixy<bs>z<esc>", "abc x|zdef"),
            ("abc\n|def", "i<bs>x<esc>", "abc|xdef"),
        ]);
    }

    #[test]
    fn delete() {
        check(&[
            ("|foo\nbar\nbaz", "d2w", "|baz"),
            ("x |foo\nbar\nbaz", "d2w", "x| \nbaz"),
            ("  |foo\nbar\n", "d2w", "|"),
            ("x |foo\n\nbaz", "d2w", "x| \nbaz"),
            ("foo |bar baz", "dw", "foo |baz"),
            ("foo |bar\nbaz", "dw", "foo| \nbaz"),
            ("foo |\nbar", "dw", "fo|o\nbar"),
            ("|foo bar\n  baz", "d3w", "|"),
            ("foo |bar baz", "db", "|bar baz"),
            ("foo |bar\nbaz\nqux", "2D", "foo| \nqux"),
            ("ab|c", "5X", "|c"),
            ("abc\n|def\nghi", "2dd", "|abc"),
            ("abc\ndef\n|ghi", "2dd", "abc\ndef\n|ghi"),
            ("a\n  b|c\nd", "dk", "|d"),
            ("ab|c def", "dte", "ab|ef"),
            ("abc d|ef", "dFb", "a|ef"),
            ("a(b|c)d", "d%", "a|)d"),
            ("ab\ncd\ne|f", "dgg", "|"),
            ("abc |def", "<del>", "abc |ef"),
            ("|abcdef", "12<del>x", "|bcdef"),
            ("a👩‍👩‍👧|é b", "x", "a👩‍👩‍👧| b"),
            ("|abc", "99999999999999x", "|"),
        ]);
    }

    #[test]
    fn change() {
        check(&[
            ("foo |bar baz", "cwX<esc>", "foo |X baz"),
            ("foo ba|r baz", "cwX<esc>", "foo ba|X baz"),
            ("foo |  bar", "cwX<esc>", "foo |Xbar"),
            ("foo |bar baz", "c2wX<esc>", "foo |X"),
            ("foo |bar\nbaz", "c3wX<esc>", "foo |X"),
            ("  foo |bar\nbaz", "ccX<esc>", "|X\nbaz"),
            ("fo|o", "3sX<esc>", "fo|X"),
            ("|", "sX<esc>", "|X"),
            ("a\n|b\nc", "cjX<esc>", "a\n|X"),
            ("foo |bar", "c$<esc>", "foo| "),
            ("foo\n|\nbar", "cwX<esc>", "foo\n|X\nbar"),
        ]);
    }

    #[test]
    fn yank_and_put() {
        check(&[
            ("abc |def", "ylp", "abc d|def"),
            ("abc |def", "yl3p", "abc ddd|def"),
            ("abc |def\nx", "yyp", "abc def\n|abc def\nx"),
            ("abc |def\nx", "yyP", "|abc def\nabc def\nx"),
            ("abc\nde|f", "yy2p", "abc\ndef\n|def\ndef"),
            ("ab|c\nd", "vjyp", "abc|c\nd\nd"),
            ("abc |def", "xp", "abc e|df"),
            ("a|b\ncd", "ddp", "cd\n|ab"),
            ("|", "yyp", "\n|"),
            ("|", "p", "|"),
            ("a\nb|c\nd", "ygg", "|a\nbc\nd"),
            ("  abc\n  d|ef\nghi", "yk", "  a|bc\n  def\nghi"),
            ("foo |bar baz", "yiwP", "foo ba|rbar baz"),
        ]);
    }

    #[test]
    fn text_objects() {
        check(&[
            ("foo b|ar baz", "diw", "foo | baz"),
            ("foo b|ar baz", "daw", "foo |baz"),
            ("foo b|ar", "daw", "fo|o"),
            ("foo b|ar baz", "d2aw", "fo|o"),
            ("foo  |  bar", "diw", "foo|bar"),
            ("foo  |  bar", "daw", "fo|o"),
            ("x.y|.z q", "diW", "| q"),
            ("foo b|ar baz", "d3iw", "foo| "),
            ("  f|oo", "daw", " | "),
            ("say \"he|llo\" now", "di\"", "say \"|\" now"),
            ("say \"he|llo\" now", "da\"", "say |now"),
            ("say \"hello\" |now", "di\"", "say \"hello\" |now"),
            ("|say \"hi\" x", "di\"", "say \"|\" x"),
            ("a \"b\\\"c|\" d", "di\"", "a \"|\" d"),
            ("\"a\" |\"b\"", "di\"", "\"a\" \"|\""),
            ("f(a, |b) c", "di(", "f(|) c"),
            ("f(a, |b) c", "dab", "f| c"),
            ("f(a, (b|)) c", "d2i(", "f(|) c"),
            ("|f(a) b", "di(", "f(|) b"),
            ("[1, |2]", "da]", "|"),
            ("x{ |y }", "diB", "x{|}"),
            ("{\n  a|b\n}", "di{", "{\n|}"),
            ("{\n  a|b\n}", "da}", "|"),
            ("{\n  a|b\n  }", "di{", "{\n  |}"),
            ("f(|)", "di(", "f(|)"),
            ("a (b) |c", "di)", "a (b) |c"),
            ("say \"he|llo\"", "ci\"X<esc>", "say \"|X\""),
        ]);
    }

    #[test]
    fn shift_case_join_and_replace() {
        check(&[
            ("ab|c\ndef", ">>", "  |abc\ndef"),
            ("  ab|c\ndef", "<<", "|abc\ndef"),
            (" |abc", "<<", "|abc"),
            ("ab|c\ndef\nghi", "9>>", "  |abc\n  def\n  ghi"),
            ("ab|c", "3>>", "ab|c"),
            ("ab|c\n\ndef", ">2j", "  |abc\n\n  def"),
            ("a|bCd", "3~", "aBc|D"),
            ("a|bCd", "9~", "aBc|D"),
            ("foo |bar", "g~iw", "foo |BAR"),
            ("Foo |BAR", "guiw", "Foo |bar"),
            ("foo |bar\nx", "gUU", "|FOO BAR\nx"),
            ("ab|cd", "2rx", "abx|x"),
            ("ab|cd", "5rx", "ab|cd"),
            ("a|b", "r界", "a|界"),
            ("ab|c\ndef", "J", "abc| def"),
            ("|abc \ndef", "J", "abc |def"),
            ("a|bc\n)def", "J", "abc|)def"),
            ("|\nabc", "J", "|abc"),
            ("a|\nb\nc\nd", "9J", "a b c| d"),
            ("abc\n|def", "J", "abc\n|def"),
        ]);
    }

    #[test]
    fn undo_and_redo_take_back_one_command_at_a_time() {
        check(&[
            ("abc |def", "xxxuu", "abc |ef"),
            ("abc |def", "x2u", "abc |def"),
            ("abc |def", "Axyz<esc>u", "abc de|f"),
            ("abc |def\nghi", "oxyz<esc>u", "abc |def\nghi"),
            ("abc |def", "cwX<esc>u", "abc |def"),
            ("  abc |def\nghi", "ddu", "  |abc def\nghi"),
            ("abc |def", "vlldu", "abc |def"),
            ("abc |def", "ixx yy<esc>u", "abc |def"),
        ]);
    }

    #[test]
    fn dot_repeats_the_last_change() {
        check(&[
            ("|a b c d e", "dw.", "|c d e"),
            ("|a b c d e", "dw2.", "|d e"),
            ("|a b c d e", "2dw.", "|e"),
            ("|abcdef", "x..", "|def"),
            ("|foo bar baz", "cwX<esc>w.", "X |X baz"),
            ("|foo bar baz", "ciwX<esc>w.", "X |X baz"),
            ("|abc", "ix<esc>.", "|xxabc"),
            ("|abc\ndef", "Ax<esc>j.", "abcx\ndef|x"),
            ("|abc\ndef", "ox<esc>.", "abc\nx\n|x\ndef"),
            ("|abc", "2ix<esc>3.", "xxx|xxabc"),
            ("|abcdef", "rxl.", "x|xcdef"),
            ("|a\nb\nc\nd", "J.", "a b| c\nd"),
            ("|ab\ncd", ">>j.", "  ab\n  |cd"),
            ("|abc def ghi", "vld.", "|def ghi"),
            ("|abc\ndef\nghi\njkl", "Vjd.", "|"),
            ("|abc def ghi", "vlcX<esc>w.", "Xc |Xf ghi"),
            ("|abc def ghi", "vlU.", "|ABc def ghi"),
            ("|abc def", "yw.", "|abc def"),
            ("|abc\ndef", "ddu.", "|def"),
            ("|ab\ncd", "a<cr><esc>.", "a\nb\n|\ncd"),
            ("|abc", "ixy<bs><esc>.", "|xxabc"),
            ("abc |def", "ix<left>y<esc>.", "abc |yyxdef"),
        ]);
    }

    #[test]
    fn visual_modes() {
        check(&[
            ("abc |def ghi", "vlld", "abc | ghi"),
            ("abc |def ghi", "vhhd", "ab|ef ghi"),
            ("abc |def\nghi", "vjd", "abc| "),
            ("abc |def\nghi", "v$d", "abc |ghi"),
            ("abc |def\nghi", "Vd", "|ghi"),
            ("abc |def\nghi\njkl", "Vjd", "|jkl"),
            ("abc |def", "vllcX<esc>", "abc |X"),
            ("abc |def\nghi", "VcX<esc>", "|X\nghi"),
            ("abc |def", "vll~", "abc |DEF"),
            ("abc |DEF", "vllu", "abc |def"),
            ("abc |def\nghi", "Vjrx", "|xxxxxxx\nxxx"),
            ("ab|c\nd\ne", "vjJ", "abc| d\ne"),
            ("ab|c\nd", "Vj2>", "    |abc\n    d"),
            ("abc |def ghi", "vllolld", "abc de| ghi"),
            ("abc |def\nghi", "vVd", "|ghi"),
            ("abc |def\nghi", "Vvd", "abc |ef\nghi"),
            ("abc |def ghi", "vawd", "abc |ghi"),
            ("abc |def ghi", "viwiwiwd", "abc| "),
            ("f((a |b)) c", "vi(i(d", "f(|) c"),
            ("x \"a |b\" y", "va\"d", "x |y"),
            ("abc |def ghi", "Viwd", "abc | ghi"),
            ("abc |def ghi", "ywwvep", "abc def def| "),
            ("abc |def\nx", "yywvep", "abc def\n\n|abc def\n"),
            ("abc |def\nx\ny", "ylVjp", "|d\ny"),
            ("abc\n|def", "vk$d", "abc|ef"),
            ("abc |def", "vlll<esc>", "abc de|f"),
            ("abc |def", "3vd", "abc| "),
            ("abc |def\nghi\njk", "2Vd", "|jk"),
        ]);
    }

    #[test]
    fn the_window_gets_history_enter_and_esc_with_nothing_pending() {
        // (text, keys, what vim.key said to each key)
        for (before, keys, took) in [
            ("ab|c\ndef", "k", vec![false]),
            ("ab|c\ndef", "<up>", vec![false]),
            ("abc\nd|ef", "j", vec![false]),
            ("|", "<down>", vec![false]),
            ("ab|c\ndef", "3<up>", vec![true, false]),
            ("ab|c\ndef", "j", vec![true]),
            ("ab|c\ndef", "dk", vec![true, true]),
            ("ab|c\ndef", "vk", vec![true, true]),
            ("ab|c", "d<cr>", vec![true, false]),
            ("ab|c", "<esc>", vec![false]),
            ("ab|c", "d<esc>x", vec![true, true, true]),
            ("ab|c", "i<esc><esc>", vec![true, true, false]),
            ("ab|c", "ix", vec![true, false]),
        ] {
            let (_, _, got) = after(before, keys);
            assert_eq!(got, took, "{before:?} {keys}");
        }
        let (shown, ..) = after("ab|c", "d<esc>x");
        assert_eq!(shown, "a|b", "Esc drops the pending d");
        let ctrl_c = KeyEvent::new(KeyCode::Char('c'), KeyModifiers::CONTROL);
        let mut vim = Vim { mode: Mode::Normal, ..Vim::default() };
        assert!(!vim.key(&mut Editor::default(), ctrl_c));
    }

    #[test]
    fn the_modes_have_their_words_and_only_insert_types() {
        let mut e = editor("abc", 0);
        let mut vim = Vim::default();
        let mut seen = vec![(vim.mode(), vim.types())];
        for key in keys("<esc>vV<esc>") {
            vim.key(&mut e, key);
            seen.push((vim.mode(), vim.types()));
        }
        vim.start_typing();
        seen.push((vim.mode(), vim.types()));
        let words =
            ["-- INSERT --", "-- NORMAL --", "-- VISUAL --", "-- VISUAL LINE --", "-- NORMAL --", "-- INSERT --"];
        assert_eq!(seen, words.map(|w| (w, w == "-- INSERT --")));
    }

    #[test]
    fn a_visual_mode_is_drawn_as_held_and_the_cursor_stays_on_a_letter() {
        let mut e = editor("abc\ndef", 3);
        let mut vim = Vim::default();
        vim.escape(&mut e);
        assert_eq!(e.at, 2, "Esc leaves insert one letter back");
        for key in keys("vj") {
            vim.key(&mut e, key);
        }
        assert_eq!(e.held, Some((2, 7)));
        vim.key(&mut e, KeyEvent::from(KeyCode::Esc));
        for key in keys("A<esc>$") {
            vim.key(&mut e, key);
        }
        assert_eq!((e.held, e.at), (None, 6));
    }
}
