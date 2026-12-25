//! The chat on `/private`, with a model on this PC. As on the screen for keys, what is written goes to abc by calls of
//! its own and nowhere else: not into the agent's conversation, the history or the guess. What comes back is the answer
//! to `private_next`, never an event.

use crate::contract;
use crate::dialog::{Ask, SEEN, Sheet};
use crate::editor::Editor;
use crate::prompt;
use crate::rows::Painter;
use crate::style::Palette;
use crossterm::event::{KeyCode, KeyEvent, KeyModifiers};
use serde::Deserialize;
use serde_json::json;
use std::time::Instant;

const BOX_ROWS: usize = 8;
const COLOUR: &str = "SHELL";
const ABOUT: &str = "Write here what should not leave this PC: keys, passwords, letters. The model runs on the PC itself. It \
    can read the files of this folder, put a value into .env, keep a key, set a Windows variable, change or make a file, \
    and calculate. You see each change before it is made.\nYour agent sees nothing of this chat, and abc forgets it \
    when it closes.";

/// What came of the model: a part of its answer, something it did, a change it asks about, or the end of its turn.
#[derive(Deserialize, Default)]
#[serde(default)]
pub struct Piece {
    kind: String,
    text: String,
    id: u64,
    title: String,
    lines: Vec<String>,
    warn: String,
}

/// What the user wants of abc.
#[derive(Debug, PartialEq)]
pub enum Wish {
    Say(String),
    Answer(u64, bool),
    Stop,
    Clear,
}

pub struct Chat {
    pub painter: Painter,
    pub editor: Editor,
    /// The change it asks about.
    pub ask: Option<(u64, Ask)>,
    /// When its turn began.
    pub since: Option<Instant>,
    /// A call for what comes next is with abc.
    pub waits: bool,
    /// The model is being started.
    pub starts: bool,
    pub used: bool,
    /// The last key that went into the box: who still writes does not answer a question that comes up meanwhile.
    typed: Option<Instant>,
    stopping: bool,
    row: Option<u64>, // the answer being written
    model: String,
    trouble: String, // why the model does not start
}

impl Chat {
    pub fn new() -> Chat {
        let mut painter = Painter::new("", false);
        painter.notice(ABOUT);
        Chat {
            painter,
            editor: Editor::default(),
            ask: None,
            since: None,
            waits: false,
            starts: false,
            used: false,
            typed: None,
            stopping: false,
            row: None,
            model: String::new(),
            trouble: String::new(),
        }
    }

    pub fn key(&mut self, key: &KeyEvent) -> Option<Wish> {
        let writes = self.typed.is_some_and(|at| at.elapsed() < SEEN);
        if let Some((_, ask)) = self.ask.as_mut().filter(|(_, ask)| ask.seen() && !writes) {
            let yes = ask.key(key)?.allows();
            return self.answered(yes);
        }
        self.typed = Some(Instant::now());
        if key.code != KeyCode::Enter || key.modifiers.intersects(KeyModifiers::SHIFT | KeyModifiers::CONTROL) {
            prompt::edit(&mut self.editor, *key);
            return None;
        }
        let text = self.editor.text.trim().to_string();
        if text.is_empty() || self.since.is_some() {
            return None; // it stays written until the answer is there
        }
        self.editor = Editor::default(); // with what it could undo
        if text == "/clear" {
            let (model, waits) = (std::mem::take(&mut self.model), self.waits);
            *self = Chat { model, waits, ..Chat::new() };
            return Some(Wish::Clear);
        }
        self.painter.user(&text);
        self.painter.view.follow();
        (self.since, self.used, self.stopping) = (Some(Instant::now()), true, false);
        Some(Wish::Say(text))
    }

    /// As if the question had been on the screen for a while, and nothing typed.
    #[cfg(test)]
    pub fn look(&mut self) {
        self.typed = None;
        self.ask.iter_mut().for_each(|(_, ask)| ask.look());
    }

