//! The window's state: what the events change, what the keys do, and how it is drawn.

use crate::contract::{self, Event, Hello, Incoming, SessionReady};
use crate::editor::Editor;
use crate::rows::{Painter, short_path};
use crate::scene::Scene;
use crate::style::{Ln, Palette, Run};
use crate::theme::{NO_SCENE, Skin, Themes};
use crate::transcript::{Art, Part, Transcript, WHEEL, text_lines};
use crossterm::event::{KeyCode, KeyEvent, KeyModifiers, MouseEvent, MouseEventKind};
use ratatui::Frame;
use ratatui::layout::Rect;
use ratatui::style::Style;
use serde_json::{Value, json};
use std::collections::HashMap;
use std::sync::mpsc::Sender;
use std::time::{Duration, Instant};
use unicode_width::UnicodeWidthStr;

const SCENE_FRAME: Duration = Duration::from_millis(50);
const WORK_FRAME: Duration = Duration::from_millis(120);
/// A second Esc or Ctrl+C counts within this long.
const TWICE: Duration = Duration::from_secs(2);
const PROMPT_MOST: usize = 10;
const POINTER: &str = "❯ ";
const PLACEHOLDER: &str = "Try \"explain how this project is laid out\"";
/// How far the working word's bright spot goes in a frame, in letters.
const SHIMMER: f32 = 1.4;

pub struct App {
    themes: Themes,
    skin: Skin,
    scene: Option<Scene>,
    hello: Option<Hello>,
    session: SessionReady,
    context_left: Option<u8>,
    transcript: Transcript,
    painter: Painter,
    editor: Editor,
    turn: Option<Instant>,
    queue: Vec<String>,
    frame: usize, // of the working line and the header's picture
    due: Instant, // when the next frame of what moves is
    last_esc: Option<Instant>,
    last_ctrl_c: Option<Instant>,
    flash: Option<(String, Instant)>,
    calls: u64,
    sent: HashMap<u64, String>, // messages on their way, by their call: a refused one comes back to the prompt
    link: Sender<String>,
    pub quit: bool,
}

impl App {
    pub fn new(link: Sender<String>) -> App {
        let themes = Themes::read();
        App {
            skin: themes.skin(None, Some(NO_SCENE), 0),
            themes,
            scene: None,
            hello: None,
            session: SessionReady::default(),
            context_left: None,
            transcript: Transcript::default(),
            painter: Painter::default(),
            editor: Editor::default(),
            turn: None,
            queue: Vec::new(),
            frame: 0,
            due: Instant::now(),
            last_esc: None,
            last_ctrl_c: None,
            flash: None,
            calls: 0,
            sent: HashMap::new(),
            link,
            quit: false,
        }
    }

    fn call(&mut self, method: &str, params: Value) -> u64 {
        self.calls += 1;
        // the link is gone only when abc is, and then the window closes by itself
        let _ = self.link.send(contract::call(self.calls, method, params));
        self.calls
    }

    // --- what abc says ---

    pub fn hear(&mut self, incoming: Incoming) {
        match incoming {
            Incoming::Event(event) => self.event(event),
            Incoming::Refused(id, why) => {
                self.painter.error(&mut self.transcript, &why);
                if let Some(text) = self.sent.remove(&id).filter(|_| self.editor.text.is_empty()) {
                    self.editor.set(&text);
                }
            }
        }
    }

