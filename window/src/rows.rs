//! What the agent does, as rows: the same rows in the same style whether they come one by one or with a reopened
//! session.
//!
//! A step has one shape from its first moment: a head line that says what it acts on, and under it what came of it,
//! in as few lines as say something. Look-ups (reads, searches, listings) that follow one another share one row, which
//! counts them as they come, so a hundred of them take the room of one and nothing folds away later.

use crate::contract::Step as Event;
use crate::diff::{self, Line as DiffLine};
use crate::md::Md;
use crate::style::{Run, printed};
use crate::transcript::{Part, Row, Transcript};
use serde_json::Value;
use std::collections::{HashMap, HashSet};

const BULLET: &str = "● ";
const UNDER: &str = "  ⎿  ";
const UNDER_MORE: &str = "     ";
/// Lines of a result in view, folded and opened.
const FEW: usize = 3;
const MANY: usize = 400;
const FEW_DIFF: usize = 12;
/// The most of a running command's output a row keeps: its end.
const LIVE_KEPT: usize = 8192;
const HEAD_CHARS: usize = 160;
/// How Claude Code's note to its model starts when a sub-agent runs beside the turn.
const LAUNCHED: &str = "Async agent launched";

#[derive(Clone, Copy, PartialEq)]
enum State {
    Running,
    Done,
    Failed,
    Stopped,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Kind {
    Read,
    Search,
    List,
    /// The agent looking up its own tools: nothing the user asked for.
    Tools,
    Other,
}

struct Step {
    id: Option<String>,
    kind: Kind,
    tool: String,
    about: String,
    input: Value,
    state: State,
    output: String,
    diff: Vec<DiffLine>,
    summary: Option<String>,
}

enum Item {
    Steps(Vec<Step>),
    Thinking(String),
}

/// A text whose pieces are still coming.
struct Open {
    kind: String,
    id: Option<String>,
    row: u64,
}

/// One conversation: what came in it, and the rows that show it.
#[derive(Default)]
pub struct Painter {
    pub view: Transcript,
    pub cwd: String,
    pub expanded: bool,
    opened: HashSet<u64>, // the rows the user opened by themselves
    next: u64,
    items: HashMap<u64, Item>,
    by_id: HashMap<String, u64>, // the row of each item id of the agent's
    looking: Option<u64>,        // the row the next look-up joins
    texts: Vec<Open>,
    last_child: HashMap<u64, u64>, // the last row under a step: the next one goes after it
}

fn plural(n: usize, word: &str) -> String {
    format!("{n} {word}{}", if n == 1 { "" } else { "s" })
}

fn one_line(text: &str, most: usize) -> String {
    let text = text.split_whitespace().collect::<Vec<_>>().join(" ");
    match text.char_indices().nth(most) {
        Some((at, _)) => format!("{}…", &text[..at]),
        None => text,
    }
}

/// A path as seen from the working folder when it is inside it.
pub fn short_path(path: &str, cwd: &str) -> String {
    let plain = |s: &str| s.replace('\\', "/").trim_end_matches('/').to_string();
    let (full, home) = (plain(path), plain(cwd));
    let inside = !home.is_empty()
        && full.len() > home.len()
        && full.as_bytes()[home.len()] == b'/'
        && full.is_char_boundary(home.len())
        && (full[..home.len()] == home
            || (home.as_bytes().get(1) == Some(&b':') && full[..home.len()].eq_ignore_ascii_case(&home)));
    if inside { full[home.len() + 1..].to_string() } else { path.to_string() }
}

/// A tool's name as it is shown: `read_file` is "Read file", an MCP server's tool "server: tool".
fn tool_title(name: &str) -> String {
    let mcp = name.strip_prefix("mcp__").and_then(|n| n.split_once("__")).or_else(|| name.split_once('.'));
    if let Some((server, tool)) = mcp {
        return format!("{server}: {tool}");
    }
    if name.contains('_') && name.chars().all(|c| c.is_ascii_lowercase() || c == '_') {
        let words = name.replace('_', " ");
        return words[..1].to_uppercase() + &words[1..];
    }
    name.to_string()
}

fn kind_of(tool: &str) -> Kind {
    match tool {
        "Read" | "read_file" | "view_file" => Kind::Read,
        "Grep" | "Glob" | "grep_search" | "find_by_name" => Kind::Search,
        "list_dir" | "LS" => Kind::List,
        "ToolSearch" => Kind::Tools,
        _ => Kind::Other,
    }
}

/// The few words that say what a step acts on.
fn about(kind: Kind, input: &Value, cwd: &str) -> String {
    let Value::Object(given) = input else {
        return one_line(input.as_str().unwrap_or_default(), HEAD_CHARS);
    };
    let word = |key: &str| given.get(key).and_then(Value::as_str).map(str::trim).filter(|s| !s.is_empty());
    let path = || {
        let keys =
            ["file_path", "notebook_path", "path", "AbsolutePath", "DirectoryPath", "SearchPath", "SearchDirectory"];
        keys.iter().find_map(|k| word(k)).map(|p| short_path(p, cwd))
    };
    if kind == Kind::Search {
        // what was searched for comes first: the folder alone says nothing
        let sought = ["pattern", "query", "Query", "Pattern"].iter().find_map(|k| word(k)).unwrap_or("files");
        let place = path().or_else(|| word("glob").map(String::from)).filter(|p| p != cwd);
        return one_line(&place.map_or(sought.to_string(), |p| format!("{sought} in {p}")), HEAD_CHARS);
    }
    if let Some(questions) = given.get("questions").and_then(Value::as_array) {
        let names = questions.iter().filter_map(|q| q.get("header").or(q.get("question"))?.as_str());
        return one_line(&names.collect::<Vec<_>>().join(", "), HEAD_CHARS);
    }
    let said = ["command", "CommandLine"].iter().find_map(|k| word(k)).map(String::from);
    let said = said.or_else(path).or_else(|| {
        let keys = ["url", "query", "description", "prompt", "skill", "name"];
        keys.iter().find_map(|k| word(k)).or_else(|| given.values().find_map(Value::as_str)).map(String::from)
    });
    one_line(&said.unwrap_or_default(), HEAD_CHARS)
}

/// Whether a line of output says something by itself: not blank, not a lone number, bracket or rule.
fn says(line: &str) -> bool {
    line.chars().filter(|c| c.is_alphabetic()).count() >= 2
}

impl Step {
    fn new(event: &Event, cwd: &str) -> Step {
        let command = event.kind.starts_with("command");
        let tool = event.tool.clone().unwrap_or_else(|| if command { "Shell" } else { "Tool" }.into());
        let kind = if command { Kind::Other } else { kind_of(&tool) };
        let said = match event.text.as_deref().filter(|t| command && !t.is_empty()) {
            Some(text) => one_line(text, HEAD_CHARS),
            None => about(kind, &event.input, cwd),
        };
        let (state, output) = (State::Running, String::new());
        let (id, input) = (event.item_id.clone(), event.input.clone());
        Step { id, kind, tool, about: said, input, state, output, diff: Vec::new(), summary: None }
    }

