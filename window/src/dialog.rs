//! What takes the prompt's place to be answered: a list to pick from, the model picker, and what the agent asks.
//!
//! Each draws itself as a `Sheet`, takes keys, and takes a click on one of the spots it drew. What was answered is
//! given back to the app, which closes the dialog and acts on it.

use crate::contract::{AgentColumn, ApprovalOption, ApprovalRequested, ModelChoice, Question};
use crate::diff;
use crate::editor::Editor;
use crate::facts::{Facts, Panel};
use crate::keys::{Keys, Wish};
use crate::prompt;
use crate::style::{Ln, Palette, Run};
use crate::transcript::{Part, Row};
use crossterm::event::{KeyCode, KeyEvent, KeyModifiers};
use serde_json::{Value, json};
use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::ops::Range;
use std::time::{Duration, Instant};
use unicode_width::UnicodeWidthStr;

pub const POINTER: &str = "❯ ";
/// Rows of a list in view.
const LIST_ROWS: usize = 10;
const EDITOR_ROWS: usize = 10;
/// How long a question is on the screen before it takes an answer.
pub const SEEN: Duration = Duration::from_millis(400);
/// Letters typed within this long of one another are one word in the model picker.
const WORD: Duration = Duration::from_millis(1200);
/// A window narrower than this shows the model picker's agents one at a time.
const NARROW: usize = 100;
const COLUMN_GAP: usize = 3;

/// A dialog as drawn: its lines, which of their cells a click picks, and the lines kept for the text being typed.
#[derive(Default)]
pub struct Sheet {
    pub lines: Vec<Ln>,
    pub spots: Vec<(usize, Range<usize>, usize)>,
    pub editor: Option<(usize, usize)>,
    /// Of the rule over it, when that is not the accent.
    pub colour: Option<&'static str>,
}

impl Sheet {
    pub fn say(&mut self, palette: &Palette, runs: &[Run]) {
        self.lines.push(Ln { runs: palette.runs(runs), ..Default::default() });
    }
    /// A line a click on which picks `pick`.
    pub fn row(&mut self, palette: &Palette, runs: &[Run], pick: usize) {
        let wide = runs.iter().map(|(text, _)| text.width()).sum();
        self.spots.push((self.lines.len(), 0..wide, pick));
        self.say(palette, runs);
    }
    /// Text over as many lines as it takes.
    pub fn words(&mut self, palette: &Palette, text: &str, style: &'static str, indent: usize, width: usize) {
        let lines: Vec<Vec<Run>> =
            text.lines().map(|l| vec![(" ".repeat(indent), ""), (l.to_string(), style)]).collect();
        self.lines.append(&mut crate::transcript::text_lines(&lines, width, indent, true, palette));
    }
}

/// The rows of a list in view, so that `at` is among them.
pub fn in_view(at: usize, all: usize, most: usize) -> Range<usize> {
    let first = (at + 1).saturating_sub(most).min(all.saturating_sub(most));
    first..(first + most).min(all)
}

/// One row down or up, round from the last to the first; nowhere in a list of none.
pub fn step(at: &mut usize, all: usize, down: bool) {
    if all > 0 {
        *at = (*at + if down { 1 } else { all - 1 }) % all;
    }
}

fn digit(key: &KeyEvent) -> Option<usize> {
    match key.code {
        KeyCode::Char(c) => c.to_digit(10)?.checked_sub(1).map(|d| d as usize),
        _ => None,
    }
}

// --- a list ---

#[derive(Debug, Clone, Default)]
pub struct Item {
    pub id: String,
    pub label: String,
    pub description: String,
}

impl Item {
    pub fn new(id: &str, label: &str, description: &str) -> Item {
        Item { id: id.into(), label: label.into(), description: description.into() }
    }
}

/// What a list is picked from for.
#[derive(Debug, Clone, PartialEq)]
pub enum What {
    Effort,
    Mode,
    Sessions,
    /// `abc -r`: before any session has started.
    FirstSession,
    Settings,
    /// A setting, by its key as its row has it.
    Setting(String),
    Mcp(String),
}

pub struct List {
    pub what: What,
    pub title: String,
    pub note: String,
    pub foot: String,
    pub items: Vec<Item>,
    pub current: Option<String>,
    pub at: usize,
}

impl List {
    pub fn new(what: What, title: &str, items: Vec<Item>, current: Option<String>) -> List {
        let at = items.iter().position(|i| Some(&i.id) == current.as_ref()).unwrap_or(0);
        List { what, title: title.into(), note: String::new(), foot: String::new(), items, current, at }
    }

    /// The item picked, if the key picked one.
    fn key(&mut self, key: &KeyEvent) -> Option<usize> {
        match key.code {
            KeyCode::Up => step(&mut self.at, self.items.len(), false),
            KeyCode::Down => step(&mut self.at, self.items.len(), true),
            KeyCode::Enter => return Some(self.at),
            _ => {
                self.at = digit(key).filter(|d| *d < self.items.len())?;
                return Some(self.at);
            }
        }
        None
    }