    fn event(&mut self, event: Event) {
        let to = &mut self.transcript;
        match event {
            Event::Hello(hello) => {
                let saved = &hello.settings;
                self.skin = self.themes.skin(saved.theme.as_deref(), saved.scene.as_deref(), hello.hour);
                self.scene = self.skin.scene.as_ref().and_then(|(look, focus)| Scene::of(look, *focus));
                self.painter.cwd = hello.cwd.clone();
                self.hello = Some(hello);
                if self.scene.is_some() {
                    self.painter.row(to, vec![Part::Scene]);
                }
                self.painter.row(to, vec![Part::Head(Vec::new())]);
                self.head();
            }
            Event::SessionReady(ready) => {
                self.session = *ready;
                self.painter.cwd = self.session.cwd.clone();
                self.head();
            }
            Event::SessionHistory { turns, older } => {
                self.still();
                let to = &mut self.transcript;
                if older {
                    self.painter.notice(to, "Older turns of this session are not shown.");
                }
                for turn in turns {
                    for entry in turn.entries {
                        if entry.kind.is_empty() {
                            self.painter.user(to, entry.text.as_deref().unwrap_or_default());
                        } else {
                            self.painter.paint(to, &entry);
                        }
                    }
                    end_turn(&mut self.painter, to, &turn.status, turn.error.as_deref());
                }
            }
            Event::TurnStarted {} => {
                self.still();
                (self.turn, self.due) = (Some(Instant::now()), Instant::now() + WORK_FRAME);
            }
            Event::Activity { event } => self.painter.paint(to, &event),
            Event::TurnEnded { status, error } => {
                end_turn(&mut self.painter, to, &status, error.as_deref());
                self.turn = None;
                if !self.queue.is_empty() {
                    let next = self.queue.remove(0);
                    self.send(next);
                }
            }
            Event::SessionEnded { reason, error } => {
                self.turn = None;
                let why = error.unwrap_or_else(|| format!("The session ended ({reason})."));
                self.painter.error(to, &why);
            }
            Event::UsageUpdated { context_used: Some(used), context_size: Some(size) } if size > 0.0 => {
                self.context_left = Some((100.0 - used * 100.0 / size).clamp(0.0, 100.0).round() as u8);
            }
            Event::UsageUpdated { .. } => {}
            Event::StateChanged { model, effort, mode } => {
                let now = &mut self.session;
                now.model = model.or(now.model.take());
                now.effort = effort.or(now.effort.take());
                now.mode = mode.or(now.mode.take());
                self.head();
            }
            Event::CallFailed { message } => self.painter.error(to, &message),
            Event::Notice { text } => self.painter.notice(to, &text),
        }
    }

    fn model(&self) -> String {
        let model = self.session.model.as_deref().unwrap_or_default();
        self.session.capabilities.models.iter().find(|m| m.id == model).map_or(model, |m| &m.label).to_string()
    }

    /// The header says what the session runs on.
    fn head(&mut self) {
        let Some(hello) = &self.hello else { return };
        let cwd = if self.session.cwd.is_empty() { &hello.cwd } else { &self.session.cwd };
        let inside = short_path(cwd, &hello.home);
        let folder = if inside == *cwd { inside } else { format!("~/{inside}") };
        let effort = self.session.effort.as_ref().map(|e| format!("{e} effort"));
        let agent = words([Some(self.session.orchestrator.clone()), self.session.version.clone()], " ");
        let lines = vec![
            vec![("abc".into(), "TEXT b"), (format!(" v{}", hello.version), "DIM")],
            vec![(words([Some(self.model()), effort, Some(agent)], " · "), "DIM")],
            vec![(folder, "DIM")],
        ];
        self.transcript.set_head(lines);
    }

    fn send(&mut self, text: String) {
        self.painter.user(&mut self.transcript, &text);
        self.transcript.to_end();
        let id = self.call("send", json!({"text": text}));
        self.sent.clear(); // the one before was taken: this one is sent after its turn
        self.sent.insert(id, text);
    }

    /// The opening scene stands still from here on.
    fn still(&mut self) {
        if let Some(scene) = &mut self.scene {
            scene.moving = false;
        }
    }

    // --- what moves by itself ---

    /// When the next frame of something that moves is due; None when nothing does.
    pub fn next_frame(&self) -> Option<Instant> {
        let flash = self.flash.as_ref().map(|(_, until)| *until);
        let plays = self.scene.as_ref().is_some_and(|s| s.moving) && self.transcript.art_shows();
        (self.turn.is_some() || plays).then_some(self.due).into_iter().chain(flash).min()
    }

    pub fn advance(&mut self, now: Instant) {
        self.flash.take_if(|(_, until)| *until <= now);
        if now < self.due {
            return;
        }
        self.frame += 1;
        let step = match &mut self.scene {
            Some(scene) if scene.moving => {
                scene.step();
                SCENE_FRAME
            }
            _ => WORK_FRAME,
        };
        // the next one by the clock, not by when this one came, so the motion is even; late ones are let go
        self.due = (self.due + step).max(now);
    }

    // --- what the user does ---