    fn finish(&mut self, event: &Event) {
        let status = event.status.as_deref().unwrap_or_default().to_lowercase();
        let failed =
            matches!(status.as_str(), "error" | "failed" | "declined") || event.exit_code.is_some_and(|c| c != 0);
        self.state = if failed { State::Failed } else { State::Done };
        self.output = printed(event.output.as_deref().unwrap_or_default());
        if self.output.starts_with(LAUNCHED) {
            self.summary = Some("Working in the background".into()); // the rest is a note to the model
        } else if status == "declined" {
            self.summary = Some("Refused: it was not run".into());
        } else if self.output.trim().is_empty() {
            self.summary = event.exit_code.filter(|c| *c != 0).map(|c| format!("Exit code {c}"));
        }
    }

    fn edited(&mut self, event: &Event, cwd: &str) {
        if let Some(path) = &event.path {
            self.about = short_path(path, cwd);
        }
        let text = event.text.as_deref().unwrap_or_default();
        self.diff = diff::of_edit(&self.input, text).unwrap_or_default();
        let count = |sign| self.diff.iter().filter(|l| l.sign == sign).count();
        let (adds, dels) = (count('+'), count('-'));
        let word = text.trim().to_lowercase();
        self.tool = match word.as_str() {
            "add" | "create" | "created" => "Create",
            "delete" | "remove" | "deleted" => "Delete",
            _ if self.input.get("content").is_some() && dels == 0 => "Write",
            _ => "Update",
        }
        .into();
        let status = event.status.as_deref().unwrap_or_default().to_lowercase();
        if matches!(status.as_str(), "error" | "failed" | "declined") {
            self.state = State::Failed;
            self.summary = Some(match status.as_str() {
                "declined" => "Refused: nothing was changed".into(),
                _ if text.is_empty() => "The edit failed".into(),
                _ => one_line(text, HEAD_CHARS),
            });
            return;
        }
        self.state = State::Done;
        self.summary = Some(match (adds, dels) {
            (0, 0) => "Done".into(),
            (a, 0) => format!("Added {}", plural(a, "line")),
            (0, d) => format!("Removed {}", plural(d, "line")),
            (a, d) => format!("Added {}, removed {}", plural(a, "line"), plural(d, "line")),
        });
    }

