//! `/private`: the screen the user keeps their keys on. What is typed or pasted here goes to abc by a call of its own
//! and nowhere else: not into the conversation, the history or the guess. It shows as dots, but for a key's name.

use crate::dialog::{POINTER, Sheet, in_view, step};
use crate::editor::Editor;
use crate::prompt;
use crate::style::Palette;
use crossterm::event::{KeyCode, KeyEvent, KeyModifiers};
use serde::Deserialize;
use std::ops::Range;

const COLOUR: &str = "SHELL";
const TITLE: &str = "SHELL b";
const BOX_ROWS: usize = 8;
const NAMES_ROWS: usize = 8;

/// What abc answers: the names of the keys there are now, and what there is to say of the last.
#[derive(Deserialize, Default)]
#[serde(default)]
pub struct Kept {
    names: Vec<String>,
    note: String,
}

/// What the user wants of abc.
#[derive(Debug, PartialEq)]
pub enum Wish {
    /// With the name typed for it, when the text has none.
    Keep(String, String),
    Remove(String),
    /// The key an agent asked for, with the id of its question.
    Give(String, String),
}

/// A key an agent needs.
struct Need {
    question: String,
    name: String,
    about: String,
}

#[derive(Default)]
pub struct Keys {
    pub editor: Editor,
    /// A key pasted alone, while its name is typed.
    value: Option<String>,
    /// What went to abc, until it answers: it comes back when it is refused.
    sent: Option<(String, String)>,
    names: Vec<String>,
    need: Option<Need>,
    /// The name the arrows are on, and whether Delete was pressed on it.
    at: Option<usize>,
    sure: bool,
    note: String,
    refused: bool,
}

/// What was typed after `/private`, when a text is that command.
pub fn after_private(text: &str) -> Option<&str> {
    let text = text.trim_start();
    let (word, typed) = text.split_once(char::is_whitespace).unwrap_or((text, ""));
    word.eq_ignore_ascii_case("/private").then(|| typed.trim_start())
}

/// How long a line's `NAME=` is, when a value follows it. A key that ends with `=` has no name.
fn named(line: &str) -> Option<usize> {
    let (name, value) = line.split_once('=')?;
    let word = name.trim().strip_prefix("export ").unwrap_or(name.trim()).trim_start();
    let letters = |c: char| c.is_ascii_alphanumeric() || c == '_';
    let is_name = word.chars().all(letters) && word.starts_with(|c: char| !c.is_ascii_digit());
    (is_name && !value.trim().trim_matches('=').is_empty()).then_some(name.len() + 1)
}

/// Whether a text is the lines of an `.env` file: its first one with something in it has a name. Else all of it is a key.
fn is_file(text: &str) -> bool {
    let mut lines = text.lines().filter(|line| !line.trim().is_empty() && !line.trim_start().starts_with('#'));
    let Some((name, first)) = lines.next().and_then(|line| Some((named(line)?, line))) else { return false };
    // a line alone with small and capital letters before its `=` is a connection string, or a key that has one in it
    let has = |letter: fn(char) -> bool| first[..name].trim_start().trim_start_matches("export ").contains(letter);
    lines.next().is_some() || !has(|c| c.is_ascii_lowercase()) || !has(|c| c.is_ascii_uppercase())
}

/// All of a text but the names in it. What stands between quotes over several lines has none.
fn hidden(text: &str) -> Vec<Range<usize>> {
    let (file, mut start, mut open) = (is_file(text), 0, None);
    let line = |line: &str| {
        let from = start;
        start += line.len() + 1;
        let name = if file && open.is_none() { named(line).unwrap_or(0) } else { 0 };
        let mut value = line[name..].trim_start();
        if name > 0 {
            open = value.chars().next().filter(|c| matches!(c, '"' | '\''));
            value = &value[open.map_or(0, char::len_utf8)..];
        }
        if open.is_some_and(|quote| closes(value, quote)) {
            open = None;
        }
        from + name..from + line.len()
    };
    text.split('\n').map(line).collect()
}