    /// In `most` lines: a long note gives way to what there is to pick.
    fn draw(&self, width: usize, most: usize, palette: &Palette) -> Sheet {
        let mut sheet = Sheet::default();
        sheet.say(palette, &[(self.title.clone(), "ACCENT b")]);
        sheet.words(palette, &self.note, "DIM", 0, width);
        let room = most.saturating_sub(self.items.len().min(LIST_ROWS) + 5).max(1);
        if sheet.lines.len() > room {
            sheet.lines.truncate(room);
            sheet.say(palette, &[("… a taller window shows the rest".into(), "DIM")]);
        }
        sheet.say(palette, &[]);
        let view = in_view(self.at, self.items.len(), LIST_ROWS);
        let name = |n: usize, item: &Item| format!("{}. {}", n + 1, item.label).width();
        let wide = view.clone().map(|n| name(n, &self.items[n])).max().unwrap_or(0);
        for n in view.clone() {
            let item = &self.items[n];
            let here = n == self.at;
            let mark = if Some(&item.id) == self.current.as_ref() { " ✔" } else { "  " };
            let runs = [
                (if here { POINTER } else { "  " }.into(), "ACCENT"),
                (format!("{}. ", n + 1), "DIM"),
                (item.label.clone(), if here { "ACCENT" } else { "TEXT" }),
                (mark.into(), "SUCCESS"),
                (" ".repeat(wide - name(n, item) + 2), ""),
                (item.description.clone(), "DIM"),
            ];
            sheet.row(palette, &runs, n);
        }
        if view.end < self.items.len() {
            sheet.say(palette, &[(format!("  ↓ {} more", self.items.len() - view.end), "DIM")]);
        }
        sheet.say(palette, &[]);
        sheet.words(palette, &self.foot, "DIM", 0, width);
        sheet.say(palette, &[("↑/↓ or a number · Enter to select · Esc to cancel".into(), "DIM")]);
        sheet
    }
}

// --- the model picker ---

/// The agents side by side, each with its models, and the level of the one selected.
pub struct Models {
    columns: Vec<Column>,
    at: usize,
    levels: HashMap<(usize, String), String>, // chosen with the arrows
    typed: (String, Option<Instant>),
}

struct Column {
    agent: AgentColumn,
    older: Vec<ModelChoice>, // behind "More models"
    more: bool,
    at: usize,
}

impl Column {
    fn new(mut agent: AgentColumn) -> Column {
        let (now, older) = arrange(std::mem::take(&mut agent.models));
        let used = agent.model.clone();
        agent.models = now;
        let mut column = Column { more: false, at: 0, agent, older };
        column.more = column.older.iter().any(|m| Some(&m.id) == used.as_ref()); // the one in use is in sight
        column.at = (0..column.len()).find(|n| column.model(*n).map(|m| &m.id) == used.as_ref()).unwrap_or(0);
        column
    }
    fn len(&self) -> usize {
        self.agent.models.len()
            + usize::from(!self.older.is_empty())
            + if self.more { self.older.len() } else { 0 }
            + usize::from(self.agent.models.is_empty())
    }
    /// The model of a row; None on the row that shows or hides the older ones.
    fn model(&self, n: usize) -> Option<&ModelChoice> {
        self.agent.models.get(n).or_else(|| self.older.get(n.checked_sub(self.agent.models.len() + 1)?))
    }
}

/// A model's family and version, from its name: "GPT-6.2 Sol" is (gpt sol, 6.2).
fn family(label: &str) -> (String, Vec<u32>) {
    let words = label.to_lowercase();
    let words = words.split(|c: char| !c.is_alphanumeric() && c != '.').filter(|w| !w.is_empty());
    let (numbers, names): (Vec<&str>, Vec<&str>) = words.partition(|w| w.starts_with(|c: char| c.is_ascii_digit()));
    let version = numbers.first().map(|n| n.split('.').filter_map(|p| p.parse().ok()).collect());
    (names.join(" "), version.unwrap_or_default())
}

/// The models to show, pairs of them (agy's Orchestrators) last, and the ones a newer version or their own description
/// puts behind "More models".
fn arrange(models: Vec<ModelChoice>) -> (Vec<ModelChoice>, Vec<ModelChoice>) {
    let mut newest: HashMap<String, Vec<u32>> = HashMap::new();
    for (name, version) in models.iter().map(|m| family(&m.label)) {
        let best = newest.entry(name).or_default();
        *best = version.max(std::mem::take(best));
    }
    let first = models.first().map(|m| m.id.clone());
    let (mut now, older): (Vec<_>, Vec<_>) = models.into_iter().partition(|m| {
        let (name, version) = family(&m.label);
        let about = m.description.to_lowercase();
        let old = ["previous generation", "legacy", "deprecated"].iter().any(|w| about.contains(w));
        Some(&m.id) == first.as_ref() || !(old || version < newest[&name])
    });
    now.sort_by_key(|m| Some(&m.id) != first.as_ref() && m.label.to_lowercase().contains("orchestrator"));
    (now, older)
}

/// What was picked: the agent, the model (None: the agent's own choice), and the level.
pub struct Picked {
    pub agent: String,
    pub here: bool,
    pub model: Option<String>,
    pub effort: Option<String>,
}

const LEVEL_SPOT: usize = 1 << 20;
const COLUMN_SPOT: usize = 1 << 10;

impl Models {
    /// None when there is no agent to show.
    pub fn new(agents: Vec<AgentColumn>) -> Option<Models> {
        let at = agents.iter().position(|a| a.here).unwrap_or(0);
        let columns: Vec<Column> = agents.into_iter().map(Column::new).collect();
        (!columns.is_empty()).then(|| Models { columns, at, levels: HashMap::new(), typed: Default::default() })
    }

    fn column(&self) -> &Column {
        &self.columns[self.at]
    }
    fn model(&self) -> Option<&ModelChoice> {
        self.column().model(self.column().at)
    }
    fn levels(&self) -> &[String] {
        let Some(model) = self.model() else { return &[] };
        if model.efforts.is_empty() { &self.column().agent.efforts } else { &model.efforts }
    }
    /// The level shown: the one chosen here, else the one in use, else the model's own.
    fn level(&self) -> Option<&String> {
        let model = self.model()?;
        let offered = |level: &&String| self.levels().contains(level);
        let chosen = self.levels.get(&(self.at, model.id.clone()));
        chosen.or(self.column().agent.effort.as_ref()).filter(offered).or(model.default_effort.as_ref().filter(offered))
    }
    fn set_level(&mut self, n: usize) {
        if let (Some(model), Some(level)) = (self.model(), self.levels().get(n)) {
            let (key, level) = ((self.at, model.id.clone()), level.clone());
            self.levels.insert(key, level);
        }
    }