    fn colour(&self) -> &'static str {
        match self.state {
            State::Done => "SUCCESS",
            State::Failed => "ERROR",
            State::Running | State::Stopped => "DIM",
        }
    }

    /// What is said under the head line, and how many lines more there are.
    fn result(&self, expanded: bool) -> (Vec<String>, usize) {
        let most = if expanded { MANY } else { FEW };
        // output still coming is raw; `finish` made what came at the end printable once
        let so_far = matches!(self.state, State::Running | State::Stopped).then(|| printed(&self.output));
        if let Some(so_far) = so_far.filter(|s| !s.trim().is_empty()) {
            let mut shown: Vec<String> =
                so_far.lines().rev().filter(|l| !l.trim().is_empty()).take(most).map(String::from).collect();
            shown.reverse();
            shown.extend(self.summary.clone()); // why it was stopped
            return (shown, 0);
        }
        let lines: Vec<&str> = self.output.lines().collect();
        if let Some(summary) = &self.summary {
            return (vec![summary.clone()], 0);
        }
        if self.state == State::Running {
            return (vec!["Running…".into()], 0);
        }
        if self.output.trim().is_empty() {
            return (vec!["No output".into()], 0);
        }
        if !expanded && self.state == State::Done {
            let full = lines.iter().filter(|l| !l.trim().is_empty()).count();
            match self.kind {
                Kind::Read => return (vec![plural(lines.len(), "line")], 0),
                Kind::Search if full > 1 => return (vec![plural(full, "result")], 0),
                Kind::List => return (vec![plural(full, "entry").replace("entrys", "entries")], 0),
                _ => {}
            }
        }
        if expanded {
            let shown = lines.iter().take(most).map(|l| l.to_string()).collect();
            return (shown, lines.len().saturating_sub(most));
        }
        // from the first line that says something; a result with none is told by its size
        match lines.iter().position(|l| says(l)) {
            Some(at) => {
                let shown: Vec<String> =
                    lines[at..].iter().filter(|l| !l.trim().is_empty()).take(most).map(|l| l.to_string()).collect();
                let hidden = lines.iter().filter(|l| !l.trim().is_empty()).count() - shown.len();
                (shown, hidden)
            }
            None if lines.len() == 1 => (vec![lines[0].trim().to_string()], 0),
            None => (vec![format!("{} of output", plural(lines.len(), "line"))], 0),
        }
    }