    pub fn click(&mut self, spot: usize) -> Option<Wish> {
        let (_, ask) = self.ask.as_mut().filter(|(_, ask)| ask.seen())?;
        let yes = ask.click(spot)?.allows();
        self.answered(yes)
    }

    fn answered(&mut self, yes: bool) -> Option<Wish> {
        self.ask.take().map(|(id, _)| Wish::Answer(id, yes))
    }

    /// Esc: no to a change, or an end to the answer; None when the screen closes.
    pub fn back(&mut self) -> Option<Wish> {
        if self.ask.is_some() {
            return self.answered(false);
        }
        (self.since.is_some() && !std::mem::replace(&mut self.stopping, true)).then_some(Wish::Stop)
    }

    /// What came. Whether there is more to come.
    pub fn have(&mut self, pieces: Vec<Piece>) -> bool {
        self.waits = false;
        for piece in pieces {
            if piece.kind == "text" {
                self.trouble.clear(); // it answers, so it did start
                match self.row {
                    Some(row) => self.painter.view.add(row, &piece.text),
                    None => self.row = Some(self.painter.answer(&self.model, COLOUR, &piece.text)),
                }
                continue;
            }
            self.row = None;
            match piece.kind.as_str() {
                "did" => self.painter.notice(&piece.text),
                "ask" => self.ask = Some((piece.id, question(&piece))),
                _ => {
                    (self.since, self.ask) = (None, None);
                    if !piece.text.is_empty() {
                        self.painter.notice(&piece.text);
                    }
                }
            }
        }
        self.since.is_some()
    }

    /// The model is there, or why it is not.
    pub fn ready(&mut self, model: Result<&str, &str>) {
        self.starts = false;
        match model {
            Ok(model) => (self.model, self.trouble) = (model.into(), String::new()),
            Err(why) => self.trouble = why.into(),
        }
    }

    /// abc did not take the message: it comes back.
    pub fn refused(&mut self, text: &str, why: &str) {
        self.since = None;
        self.painter.error(why);
        if self.editor.text.is_empty() {
            self.editor.set(text);
        }
    }

    pub fn draw(&mut self, width: usize, most: usize, palette: &Palette) -> Sheet {
        if let Some((_, ask)) = &mut self.ask {
            return Sheet { colour: Some(COLOUR), ..ask.draw(width, most, palette) };
        }
        let mut sheet = Sheet { colour: Some(COLOUR), ..Sheet::default() };
        let with = if self.model.is_empty() { "a model" } else { &self.model };
        sheet.say(palette, &[(format!("Private: chat with {with} on this PC"), "SHELL b")]);
        if !self.trouble.is_empty() {
            sheet.words(palette, &self.trouble, "ERROR", 0, width);
        } else if self.starts {
            sheet.say(palette, &[("It is starting. You can write already.".into(), "DIM")]);
        }
        sheet.say(palette, &[]);
        let lines = self.editor.layout(width, BOX_ROWS);
        sheet.editor = Some((sheet.lines.len(), lines));
        sheet.lines.resize_with(sheet.lines.len() + lines + 1, Default::default);
        let hint = match (self.since.is_some(), self.used) {
            (true, _) => "Esc to stop it · Tab for your keys",
            (_, true) => "Enter to send · /clear to forget it all · Tab for your keys · Esc to close",
            _ => "Enter to send · Tab for your keys · Esc to close",
        };
        sheet.say(palette, &[(hint.into(), "DIM")]);
        sheet
    }
}

fn question(piece: &Piece) -> Ask {
    let request = json!({"kind": "change", "heading": piece.title, "about": piece.warn, "detail": piece.lines.join("\n"),
        "question": "Do it?", "options": [{"id": "yes", "label": "Yes", "kind": "allow_once"},
                                          {"id": "no", "label": "No", "kind": "deny"}]});
    Ask::new(contract::shaped(request), false)
}