    /// `pasted`: the key came in a burst no hand types, so an Enter in it is a line break of a pasted text.
    pub fn key(&mut self, key: KeyEvent, pasted: bool) {
        self.still();
        let held = |m| key.modifiers.contains(m);
        let (ctrl, alt, shift) = (held(KeyModifiers::CONTROL), held(KeyModifiers::ALT), held(KeyModifiers::SHIFT));
        let e = &mut self.editor;
        match key.code {
            // Ctrl and Alt together are AltGr when what they give is no plain letter
            KeyCode::Char(c) if ctrl == alt && !(ctrl && c.is_ascii_alphanumeric()) => {
                e.insert(c.encode_utf8(&mut [0; 4]));
            }
            KeyCode::Enter if pasted || shift || ctrl => e.insert("\n"),
            KeyCode::Char('j') if ctrl => e.insert("\n"),
            KeyCode::Enter if !alt => self.enter(),
            KeyCode::Backspace if ctrl || alt => e.delete_to(e.word_left(e.at)),
            KeyCode::Backspace => e.delete_to(e.left(e.at)),
            KeyCode::Delete if ctrl => e.delete_to(e.word_right(e.at)),
            KeyCode::Delete => e.delete_to(e.right(e.at)),
            KeyCode::Char('w') if ctrl => e.delete_to(e.word_left(e.at)),
            KeyCode::Char('u') if ctrl => e.delete_to(e.line_start(e.at)),
            KeyCode::Char('k') if ctrl => e.delete_to(e.line_end(e.at)),
            KeyCode::Char('z') if ctrl => e.undo(),
            KeyCode::Char('y') if ctrl => e.redo(),
            KeyCode::Left if ctrl || alt => e.go(e.word_left(e.at), shift),
            KeyCode::Right if ctrl || alt => e.go(e.word_right(e.at), shift),
            KeyCode::Left => e.go(e.left(e.at), shift),
            KeyCode::Right => e.go(e.right(e.at), shift),
            KeyCode::End if ctrl => self.transcript.to_end(),
            KeyCode::Home => e.go(e.line_start(e.at), shift),
            KeyCode::End => e.go(e.line_end(e.at), shift),
            KeyCode::Char('a') if ctrl => e.go(e.line_start(e.at), false),
            KeyCode::Char('e') if ctrl => e.go(e.line_end(e.at), false),
            KeyCode::Up => _ = e.vertical(-1, shift),
            KeyCode::Down => _ = e.vertical(1, shift),
            KeyCode::PageUp => self.transcript.page(-1),
            KeyCode::PageDown => self.transcript.page(1),
            KeyCode::Char('o') if ctrl => self.painter.expand(&mut self.transcript, !self.painter.expanded),
            KeyCode::Char('c') if ctrl => self.ctrl_c(),
            KeyCode::Esc => self.escape(),
            _ => {}
        }
    }

    fn enter(&mut self) {
        if self.editor.text.trim().is_empty() {
            return;
        }
        let text = self.editor.take();
        if self.turn.is_some() {
            self.queue.push(text);
        } else {
            self.send(text);
        }
    }

    fn escape(&mut self) {
        let again = self.last_esc.replace(Instant::now()).is_some_and(|t| t.elapsed() < TWICE);
        if self.turn.is_some() {
            self.call("interrupt", json!({}));
        } else if !self.editor.text.is_empty() {
            if again {
                self.editor.set("");
            } else {
                self.say("Press Esc again to clear");
            }
        }
    }

    fn ctrl_c(&mut self) {
        if self.last_ctrl_c.replace(Instant::now()).is_some_and(|t| t.elapsed() < TWICE) {
            self.quit = true;
        } else {
            self.say("Press Ctrl+C again to exit");
        }
    }

    /// A line in the footer for a moment.
    fn say(&mut self, text: &str) {
        self.flash = Some((text.into(), Instant::now() + TWICE));
    }

    pub fn mouse(&mut self, event: MouseEvent) {
        match event.kind {
            MouseEventKind::ScrollUp => self.transcript.scroll(-WHEEL),
            MouseEventKind::ScrollDown => self.transcript.scroll(WHEEL),
            _ => {}
        }
    }

    pub fn coloured(&mut self) {
        self.transcript.coloured();
    }

    // --- drawing ---