    fn parts(&self, expanded: bool) -> Vec<Part> {
        let mut head: Vec<Run> = vec![(BULLET.into(), self.colour()), (tool_title(&self.tool), "TEXT b")];
        if !self.about.is_empty() {
            head.push((format!("({})", self.about), "TEXT"));
        }
        let (shown, hidden) = self.result(expanded);
        let colour = if self.state == State::Failed { "ERROR" } else { "DIM" };
        let mut under: Vec<Vec<Run>> = shown
            .into_iter()
            .enumerate()
            .map(|(n, line)| vec![(if n == 0 { UNDER } else { UNDER_MORE }.into(), "DIM"), (line, colour)])
            .collect();
        if hidden > 0 {
            let hint = if expanded { "" } else { " (ctrl+o to expand)" };
            under.push(vec![(format!("{UNDER_MORE}… +{}{hint}", plural(hidden, "line")), "DIM")]);
        }
        let mut parts = vec![
            Part::Text { lines: vec![head], hang: 2, wrap: expanded },
            Part::Text { lines: under, hang: 5, wrap: expanded },
        ];
        if !self.diff.is_empty() {
            let most = if expanded { MANY } else { FEW_DIFF };
            parts.push(Part::diff(self.diff.iter().take(most).cloned().collect(), &self.about));
            if self.diff.len() > most {
                let more = format!("{UNDER_MORE}… +{} (ctrl+o to expand)", plural(self.diff.len() - most, "line"));
                parts.push(Part::Text { lines: vec![vec![(more, "DIM")]], hang: 5, wrap: false });
            }
        }
        parts
    }
}

/// The row of some look-ups in one: what was looked at, counted, and the newest of them under it.
fn looked(steps: &[Step]) -> Vec<Part> {
    let count = |kind| steps.iter().filter(|s| s.kind == kind).count();
    let mut files: Vec<&str> = steps.iter().filter(|s| s.kind == Kind::Read).map(|s| s.about.as_str()).collect();
    files.sort_unstable();
    files.dedup(); // a file read in pieces is one file
    let words: Vec<String> = [
        (files.len(), "Read", "file"),
        (count(Kind::Search), "Searched for", "pattern"),
        (count(Kind::List), "Listed", "folder"),
        (count(Kind::Tools), "Looked up", "tool"),
    ]
    .iter()
    .filter(|(n, ..)| *n > 0)
    .enumerate()
    .map(|(at, (n, verb, word))| {
        let verb = if at == 0 { verb.to_string() } else { verb.to_lowercase() };
        format!("{verb} {}", plural(*n, word))
    })
    .collect();
    let failed = steps.iter().filter(|s| s.state == State::Failed).count();
    let running = steps.iter().any(|s| s.state == State::Running);
    let colour = if running { "DIM" } else { "SUCCESS" };
    let mut head = vec![(BULLET.to_string(), colour), (words.join(", "), "TEXT")];
    if failed > 0 {
        head.push((format!(" · {failed} failed"), "ERROR"));
    }
    let newest = steps.last().map(|s| s.about.clone()).unwrap_or_default();
    let under = vec![(UNDER.to_string(), "DIM"), (newest, "DIM"), (" (ctrl+o to expand)".into(), "DIM")];
    vec![Part::Text { lines: vec![head, under], hang: 5, wrap: false }]
}

impl Painter {
    pub fn new(cwd: &str, expanded: bool) -> Painter {
        Painter { cwd: cwd.into(), expanded, ..Default::default() }
    }

    fn id(&mut self) -> u64 {
        self.next += 1;
        self.next
    }