/// The same for a key an agent asked for: only that key's own name shows, as any other may be a part of the key.
fn hidden_but(name: &str, text: &str) -> Vec<Range<usize>> {
    let shows = named(text).filter(|&end| {
        let word = text[..end - 1].trim();
        word.strip_prefix("export ").unwrap_or(word).trim_start().eq_ignore_ascii_case(name)
    });
    std::iter::once(shows.unwrap_or(0)..text.len()).collect()
}

/// Whether the quote stands in the text, other than after a `\` between double ones.
fn closes(text: &str, quote: char) -> bool {
    let mut escaped = false;
    text.chars().any(|c| {
        let here = c == quote && !escaped;
        escaped = c == '\\' && quote == '"' && !escaped;
        here
    })
}

impl Keys {
    pub fn new(text: &str) -> Keys {
        let mut keys = Keys::default();
        keys.editor.set(text);
        keys
    }

    /// For one key an agent asked for: `about` says where it goes.
    pub fn needed(question: &str, name: &str, about: &str) -> Keys {
        let need = Need { question: question.into(), name: name.into(), about: about.into() };
        Keys { need: Some(need), ..Keys::default() }
    }

    /// The question of the agent's it is open for.
    pub fn question(&self) -> Option<&str> {
        self.need.as_ref().map(|need| need.question.as_str())
    }

    /// Whether the key the agent asked for is on its way to abc.
    pub fn gives(&self) -> bool {
        self.need.is_some() && self.sent.is_some()
    }

    pub fn key(&mut self, key: &KeyEvent) -> Option<Wish> {
        let sure = std::mem::take(&mut self.sure);
        let empty = self.editor.text.is_empty() && self.value.is_none();
        match key.code {
            KeyCode::Enter if !key.modifiers.intersects(KeyModifiers::SHIFT | KeyModifiers::CONTROL) => {
                return self.keep();
            }
            KeyCode::Up | KeyCode::Down if empty && !self.names.is_empty() => match &mut self.at {
                Some(at) => step(at, self.names.len(), key.code == KeyCode::Down),
                None => self.at = Some(if key.code == KeyCode::Down { 0 } else { self.names.len() - 1 }),
            },
            KeyCode::Delete if empty => {
                let name = self.at.and_then(|at| self.names.get(at))?.clone();
                if sure {
                    return Some(Wish::Remove(name));
                }
                self.sure = true;
            }
            _ => {
                self.at = None;
                prompt::edit(&mut self.editor, *key);
            }
        }
        None
    }

    pub fn paste(&mut self, text: &str) {
        (self.at, self.sure) = (None, false);
        let is_name = text.trim().chars().all(|c| c.is_ascii_uppercase() || c.is_ascii_digit() || c == '_');
        if let Some(value) = self.value.take_if(|_| !is_name) {
            self.editor.set(&format!("{value}\n")); // more of the key, and no name: it would show
        }
        self.editor.insert(text);
    }

    fn keep(&mut self) -> Option<Wish> {
        if self.editor.text.trim().is_empty() || self.sent.is_some() {
            return None;
        }
        self.note.clear();
        let text = self.editor.text.clone();
        self.editor = Editor::default(); // with what it could undo
        if let Some(need) = &self.need {
            self.sent = Some((text.clone(), String::new()));
            return Some(Wish::Give(need.question.clone(), text));
        }
        let sent = match self.value.take() {
            Some(value) => (value, text.trim().to_string()),
            None if is_file(&text) => (text, String::new()),
            None => {
                if text.lines().any(|line| named(line).is_some()) {
                    (self.note, self.refused) =
                        ("All of it is taken as the key, what stands before the = too.".into(), false);
                }
                self.value = Some(text);
                return None;
            }
        };
        self.sent = Some(sent.clone());
        Some(Wish::Keep(sent.0, sent.1))
    }