    fn pick(&mut self) -> Option<Picked> {
        let column = &mut self.columns[self.at];
        if column.at == column.agent.models.len() && !column.older.is_empty() {
            column.more = !column.more;
            return None;
        }
        if !column.agent.refused.is_empty() {
            return None;
        }
        let (agent, here) = (column.agent.agent.clone(), column.agent.here);
        Some(Picked { agent, here, model: self.model().map(|m| m.id.clone()), effort: self.level().cloned() })
    }

    fn key(&mut self, key: &KeyEvent) -> Option<Picked> {
        let all = self.columns.len();
        let len = self.column().len();
        match key.code {
            KeyCode::Tab => step(&mut self.at, all, true),
            KeyCode::BackTab => step(&mut self.at, all, false),
            KeyCode::Up | KeyCode::Down => step(&mut self.columns[self.at].at, len, key.code == KeyCode::Down),
            KeyCode::Left | KeyCode::Right => {
                let now = self.level().and_then(|l| self.levels().iter().position(|o| o == l));
                let last = self.levels().len().saturating_sub(1);
                let to = if key.code == KeyCode::Right {
                    now.map_or(0, |n| n + 1)
                } else {
                    now.map_or(last, |n| n.max(1) - 1)
                };
                self.set_level(to.min(last));
            }
            KeyCode::Enter => return self.pick(),
            KeyCode::Char(c) if !c.is_whitespace() => self.jump(c),
            _ => {}
        }
        None
    }

    /// Goes to the first model with a word that starts with what is typed ("gpt6" finds "GPT-6.2 Sol"), this agent's
    /// first; a digit typed by itself is a row's number.
    fn jump(&mut self, c: char) {
        let (typed, at) = &mut self.typed;
        if at.replace(Instant::now()).is_none_or(|t| t.elapsed() > WORD) {
            typed.clear();
        }
        if let Some(n) = c.to_digit(10).filter(|_| typed.is_empty()) {
            if (1..=self.columns[self.at].len()).contains(&(n as usize)) {
                self.columns[self.at].at = n as usize - 1;
            }
            *at = None;
            return;
        }
        typed.extend(c.to_lowercase());
        let starts = |m: &ModelChoice| {
            let label = m.label.to_lowercase();
            let words: Vec<&str> = label.split(|c: char| !c.is_alphanumeric()).collect();
            (0..words.len()).any(|n| words[n..].concat().starts_with(typed.as_str()))
        };
        for col in std::iter::once(self.at).chain(0..self.columns.len()) {
            let column = &mut self.columns[col];
            if let Some(n) = (0..column.len()).find(|n| column.model(*n).is_some_and(starts)) {
                (self.at, column.at) = (col, n);
                return;
            }
        }
    }

    fn click(&mut self, spot: usize) -> Option<Picked> {
        if spot >= LEVEL_SPOT {
            self.set_level(spot - LEVEL_SPOT);
            return None;
        }
        let (col, row) = (spot / COLUMN_SPOT, spot % COLUMN_SPOT);
        let again = self.at == col && Some(self.columns[col].at) == row.checked_sub(1);
        self.at = col;
        self.columns[col].at = row.checked_sub(1)?;
        if again || self.model().is_none() { self.pick() } else { None }
    }

    fn draw(&self, title: &str, width: usize, palette: &Palette) -> Sheet {
        let mut sheet = Sheet::default();
        sheet.say(palette, &[(title.into(), "ACCENT b")]);
        sheet.say(palette, &[]);
        let wide = width >= NARROW;
        let shown = if wide { 0..self.columns.len() } else { self.at..self.at + 1 };
        let each = (width - COLUMN_GAP * (shown.len() - 1)) / shown.len();
        if !wide {
            let mut names: Vec<Run> = Vec::new();
            let mut from = 0;
            for (n, column) in self.columns.iter().enumerate() {
                let name = format!("{}   ", column.agent.title);
                let to = from + name.width();
                sheet.spots.push((sheet.lines.len(), from..to, n * COLUMN_SPOT));
                names.push((name, if n == self.at { "ACCENT b" } else { "DIM" }));
                from = to;
            }
            sheet.say(palette, &names);
        }
        // the names of a narrow one stand over it already
        let named = usize::from(!wide);
        let drawn: Vec<Vec<_>> = shown.map(|n| self.rows_of(n, each).split_off(named)).collect();
        for line in 0..drawn.iter().map(Vec::len).max().unwrap_or(0) {
            let mut out: Vec<Run> = Vec::new();
            for (n, rows) in drawn.iter().enumerate() {
                let from = n * (each + COLUMN_GAP);
                let used: usize = out.iter().map(|(t, _)| t.width()).sum();
                out.push((" ".repeat(from.saturating_sub(used)), ""));
                if let Some((runs, spot)) = rows.get(line) {
                    sheet.spots.push((sheet.lines.len(), from..from + each, *spot));
                    out.extend(runs.iter().cloned());
                }
            }
            sheet.say(palette, &out);
        }
        sheet.say(palette, &[]);
        let agent = &self.column().agent;
        if let Some(model) = self.model() {
            sheet.words(palette, &model.description, "DIM", 0, width);
        }
        if !self.levels().is_empty() {
            let mut runs: Vec<Run> = vec![("Effort  ".into(), "DIM")];
            let mut from = 8;
            for (n, level) in self.levels().iter().enumerate() {
                sheet.spots.push((sheet.lines.len(), from..from + level.width(), LEVEL_SPOT + n));
                from += level.width() + 2;
                runs.push((level.clone(), if Some(level) == self.level() { "ACCENT b" } else { "DIM" }));
                runs.push(("  ".into(), ""));
            }
            sheet.say(palette, &runs);
        }
        if !agent.refused.is_empty() {
            sheet.words(palette, &agent.refused, "DIM", 0, width);
        } else if !agent.here {
            let words =
                format!("Goes on with {} in this window, with a short handover of the conversation", agent.title);
            sheet.words(palette, &words, "DIM", 0, width);
        }
        let levels = if self.levels().is_empty() { "" } else { " · ←/→ effort" };
        let keys = format!("Tab agent · ↑/↓ or a name: model{levels} · Enter to select · Esc to cancel");
        sheet.say(palette, &[(keys, "DIM")]);
        sheet
    }