    /// Puts a row under its parent step when it has one, else at the end.
    fn place(&mut self, mut row: Row, parent: Option<&str>) {
        let id = row.id;
        match parent.and_then(|p| self.by_id.get(p)).copied() {
            Some(parent) => {
                let after = self.last_child.insert(parent, id).unwrap_or(parent);
                (row.top, row.indent) = (0, 2);
                self.view.put_after(after, row);
            }
            None => self.view.put(row),
        }
    }

    pub fn row(&mut self, parts: Vec<Part>) {
        self.looking = None;
        let id = self.id();
        self.view.put(Row::new(id, parts));
    }

    pub fn user(&mut self, text: &str) {
        self.looking = None;
        let lines = text.lines().enumerate();
        let lines =
            lines.map(|(n, l)| vec![(if n == 0 { "❯ " } else { "  " }.into(), "DIM"), (l.into(), "TEXT")]).collect();
        let id = self.id();
        let mut row = Row::new(id, vec![Part::Text { lines, hang: 2, wrap: true }]);
        row.bg = Some("USER_BG");
        self.view.put(row);
    }

    /// A sub-agent's answer, under its name.
    pub fn answer(&mut self, who: &str, colour: &'static str, text: &str) -> u64 {
        self.row(vec![answer_head(who, colour), Part::Answer(Box::new(Md::new(text)))]);
        self.next
    }
    /// The sub-agent got its name after it answered.
    pub fn rename(&mut self, row: u64, who: &str, colour: &'static str) {
        self.view.set_first(row, answer_head(who, colour));
    }

    /// A quiet line about the session.
    pub fn notice(&mut self, text: &str) {
        let lines = text.lines().enumerate();
        let lines = lines
            .map(|(n, l)| vec![(if n == 0 { UNDER } else { UNDER_MORE }.into(), "DIM"), (l.into(), "DIM")])
            .collect();
        self.row(vec![Part::Text { lines, hang: 5, wrap: true }]);
    }

    /// How long a turn took.
    pub fn took(&mut self, text: String) {
        self.row(vec![Part::Text { lines: vec![vec![(text, "DIM")]], hang: 2, wrap: true }]);
    }

    pub fn error(&mut self, text: &str) {
        let lines = text.lines().enumerate();
        let lines = lines
            .map(|(n, l)| vec![(if n == 0 { BULLET } else { "  " }.into(), "ERROR"), (l.into(), "ERROR")])
            .collect();
        self.row(vec![Part::Text { lines, hang: 2, wrap: true }]);
    }

    fn draw(&mut self, row: u64) {
        let open = self.expanded != self.opened.contains(&row);
        let parts = match &self.items[&row] {
            Item::Steps(steps) if steps.len() > 1 && !open => looked(steps),
            Item::Steps(steps) => steps.iter().flat_map(|s| s.parts(open)).collect(),
            Item::Thinking(text) => thinking(text, open),
        };
        self.view.set(row, parts);
    }

    fn step(&mut self, event: &Event) -> Option<(u64, &mut Step)> {
        let id = event.item_id.as_deref()?;
        let row = *self.by_id.get(id)?;
        match self.items.get_mut(&row)? {
            Item::Steps(steps) => steps.iter_mut().find(|s| s.id.as_deref() == Some(id)).map(|s| (row, s)),
            Item::Thinking(_) => None,
        }
    }

    /// Does something to the event's step, which is made first when the event is the first of it.
    fn change(&mut self, event: &Event, how: impl FnOnce(&mut Step, &str)) {
        let cwd = self.cwd.clone();
        if let Some((row, step)) = self.step(event) {
            how(step, &cwd);
            self.draw(row);
            return;
        }
        let mut step = Step::new(event, &cwd);
        how(&mut step, &cwd);
        let looks = step.kind != Kind::Other && event.parent_id.is_none();
        let row = match self.looking.filter(|_| looks) {
            Some(row) => row,
            None => {
                let row = self.id();
                self.place(Row::new(row, Vec::new()), event.parent_id.as_deref());
                self.items.insert(row, Item::Steps(Vec::new()));
                row
            }
        };
        if event.parent_id.is_none() {
            self.looking = looks.then_some(row);
        }
        if let Some(id) = &event.item_id {
            self.by_id.insert(id.clone(), row);
        }
        if let Some(Item::Steps(steps)) = self.items.get_mut(&row) {
            steps.push(step);
        }
        self.draw(row);
    }