    pub fn draw(&mut self, frame: &mut Frame) {
        let area = frame.area();
        let buf = frame.buffer_mut();
        let palette = &self.skin.palette;
        let (left, width) = (area.x, area.width);
        let room = width.saturating_sub(POINTER.width() as u16);
        let lines = self.editor.layout(room as usize, PROMPT_MOST) as u16;

        // from the bottom up: what is there takes its lines, the conversation the rest
        let mut y = area.bottom().saturating_sub(1);
        self.footer(palette, width as usize).draw(buf, left, y, width);
        y = y.saturating_sub(lines + 2);
        let rule = Ln::of(palette.fg("PROMPT_BORDER"), "─".repeat(width as usize));
        rule.draw(buf, left, y, width);
        rule.draw(buf, left, y + lines + 1, width);
        Ln::of(palette.fg("TEXT"), POINTER).draw(buf, left, y + 1, width);
        let cursor = self.editor.draw(buf, Rect::new(left + width - room, y + 1, room, lines), palette);
        if self.editor.text.is_empty() {
            // the cursor stands on the hint's first letter
            let (first, rest) = PLACEHOLDER.split_at(1);
            Ln::of(palette.fg("DIM"), rest).draw(buf, cursor.0 + 1, cursor.1, room.saturating_sub(1));
            Ln::of(Style::new(), first).draw(buf, cursor.0, cursor.1, 1);
        }
        if !self.queue.is_empty() {
            let queued = |t: &String| vec![(format!("  {POINTER}{}", t.replace('\n', " ")), "DIM")];
            let queued: Vec<Vec<Run>> = self.queue.iter().map(queued).collect();
            for line in text_lines(&queued, width as usize, 0, false, palette).iter().rev() {
                y = y.saturating_sub(1);
                line.draw(buf, left, y, width);
            }
        }
        if let Some(since) = self.turn {
            y = y.saturating_sub(2);
            self.working(palette, since).draw(buf, left, y, width);
        }
        y = y.saturating_sub(1);

        let view = Rect::new(left, area.y, width, y.saturating_sub(area.y));
        let scene_rows = self.scene.as_ref().map_or(0, |s| s.rows(width, area.height)) as usize;
        let art = Art { picture: self.skin.picture(self.frame), scene: self.scene.as_ref(), scene_rows };
        self.transcript.layout(view.width, view.height, palette, &art);
        self.transcript.draw(buf, view, palette, &art);
    }

    fn working(&self, palette: &Palette, since: Instant) -> Ln {
        let glyph = &self.skin.glyphs[self.frame % self.skin.glyphs.len()];
        let mut line = Ln::of(palette.fg("BRAND"), format!("{glyph} "));
        let word = "Working…";
        let spot = (self.frame as f32 * SHIMMER) % (word.width() as f32 + 8.0) - 4.0;
        for (n, c) in word.chars().enumerate() {
            let bright = self.skin.scene.is_some() && (n as f32 - spot).abs() < 1.5;
            line.push(palette.fg(if bright { "BRAND_SHIMMER" } else { "BRAND" }), c.encode_utf8(&mut [0; 4]));
        }
        line.push(palette.fg("DIM"), &format!(" ({}s · esc to interrupt)", since.elapsed().as_secs()));
        line
    }

    fn footer(&self, palette: &Palette, width: usize) -> Ln {
        let modes = &self.session.capabilities.modes;
        let mode = self.session.mode.as_deref().unwrap_or_default();
        let label = modes.iter().find(|m| m.id == mode).map_or(mode, |m| &m.label).to_lowercase();
        let label = if label.is_empty() || label == "default" { "manual mode" } else { &label };
        let left = match &self.flash {
            Some((text, _)) => text.clone(),
            None => format!("{label} · ? for shortcuts"),
        };
        let context = self.context_left.map(|n| format!("{n}% context left"));
        let right = words([Some(self.model()), self.session.effort.clone(), context], " · ");
        let gap = width.saturating_sub(4 + left.width() + right.width()).max(2);
        Ln::of(palette.fg("DIM"), format!("  {left}{}{right}", " ".repeat(gap)))
    }
}

/// The words there are, with `between` them.
fn words<const N: usize>(words: [Option<String>; N], between: &str) -> String {
    words.into_iter().flatten().filter(|w| !w.is_empty()).collect::<Vec<_>>().join(between)
}

fn end_turn(painter: &mut Painter, to: &mut Transcript, status: &str, error: Option<&str>) {
    let stopped = status == "interrupted";
    painter.close(to, if stopped { "Interrupted" } else { "No result" });
    if let Some(error) = error {
        painter.error(to, error);
    } else if stopped {
        painter.notice(to, "Interrupted");
    }
}