    /// Esc: back from the name to the key, or false when the screen closes.
    pub fn back(&mut self) -> bool {
        let Some(value) = self.value.take() else { return false };
        self.editor.set(&value);
        true
    }

    pub fn click(&mut self, spot: usize) {
        (self.at, self.sure) = (Some(spot), false);
    }

    /// abc's answer, to a key that was sent or to anything else.
    pub fn have(&mut self, kept: Kept, sent: bool) {
        (self.names, self.at, self.sure) = (kept.names, None, false);
        if sent {
            self.sent = None;
        }
        if !kept.note.is_empty() {
            (self.note, self.refused) = (kept.note, false);
        }
    }
    pub fn refuse(&mut self, why: &str, sent: bool) {
        (self.note, self.refused) = (why.to_string(), true);
        let Some((text, name)) = self.sent.take_if(|_| sent) else { return };
        if !self.editor.text.is_empty() || self.value.is_some() {
            return; // the next one is written already
        }
        if name.is_empty() {
            self.editor.set(&text);
        } else {
            self.value = Some(text);
            self.editor.set(&name);
        }
    }

    pub fn draw(&mut self, width: usize, palette: &Palette) -> Sheet {
        let mut sheet = Sheet { colour: Some(COLOUR), ..Sheet::default() };
        let title = self.need.as_ref().map(|need| format!("Private: {} for your agent", need.name));
        sheet.say(palette, &[(title.unwrap_or("Private: keys for your agents' commands".into()), TITLE)]);
        let about = if let Some(need) = &self.need {
            sheet.words(palette, &need.about, "TEXT", 0, width);
            "Paste the key alone. It shows as dots, and your agent hears only that it is there."
        } else if self.value.is_some() {
            "What is this key called? Your agents ask for it by this name, such as GITHUB_TOKEN."
        } else {
            "Paste NAME=VALUE, the lines of an .env file, or only the key. It goes into Windows' encrypted store, and not to \
             your agent, which learns the name alone. You are asked before a command gets it."
        };
        sheet.words(palette, about, "DIM", 0, width);
        sheet.say(palette, &[]);
        self.editor.hidden = match &self.need {
            Some(need) => hidden_but(&need.name, &self.editor.text),
            None if self.value.is_some() => Vec::new(),
            None => hidden(&self.editor.text),
        };
        let lines = self.editor.layout(width, BOX_ROWS);
        sheet.editor = Some((sheet.lines.len(), lines));
        sheet.lines.resize_with(sheet.lines.len() + lines + 1, Default::default);
        if !self.note.is_empty() {
            sheet.words(palette, &self.note, if self.refused { "ERROR" } else { "TEXT" }, 0, width);
        }
        if !self.names.is_empty() {
            sheet.say(palette, &[("Your keys:".into(), "DIM")]);
        }
        for n in in_view(self.at.unwrap_or(0), self.names.len(), NAMES_ROWS) {
            let here = self.at == Some(n);
            let mark = if here { POINTER } else { "  " };
            let mut runs = vec![(mark.into(), COLOUR), (self.names[n].clone(), if here { COLOUR } else { "TEXT" })];
            if here && self.sure {
                runs.push(("  Delete again to take it out".into(), "WARNING"));
            }
            sheet.row(palette, &runs, n);
        }
        if self.names.len() > NAMES_ROWS {
            sheet.say(palette, &[(format!("  {} in all", self.names.len()), "DIM")]);
        }
        let hint = match (&self.value, self.names.is_empty()) {
            _ if self.need.is_some() => "Enter to give it · Esc to refuse it",
            (Some(_), _) => "Enter to keep it · Esc to go back",
            (None, true) => "Enter to keep it · Tab to chat about it · Esc to close",
            (None, false) => "Enter to keep it · ↑/↓, Delete to take one out · Tab to chat · Esc to close",
        };
        sheet.say(palette, &[(hint.into(), "DIM")]);
        sheet
    }
}