    /// The row of the text this event goes on with; the text is taken from those open.
    fn open(&mut self, kind: &str, event: &Event) -> Option<u64> {
        let at = self.texts.iter().position(|t| t.kind == kind && t.id == event.item_id)?;
        Some(self.texts.remove(at).row)
    }
    fn keep(&mut self, kind: &str, event: &Event, row: u64) {
        self.texts.push(Open { kind: kind.into(), id: event.item_id.clone(), row });
    }

    pub fn paint(&mut self, event: &Event) {
        // pieces with no id of their own are one text, over when anything else comes (contract rule 4)
        let kind = event.kind.trim_end_matches("_delta");
        self.texts.retain(|t| t.id.is_some() || t.kind == kind);
        let text = event.text.as_deref().unwrap_or_default();
        match event.kind.as_str() {
            "message_delta" | "message" => {
                let whole = event.kind == "message";
                let row = match self.open(kind, event) {
                    Some(row) => row,
                    None if text.trim().is_empty() => return, // a row only for text there is
                    None => {
                        let row = self.id();
                        self.looking = None;
                        self.place(Row::new(row, vec![Part::answer()]), event.parent_id.as_deref());
                        row
                    }
                };
                if whole {
                    self.view.whole(row, text);
                } else {
                    self.keep(kind, event, row);
                    self.view.add(row, text);
                }
            }
            "thinking_delta" | "thinking" => {
                let row = match self.open(kind, event) {
                    Some(row) => row,
                    None => {
                        let row = self.id();
                        self.looking = None;
                        self.place(Row::new(row, thinking("", false)), event.parent_id.as_deref());
                        self.items.insert(row, Item::Thinking(String::new()));
                        row
                    }
                };
                let whole = event.kind == "thinking";
                if !whole {
                    self.keep(kind, event, row);
                }
                if let Some(Item::Thinking(so_far)) = self.items.get_mut(&row) {
                    if whole {
                        so_far.clear();
                    }
                    so_far.push_str(text);
                }
                if self.expanded || self.opened.contains(&row) {
                    self.draw(row);
                }
            }
            "tool_call" | "command" => {
                if self.step(event).is_none() {
                    self.change(event, |_, _| ());
                }
            }
            "command_output" => {
                if let Some((row, step)) = self.step(event).filter(|(_, s)| s.state == State::Running) {
                    step.output.push_str(text);
                    let over = step.output.len().saturating_sub(LIVE_KEPT);
                    step.output.drain(..step.output.ceil_char_boundary(over));
                    self.draw(row);
                }
            }
            "tool_result" | "command_result" => self.change(event, |step, _| step.finish(event)),
            "file_edit" => self.change(event, |step, cwd| step.edited(event, cwd)),
            "error" => self.error(if text.is_empty() { "Error" } else { text }),
            "" => self.user(text),
            "session" | "usage" | "done" => {}
            _ if !text.is_empty() => self.notice(text),
            _ => {}
        }
    }

    /// Nothing more comes for what is still open.
    pub fn close(&mut self, why: &str) {
        self.texts.clear();
        self.looking = None;
        let mut open = Vec::new();
        for (row, item) in &mut self.items {
            if let Item::Steps(steps) = item {
                for step in steps.iter_mut().filter(|s| s.state == State::Running) {
                    step.state = State::Stopped;
                    step.summary = Some(why.into());
                    open.push(*row);
                }
            }
        }
        for row in open {
            self.draw(row);
        }
    }