    /// One agent's rows, each with the spot it is.
    fn rows_of(&self, n: usize, width: usize) -> Vec<(Vec<Run>, usize)> {
        let (column, here) = (&self.columns[n], n == self.at);
        let spot = n * COLUMN_SPOT;
        let cut = |text: &str, room: usize| -> String {
            crate::style::cut(&[(Default::default(), text.to_string())], room)
                .runs
                .into_iter()
                .map(|(_, t)| t)
                .collect()
        };
        let mut rows: Vec<(Vec<Run>, usize)> = vec![
            (vec![(cut(&column.agent.title, width), if here { "ACCENT b" } else { "TEXT b" })], spot),
            (vec![(cut(&column.agent.plan, width), "DIM")], spot),
        ];
        let view = in_view(column.at, column.len(), LIST_ROWS);
        for at in view.clone() {
            let chosen = here && at == column.at;
            let number = format!("{}. ", at + 1);
            let (label, used) = match column.model(at) {
                Some(m) => (m.label.as_str(), column.agent.here && Some(&m.id) == column.agent.model.as_ref()),
                None if column.agent.models.is_empty() => ("Default model", false),
                None => (if column.more { "Fewer models" } else { "More models…" }, false),
            };
            let room = width.saturating_sub(4 + number.width());
            let quiet = column.model(at).is_none() || !column.agent.refused.is_empty();
            let colour = if chosen {
                "ACCENT"
            } else if quiet {
                "DIM"
            } else {
                "TEXT"
            };
            let mut runs: Vec<Run> = vec![(if chosen { POINTER } else { "  " }.into(), "ACCENT"), (number, "DIM")];
            runs.push((cut(label, room), colour));
            if used {
                runs.push((" ✔".into(), "SUCCESS"));
            }
            rows.push((runs, spot + at + 1));
        }
        if view.end < column.len() {
            rows.push((vec![(format!("  ↓ {} more", column.len() - view.end), "DIM")], spot));
        }
        rows
    }
}

// --- what the agent asks ---

/// What the user answered, as `WindowCalls.answer` takes it.
pub struct Answer {
    request: String,
    option: String,
    allows: bool,
    edited: Value,
    message: Option<String>,
    answers: Option<BTreeMap<String, Vec<String>>>,
    /// What the user adds to a yes: their next message, once the answer is taken.
    pub note: Option<String>,
}

#[derive(PartialEq)]
enum Stage {
    Options,
    /// A note is typed to go with the option of this number.
    Note(usize),
    Edit,
    Question,
    /// An answer of the user's own to the question.
    Own,
}

pub struct Ask {
    pub request: ApprovalRequested,
    detail: Row,
    scroll: usize,
    at: usize,
    stage: Stage,
    pub editor: Editor,
    edited: Value,
    error: String,
    asked: usize, // the question in view
    ticked: BTreeSet<usize>,
    answers: BTreeMap<String, Vec<String>>,
    /// It came while another was asked, and is shown in that one's place.
    pub follows: bool,
    shown: Option<Instant>,
}

impl ApprovalOption {
    fn allows(&self) -> bool {
        self.kind.starts_with("allow")
    }
    fn words(&self) -> &str {
        if self.wording.is_empty() { &self.label } else { &self.wording }
    }
}

/// An input as text to edit: a text as it is, anything else as JSON.
fn editable(input: &Value) -> String {
    input.as_str().map_or_else(|| serde_json::to_string_pretty(input).unwrap_or_default(), String::from)
}

impl Ask {
    pub fn new(request: ApprovalRequested, follows: bool) -> Ask {
        let text = request.detail.clone().unwrap_or_else(|| {
            if request.input.is_null() || !request.questions.is_empty() {
                String::new()
            } else {
                editable(&request.input)
            }
        });
        let part = match request.kind.as_str() {
            "plan" => Some(Part::Answer(Box::new(crate::md::Md::new(&text)))),
            "edit" => diff::of_edit(&request.input, request.diff.as_deref().unwrap_or(&text))
                .map(|lines| Part::diff(lines, &request.about)),
            _ => None,
        };
        let style = |line: &str| match line.get(..2) {
            Some("+ ") if request.kind == "change" => "SUCCESS",
            Some("- ") if request.kind == "change" => "ERROR",
            _ => "TEXT",
        };
        let lines = || text.lines().map(|l| vec![(l.to_string(), style(l))]).collect();
        let plain = || Part::Text { lines: lines(), hang: 0, wrap: true };
        let mut detail = Row::new(0, vec![part.unwrap_or_else(plain)]);
        detail.top = 0;
        let stage = if request.questions.is_empty() { Stage::Options } else { Stage::Question };
        Ask {
            request,
            detail,
            scroll: 0,
            at: 0,
            stage,
            editor: Editor::default(),
            edited: Value::Null,
            error: String::new(),
            asked: 0,
            ticked: BTreeSet::new(),
            answers: BTreeMap::new(),
            follows,
            shown: None,
        }
    }