    /// Opens or closes one row; false when it has nothing to open.
    pub fn toggle(&mut self, row: u64) -> bool {
        if !self.items.contains_key(&row) {
            return false;
        }
        if !self.opened.remove(&row) {
            self.opened.insert(row);
        }
        self.draw(row);
        true
    }

    pub fn expand(&mut self, on: bool) {
        self.expanded = on;
        self.opened.clear();
        for row in self.items.keys().copied().collect::<Vec<_>>() {
            self.draw(row);
        }
    }
}

fn answer_head(who: &str, colour: &'static str) -> Part {
    let head = vec![(BULLET.into(), colour), (who.to_string(), "TEXT b")];
    Part::Text { lines: vec![head], hang: 2, wrap: true }
}

fn thinking(text: &str, expanded: bool) -> Vec<Part> {
    let mut lines: Vec<Vec<Run>> = vec![vec![("✻ Thinking…".into(), "DIM i")]];
    if expanded {
        lines.extend(text.trim().lines().take(MANY).map(|l| vec![(format!("  {l}"), "DIM i")]));
    }
    vec![Part::Text { lines, hang: 2, wrap: true }]
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::style::Palette;
    use crate::transcript::Art;
    use serde_json::json;

    /// What a conversation of these events looks like, in a window of 60 columns.
    fn shown(events: &[Value], expanded: bool) -> Vec<String> {
        let mut painter = Painter::new("C:\\work", expanded);
        for event in events {
            painter.paint(&serde_json::from_value(event.clone()).unwrap());
        }
        let area = ratatui::layout::Rect::new(0, 0, 60, 30);
        let mut buf = ratatui::buffer::Buffer::empty(area);
        let art = Art { picture: &[], scene: None, scene_rows: 0 };
        painter.view.layout(60, 30, &Palette::default(), &art);
        painter.view.draw(&mut buf, area, &Palette::default(), &art);
        let line = |y| (0..60).map(|x| buf[(x, y)].symbol()).collect::<String>().trim_end().to_string();
        (0..30).map(line).filter(|l| !l.is_empty()).collect()
    }
    fn call(id: &str, tool: &str, input: Value) -> Value {
        json!({"kind": "tool_call", "item_id": id, "tool": tool, "input": input})
    }
    fn result(id: &str, output: &str) -> Value {
        json!({"kind": "tool_result", "item_id": id, "output": output})
    }

    #[test]
    fn lookups_in_a_row_share_one_line_and_open_into_their_own() {
        let events = [
            call("1", "Read", json!({"file_path": "C:\\work\\src\\a.py"})),
            result("1", "one\ntwo"),
            call("2", "Grep", json!({"pattern": "def main", "path": "C:\\work\\src"})),
            result("2", "a.py:1\nb.py:2"),
        ];
        assert_eq!(
            shown(&events, false),
            ["● Read 1 file, searched for 1 pattern", "  ⎿  def main in src (ctrl+o to expand)"]
        );
        let open = shown(&events, true);
        assert_eq!(open[..3], ["● Read(src/a.py)", "  ⎿  one", "     two"]);
        assert_eq!(open[3], "● Grep(def main in src)");
    }

    #[test]
    fn a_command_keeps_its_own_row_and_starts_its_result_where_it_says_something() {
        let run = json!({"kind": "command", "item_id": "c", "tool": "Bash", "input": {"command": "cargo test"}});
        let output = "\n---\n\nrunning 3 tests\nok a\nok b\nok c\nall good\n";
        let done = json!({"kind": "command_result", "item_id": "c", "output": output, "exit_code": 0});
        assert_eq!(shown(std::slice::from_ref(&run), false), ["● Bash(cargo test)", "  ⎿  Running…"]);
        let rows = shown(&[run, done], false);
        assert_eq!(rows[..4], ["● Bash(cargo test)", "  ⎿  running 3 tests", "     ok a", "     ok b"]);
        assert_eq!(rows[4], "     … +3 lines (ctrl+o to expand)");
    }

    #[test]
    fn a_refused_command_says_that_it_was_not_run() {
        let run = json!({"kind": "command", "item_id": "c", "tool": "Shell", "input": {"command": "rm x"}});
        let refused = json!({"kind": "command_result", "item_id": "c", "status": "declined"});
        assert_eq!(shown(&[run, refused], false), ["● Shell(rm x)", "  ⎿  Refused: it was not run"]);
    }

    #[test]
    fn an_edit_shows_what_changed() {
        let input = json!({"file_path": "C:\\work\\a.py", "old_string": "x = 1", "new_string": "x = 2"});
        let edit = json!({"kind": "file_edit", "item_id": "e", "path": "C:\\work\\a.py", "text": "    7\tx = 2", "input": input});
        let rows = shown(&[call("e", "Edit", edit["input"].clone()), edit], false);
        assert_eq!(rows, ["● Update(a.py)", "  ⎿  Added 1 line, removed 1 line", "     7 - x = 1", "     7 + x = 2"]);
    }

    #[test]
    fn a_sub_agents_steps_stand_under_it_in_their_order() {
        let under = |id: &str, command: &str| json!({"kind": "command", "item_id": id, "parent_id": "p", "tool": "Bash", "text": command});
        let events = [
            call("p", "Task", json!({"description": "look around"})),
            json!({"kind": "message", "text": "after"}),
            under("a", "first"),
            under("b", "second"),
        ];
        let heads: Vec<String> = shown(&events, false).into_iter().filter(|l| l.contains('●')).collect();
        assert_eq!(heads, ["● Task(look around)", "  ● Bash(first)", "  ● Bash(second)", "● after"]);
    }

    #[test]
    fn a_running_command_shows_its_newest_lines_once_there_is_something_to_see() {
        let more = |text: &str| json!({"kind": "command_output", "item_id": "1", "text": text});
        let mut events =
            vec![json!({"kind": "command", "tool": "Bash", "item_id": "1", "text": "build"}), more("\u{1b}[2K \r")];
        assert!(shown(&events, false).iter().any(|l| l.contains("Running…")), "colours and blanks are nothing to see");
        events.push(more("one\ntwo\nthree\nfour\nfive\nsix\n"));
        let now = shown(&events, false);
        assert!(
            now.iter().any(|l| l.contains("six")) && !now.iter().any(|l| l.contains("Running…") || l.contains("one"))
        );
        assert!(shown(&events, true).iter().any(|l| l.contains("one")));
        events.push(json!({"kind": "command_result", "item_id": "1", "output": "built", "status": "ok"}));
        events.push(more("late"));
        let now = shown(&events, false);
        assert!(
            now.iter().any(|l| l.contains("built")) && !now.iter().any(|l| l.contains("six") || l.contains("late"))
        );
    }

    #[test]
    fn a_lookup_that_failed_is_counted_in_the_line_it_shares() {
        let failed = json!({"kind": "tool_result", "item_id": "2", "output": "no such file", "status": "error"});
        let events = [
            call("1", "Read", json!({"file_path": "a"})),
            result("1", "x"),
            call("2", "Read", json!({"file_path": "b"})),
            failed,
        ];
        assert!(shown(&events, false)[0].contains("1 failed"));
    }

    #[test]
    fn what_was_running_says_why_it_stopped_under_its_last_output() {
        let mut painter = Painter::new("", false);
        for event in [
            json!({"kind": "command", "tool": "Bash", "item_id": "1", "text": "build"}),
            json!({"kind": "command_output", "item_id": "1", "text": "half way\n"}),
        ] {
            painter.paint(&serde_json::from_value(event).unwrap());
        }
        painter.close("Interrupted");
        let Some(Item::Steps(steps)) = painter.items.values().next() else { panic!() };
        assert_eq!(steps[0].result(false).0, ["half way", "Interrupted"]);
    }
}