    /// Whether a key or a click now can be meant for it: one made as it came up was for what was there before.
    pub fn seen(&self) -> bool {
        self.shown.is_some_and(|at| at.elapsed() >= SEEN)
    }
    #[cfg(test)]
    pub fn look(&mut self) {
        self.shown = Instant::now().checked_sub(SEEN);
    }

    fn refusal(&self) -> Option<usize> {
        self.request.options.iter().position(|o| o.kind == "deny")
    }
    /// Esc: back from a line being typed (None), else the refusing answer, when the agent offers one.
    pub fn escape(&mut self) -> Option<Answer> {
        match self.stage {
            Stage::Options | Stage::Question => self.refusal().and_then(|n| self.choose(n, None)),
            _ => {
                self.stage = if self.request.questions.is_empty() { Stage::Options } else { Stage::Question };
                None
            }
        }
    }
    /// Whether a line is being typed: Esc then goes back and does not answer.
    pub fn typing(&self) -> bool {
        matches!(self.stage, Stage::Note(_) | Stage::Edit | Stage::Own)
    }

    /// The answer that takes option `n`; None when the agent offers none, which leaves Esc as the one way out.
    fn choose(&self, n: usize, message: Option<String>) -> Option<Answer> {
        let option = self.request.options.get(n)?;
        let (edited, message, note) =
            if option.allows() { (self.edited.clone(), None, message) } else { (Value::Null, message, None) };
        let (request, allows, option) = (self.request.request_id.clone(), option.allows(), option.id.clone());
        Some(Answer { request, option, allows, edited, message, answers: None, note })
    }

    /// A note goes with a refusal as what to do instead, and after a yes as the user's next words, which would not
    /// reach a sub-agent.
    fn takes_note(&self, n: usize) -> bool {
        let option = self.request.options.get(n);
        // nor would it go with a yes to a key, which is pasted next
        let of_sub_agent =
            self.request.parent_id.is_some() || self.request.task_id.is_some() || self.request.kind == "key";
        self.request.can_add_message && option.is_some_and(|o| o.kind == "deny" || (o.allows() && !of_sub_agent))
    }

    fn type_line(&mut self, stage: Stage, text: &str) {
        self.editor = Editor::default();
        self.editor.set(text);
        self.stage = stage;
    }

    pub fn key(&mut self, key: &KeyEvent) -> Option<Answer> {
        match key.code {
            KeyCode::PageUp => self.scroll = self.scroll.saturating_sub(LIST_ROWS),
            KeyCode::PageDown => self.scroll += LIST_ROWS,
            _ if self.typing() => {
                if key.code == KeyCode::Enter && !key.modifiers.intersects(KeyModifiers::SHIFT | KeyModifiers::CONTROL)
                {
                    return self.typed();
                }
                prompt::edit(&mut self.editor, *key);
            }
            _ if self.stage == Stage::Question => return self.question_key(key),
            KeyCode::Up | KeyCode::Down => step(&mut self.at, self.request.options.len(), key.code == KeyCode::Down),
            KeyCode::Enter => return self.choose(self.at, None),
            KeyCode::Char('e') if self.request.can_edit_input => {
                let from = if self.edited.is_null() { &self.request.input } else { &self.edited };
                let text = match &self.request.edit_text {
                    Some(text) => self.edited.as_str().unwrap_or(text).to_string(),
                    None => editable(from),
                };
                self.type_line(Stage::Edit, &text);
            }
            KeyCode::Char('m') if self.request.can_add_message => {
                if let Some(n) = self.refusal() {
                    self.type_line(Stage::Note(n), "");
                }
            }
            KeyCode::Tab if self.takes_note(self.at) => self.type_line(Stage::Note(self.at), ""),
            _ => {
                self.at = digit(key).filter(|d| *d < self.request.options.len())?;
                return self.choose(self.at, None);
            }
        }
        None
    }

    /// The line being typed is done.
    fn typed(&mut self) -> Option<Answer> {
        let text = self.editor.text.trim().to_string();
        match self.stage {
            Stage::Note(n) => return self.choose(n, (!text.is_empty()).then_some(text)),
            Stage::Own if text.is_empty() => self.stage = Stage::Question,
            Stage::Own => {
                let mut chosen = self.ticks();
                chosen.push(text);
                return self.answered(chosen);
            }
            _ => {
                let as_text = self.request.edit_text.is_some() || self.request.input.is_string();
                let edited = if as_text {
                    Ok(Value::from(self.editor.text.as_str()))
                } else {
                    serde_json::from_str(&self.editor.text)
                };
                match edited {
                    Ok(value) => {
                        self.edited = value;
                        self.error.clear();
                        self.stage = Stage::Options;
                    }
                    Err(why) => self.error = format!("Not kept: {why}"),
                }
            }
        }
        None
    }

    // the questions, one at a time

    fn question(&self) -> &Question {
        &self.request.questions[self.asked]
    }
    /// Its rows: the answers offered, and one to type another.
    fn choices(&self) -> usize {
        let question = self.question();
        question.options.len() + usize::from(question.allow_text || question.options.is_empty())
    }
    fn ticks(&self) -> Vec<String> {
        self.ticked.iter().map(|n| self.question().options[*n].label.clone()).collect()
    }

    fn question_key(&mut self, key: &KeyEvent) -> Option<Answer> {
        let many = self.question().multi_select;
        match key.code {
            KeyCode::Up | KeyCode::Down => {
                let all = self.choices();
                step(&mut self.at, all, key.code == KeyCode::Down);
            }
            KeyCode::Char(' ') if many => return self.take(true),
            KeyCode::Enter => return self.take(false),
            _ => {
                self.at = digit(key).filter(|d| *d < self.choices())?;
                return self.take(many);
            }
        }
        None
    }
    /// The row at the pointer is taken: ticked, or the answer.
    fn take(&mut self, tick: bool) -> Option<Answer> {
        if self.at == self.question().options.len() {
            self.type_line(Stage::Own, "");
            return None;
        }
        if tick {
            if !self.ticked.remove(&self.at) {
                self.ticked.insert(self.at);
            }
            return None;
        }
        let ticks = self.ticks();
        let here = || vec![self.question().options[self.at].label.clone()];
        let chosen = if ticks.is_empty() { here() } else { ticks };
        self.answered(chosen)
    }
    fn answered(&mut self, chosen: Vec<String>) -> Option<Answer> {
        self.answers.insert(self.question().id.clone(), chosen);
        (self.at, self.stage) = (0, Stage::Question);
        self.ticked.clear();
        if self.asked + 1 < self.request.questions.len() {
            self.asked += 1;
            return None;
        }
        let allows = self.request.options.iter().position(ApprovalOption::allows).unwrap_or(0);
        let answer = self.choose(allows, None)?;
        Some(Answer { answers: Some(std::mem::take(&mut self.answers)), ..answer })
    }

    pub fn click(&mut self, spot: usize) -> Option<Answer> {
        self.at = spot;
        match self.stage {
            Stage::Question => self.take(self.question().multi_select),
            Stage::Options => self.choose(spot, None),
            _ => None,
        }
    }

    /// `most` is the height there is: a long detail is cut to it and scrolls.
    pub fn draw(&mut self, width: usize, most: usize, palette: &Palette) -> Sheet {
        self.shown.get_or_insert_with(Instant::now);
        let mut answers = Sheet::default();
        if self.stage == Stage::Question || self.stage == Stage::Own {
            self.draw_question(&mut answers, width, palette);
        } else {
            self.draw_options(&mut answers, width, palette);
        }
        let mut sheet = Sheet::default();
        let request = &self.request;
        // a title that is itself the question goes over the answers
        let asks = request.heading.is_empty() && request.title.ends_with('?');
        let heading = match request.kind.as_str() {
            _ if !request.heading.is_empty() => &request.heading,
            _ if !asks && !request.title.is_empty() => &request.title,
            "command" => "Run a command",
            "edit" => "Edit a file",
            "question" => "The agent asks",
            "plan" => "The plan",
            _ => "Permission needed",
        };
        sheet.say(palette, &[(heading.to_string(), "ACCENT b")]);
        sheet.words(palette, &request.about, "DIM", 0, width);
        let rule = ("┈".repeat(width), "SUBTLE");
        let lines = self.detail.lines(width as u16, palette);
        if lines.iter().any(|l| l.width() > 0) {
            let room = most.saturating_sub(sheet.lines.len() + answers.lines.len() + 2).max(3);
            self.scroll = self.scroll.min(lines.len().saturating_sub(room));
            sheet.say(palette, std::slice::from_ref(&rule));
            sheet.lines.extend(lines.iter().skip(self.scroll).take(room).cloned());
            let left = lines.len().saturating_sub(self.scroll + room);
            if left > 0 {
                sheet.say(palette, &[(format!("┈┈ {left} more lines, pageup/pagedown ┈┈"), "SUBTLE")]);
            } else {
                sheet.say(palette, &[rule]);
            }
        }
        let above = sheet.lines.len();
        sheet.lines.append(&mut answers.lines);
        sheet.spots = answers.spots.into_iter().map(|(line, cells, pick)| (line + above, cells, pick)).collect();
        sheet.editor = answers.editor.map(|(line, lines)| (line + above, lines));
        sheet
    }

    /// Room for the text being typed.
    fn draw_editor(&mut self, sheet: &mut Sheet, width: usize) {
        let lines = self.editor.layout(width, EDITOR_ROWS);
        sheet.editor = Some((sheet.lines.len(), lines));
        sheet.lines.resize(sheet.lines.len() + lines + 1, Ln::default());
    }

    fn draw_options(&mut self, sheet: &mut Sheet, width: usize, palette: &Palette) {
        let request = &self.request;
        let question = match request.question.as_str() {
            "" if request.heading.is_empty() && request.title.ends_with('?') => &request.title,
            "" => "Do you want to proceed?",
            question => question,
        };
        sheet.words(palette, question, "TEXT", 0, width);
        for (n, option) in request.options.iter().enumerate() {
            let here = n == self.at;
            let mut runs: Vec<Run> = vec![
                (if here { POINTER } else { "  " }.into(), "ACCENT"),
                (format!("{}. ", n + 1), "DIM"),
                (option.words().into(), if here { "ACCENT" } else { "TEXT" }),
            ];
            if option.wording.is_empty() && !option.description.is_empty() {
                runs.push((format!("  {}", option.description), "DIM"));
            }
            sheet.row(palette, &runs, n);
        }
        sheet.say(palette, &[]);
        if self.typing() {
            self.draw_editor(sheet, width);
        }
        let request = &self.request;
        if !self.error.is_empty() {
            sheet.words(palette, &self.error, "ERROR", 0, width);
        }
        let hint = match self.stage {
            Stage::Note(n) => {
                let told = if request.options[n].allows() { "what to do next" } else { "what to do instead" };
                format!("Tell the agent {told} · Enter to send · Esc to go back")
            }
            Stage::Edit => "Edit, then Enter to keep it · Esc to go back".into(),
            _ => {
                let hints = [
                    (!self.edited.is_null(), "input edited"),
                    (request.can_edit_input, "e to edit before allowing"),
                    (request.can_add_message && self.refusal().is_some(), "m to refuse with a message"),
                    (self.takes_note(self.at), "Tab to add a note"),
                    (true, "Esc to cancel"),
                ];
                hints.iter().filter(|(when, _)| *when).map(|(_, hint)| *hint).collect::<Vec<_>>().join(" · ")
            }
        };
        sheet.say(palette, &[(hint, "DIM")]);
    }

    fn draw_question(&mut self, sheet: &mut Sheet, width: usize, palette: &Palette) {
        let (question, all) = (self.question(), self.request.questions.len());
        let many = question.multi_select;
        let head = if question.header.is_empty() { String::new() } else { format!("{}: ", question.header) };
        let place = if all > 1 { format!("  ({} of {all})", self.asked + 1) } else { String::new() };
        sheet.words(palette, &format!("{head}{}{place}", question.text), "TEXT", 0, width);
        for n in 0..self.choices() {
            let here = n == self.at;
            let option = question.options.get(n);
            let tick = match (question.multi_select && option.is_some(), self.ticked.contains(&n)) {
                (false, _) => "",
                (true, true) => "[x] ",
                (true, false) => "[ ] ",
            };
            let number = format!("{tick}{}. ", n + 1);
            let indent = 2 + number.width();
            let label = option.map_or("Type your own answer", |o| &o.label);
            let runs = [
                (if here { POINTER } else { "  " }.into(), "ACCENT"),
                (number, "DIM"),
                (label.to_string(), if here { "ACCENT" } else { "TEXT" }),
            ];
            sheet.row(palette, &runs, n);
            if let Some(option) = option {
                sheet.words(palette, &option.description, "DIM", indent, width);
            }
        }
        sheet.say(palette, &[]);
        let hint = if self.stage == Stage::Own {
            self.draw_editor(sheet, width);
            "Type your answer · Enter to send it · Esc to go back"
        } else if many {
            "Space or a number to tick · Enter to confirm · Esc to skip"
        } else {
            "A number or Enter to choose · Esc to skip"
        };
        sheet.say(palette, &[(hint.into(), "DIM")]);
    }
}

// --- any of them ---

/// What the user opened. (What the agent asks, `Ask`, stands over it.)
pub enum Dialog {
    List(List),
    /// The model picker, under its title.
    Models(&'static str, Models),
    /// Something to read, and how far it is scrolled.
    Panel(Panel, usize),
    /// `/private`
    Keys(Keys),
}

pub enum Done {
    Item(What, Item),
    Model(Picked),
    Keys(Wish),
}

impl Dialog {
    /// The text being typed in it.
    pub fn editor(&mut self) -> Option<&mut Editor> {
        if let Dialog::Keys(keys) = self { Some(&mut keys.editor) } else { None }
    }
    pub fn key(&mut self, key: &KeyEvent) -> Option<Done> {
        match self {
            Dialog::List(list) => list.key(key).map(|n| list.done(n)),
            Dialog::Models(_, models) => models.key(key).map(Done::Model),
            Dialog::Keys(keys) => keys.key(key).map(Done::Keys),
            Dialog::Panel(_, scroll) => {
                match key.code {
                    KeyCode::Up => *scroll = scroll.saturating_sub(1),
                    KeyCode::Down => *scroll += 1,
                    KeyCode::PageUp => *scroll = scroll.saturating_sub(LIST_ROWS),
                    KeyCode::PageDown => *scroll += LIST_ROWS,
                    _ => {}
                }
                None
            }
        }
    }
    pub fn click(&mut self, spot: usize) -> Option<Done> {
        match self {
            Dialog::List(list) => Some(list.done(spot)),
            Dialog::Models(_, models) => models.click(spot).map(Done::Model),
            Dialog::Keys(keys) => {
                keys.click(spot);
                None
            }
            Dialog::Panel(..) => None,
        }
    }
    pub fn draw(&mut self, width: usize, most: usize, palette: &Palette, facts: &Facts) -> Sheet {
        match self {
            Dialog::List(list) => list.draw(width, most, palette),
            Dialog::Models(title, models) => models.draw(title, width, palette),
            Dialog::Keys(keys) => keys.draw(width, palette),
            Dialog::Panel(panel, scroll) => {
                let lines = crate::transcript::text_lines(&facts.panel(*panel), width, 4, true, palette);
                let room = most.saturating_sub(2).max(1);
                *scroll = (*scroll).min(lines.len().saturating_sub(room));
                let mut sheet = Sheet::default();
                let more = if lines.len() > room { "↑/↓ scroll · " } else { "" };
                sheet.lines = lines.into_iter().skip(*scroll).take(room).collect();
                sheet.say(palette, &[]);
                sheet.say(palette, &[(format!("{more}Esc to close"), "DIM")]);
                sheet
            }
        }
    }
}

impl List {
    fn done(&self, n: usize) -> Done {
        Done::Item(self.what.clone(), self.items[n].clone())
    }
}

impl Answer {
    pub fn allows(&self) -> bool {
        self.allows
    }
    pub fn params(&self) -> Value {
        json!({"request_id": self.request, "option_id": self.option, "edited_input": self.edited,
               "message": self.message, "answers": self.answers})
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn press(code: KeyCode) -> KeyEvent {
        KeyEvent::new(code, KeyModifiers::NONE)
    }
    fn ask(value: Value) -> Ask {
        Ask::new(serde_json::from_value(value).unwrap(), false)
    }
    fn keys(ask: &mut Ask, keys: &str) -> Option<Answer> {
        keys.chars().fold(None, |_, c| ask.key(&press(if c == '\n' { KeyCode::Enter } else { KeyCode::Char(c) })))
    }
    fn options() -> Value {
        json!([{"id": "y", "label": "Yes", "kind": "allow_once"}, {"id": "n", "label": "No", "kind": "deny"}])
    }

    #[test]
    fn an_answer_takes_the_edited_input_only_with_a_yes() {
        let request = json!({"request_id": "r", "kind": "command", "title": "Run", "options": options(),
                             "can_edit_input": true, "edit_text": "ls", "input": {"command": "ls"}});
        let mut yes = ask(request.clone());
        let answer = keys(&mut yes, "e -a\n1").unwrap();
        assert_eq!((answer.option.as_str(), answer.edited), ("y", json!("ls -a")));
        let mut no = ask(request);
        let answer = keys(&mut no, "e -a\n2").unwrap();
        assert_eq!((answer.option.as_str(), answer.edited), ("n", Value::Null));
    }

    #[test]
    fn an_edited_input_that_is_no_json_is_not_kept() {
        let mut a = ask(json!({"request_id": "r", "options": options(), "can_edit_input": true, "input": {"a": 1}}));
        keys(&mut a, "e}\n");
        assert!(a.typing() && a.error.starts_with("Not kept"));
    }

    #[test]
    fn questions_are_asked_one_by_one_and_answered_together() {
        let mut a = ask(json!({"request_id": "r", "kind": "question", "options": options(), "questions": [
            {"id": "q1", "text": "Which?", "multi_select": true, "allow_text": false,
             "options": [{"label": "a"}, {"label": "b"}, {"label": "c"}]},
            {"id": "q2", "text": "Name?", "allow_text": true, "options": [{"label": "x"}]}]}));
        assert!(keys(&mut a, "13\n").is_none());
        let answer = keys(&mut a, "2mine\n").unwrap();
        let said = answer.answers.unwrap();
        assert_eq!((said["q1"].clone(), said["q2"].clone()), (vec!["a".into(), "c".into()], vec!["mine".into()]));
        assert_eq!(answer.option, "y");
    }

    #[test]
    fn escape_goes_back_from_typing_and_refuses_otherwise() {
        let mut a = ask(json!({"request_id": "r", "options": options(), "can_add_message": true}));
        keys(&mut a, "mwait");
        assert!(a.escape().is_none() && !a.typing());
        assert_eq!(a.escape().unwrap().option, "n");
        keys(&mut a, "m");
        assert_eq!(keys(&mut a, "use tabs\n").unwrap().message.as_deref(), Some("use tabs"));
    }

    fn models() -> Models {
        let model = |id: &str, label: &str, efforts: &[&str]| ModelChoice {
            id: id.into(),
            label: label.into(),
            efforts: efforts.iter().map(|e| e.to_string()).collect(),
            ..Default::default()
        };
        let one = vec![
            model("s62", "GPT-6.2 Sol", &["low", "high"]),
            model("s61", "GPT-6.1 Sol", &[]),
            model("l6", "GPT-6 Luna", &[]),
        ];
        let two = vec![model("o", "Opus 5.5", &[])];
        Models::new(vec![
            AgentColumn {
                agent: "codex".into(),
                models: one,
                model: Some("s62".into()),
                here: true,
                ..Default::default()
            },
            AgentColumn { agent: "claude".into(), models: two, ..Default::default() },
        ])
        .unwrap()
    }

    #[test]
    fn the_model_picker_hides_older_versions_and_finds_a_model_by_its_name() {
        let mut m = models();
        let labels = |m: &Models| {
            (0..m.columns[0].len()).filter_map(|n| m.columns[0].model(n)).map(|m| m.id.clone()).collect::<Vec<_>>()
        };
        assert_eq!(labels(&m), ["s62", "l6"]);
        m.key(&press(KeyCode::Right));
        let picked = m.pick().unwrap();
        assert_eq!((picked.model.as_deref(), picked.effort.as_deref()), (Some("s62"), Some("low")));
        "opus".chars().for_each(|c| drop(m.key(&press(KeyCode::Char(c)))));
        let picked = m.pick().unwrap();
        assert_eq!((picked.agent.as_str(), picked.model.as_deref()), ("claude", Some("o")));
    }

    #[test]
    fn the_older_models_open_behind_their_row() {
        let mut m = models();
        m.key(&press(KeyCode::Up));
        assert!(m.pick().is_none());
        m.key(&press(KeyCode::Down));
        assert_eq!(m.pick().unwrap().model.as_deref(), Some("s61"));
    }

    #[test]
    fn a_click_picks_what_is_drawn_there() {
        let mut list = List::new(What::Mode, "T", vec![Item::new("a", "A", ""), Item::new("b", "B", "")], None);
        list.note = "n".into();
        let mut dialog = Dialog::List(list);
        let sheet = dialog.draw(40, 20, &Palette::default(), &Facts::default());
        let (line, _, spot) = sheet.spots[1].clone();
        assert!(sheet.lines[line].text().contains("B"));
        assert!(matches!(dialog.click(spot), Some(Done::Item(What::Mode, item)) if item.id == "b"));
    }

    #[test]
    fn pairs_of_models_come_last_and_the_default_first() {
        let model = |id: &str, label: &str| ModelChoice { id: id.into(), label: label.into(), ..Default::default() };
        let (now, _) =
            arrange(vec![model("d", "Neon"), model("o", "Orchestrator: Neon, Carbon"), model("c", "Carbon")]);
        assert_eq!(now.iter().map(|m| m.id.as_str()).collect::<Vec<_>>(), ["d", "c", "o"]);
    }
}
