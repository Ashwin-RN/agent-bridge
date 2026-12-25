//! The window's state: what the events change, what the keys and the mouse do, and how it is drawn.
//!
//! One place has the keyboard at a time, in this order: what the agent asks, the dialog the user opened, the rows of
//! the tasks, the prompt.

mod draw;
#[cfg(test)]
mod tests;

use crate::contract::{
    self, ApprovalRequested, Event, Hello, Incoming, SessionInfo, SessionList, SessionReady, TaskUpdated,
};
use crate::dialog::{Answer, Ask, Dialog, Done, Item, List, Models, Picked, What};
use crate::facts::{Facts, Panel, clock, span};
use crate::keys::{self, Keys, Wish};
use crate::private::{self, Chat};
use crate::prompt::{Act, Prompt};
use crate::rows::{Painter, short_path};
use crate::scene::Scene;
use crate::settings;
use crate::tasks::Tasks;
use crate::theme::{NO_SCENE, Skin, Themes};
use crate::transcript::{Art, Part, Transcript, WHEEL};
use crate::vim::Vim;
use chrono::{Local, TimeDelta, Timelike};
use crossterm::event::{KeyCode, KeyEvent, KeyModifiers, MouseButton, MouseEvent, MouseEventKind};
use draw::Hit;
use ratatui::layout::{Position, Rect};
use serde_json::{Value, json};
use std::collections::{HashMap, VecDeque};
use std::sync::mpsc::Sender;
use std::time::{Duration, Instant};

const SCENE_FRAME: Duration = Duration::from_millis(50);
const WORK_FRAME: Duration = Duration::from_millis(120);
/// The running tasks' times.
const TASK_FRAME: Duration = Duration::from_secs(1);
/// A second Esc or Ctrl+C counts within this long.
const TWICE: Duration = Duration::from_secs(2);
/// The item of the session list that asks for more of them.
const MORE: &str = "\0more";
const PICK: &str = "Select model";
const PICK_ANOTHER: &str = "Select another agent and model";

/// The commands the window runs itself, when nothing is typed after them.
const OWN: [(&str, &str); 11] = [
    ("model", "Choose the agent, its model and effort"),
    ("effort", "Choose the reasoning effort"),
    ("mode", "Choose the permission mode"),
    ("help", "Keys and commands"),
    ("exit", "Leave abc"),
    ("tasks", "Sub-agents and background tasks: open one or stop it"),
    ("status", "The session: its id, folder, model, context and limits"),
    ("usage", "Context, limits and the last turn's tokens, with the limits read now"),
    ("mcp", "The session's MCP servers and their states"),
    ("config", "abc's settings"),
    ("private", "Keep keys that your agents' commands can use and your agents never see"),
];
/// The commands abc (Python) runs.
const ABCS: [(&str, &str); 7] = [
    ("clear", "Clear the conversation and start a fresh session"),
    ("update", "Install newer versions of Claude Code and Codex when this window closes"),
    ("install", "The same as /update"),
    ("jobs", "Which model each kind of sub-agent job goes to, and giving one another: /jobs edit terra"),
    ("fast", "The agent's faster tier, where it offers one: on or off for this session"),
    ("ask", "Ask four free models of different makers one question: /ask Which cases does this miss? @file"),
    ("rc", "Put this chat on your phone, through Discord; /rc off takes it off and deletes it there"),
];
const RESUME: (&str, &str) = ("resume", "Open a saved session of this folder");

/// What an answer from abc is waited for.
enum Asked {
    /// The message comes back to the prompt when it is refused.
    Message(String),
    /// One for this task (`Task::waiting`).
    ToTask(String, String),
    Agents(&'static str),
    Files,
    Counts,
    Limits,
    /// To stop this task.
    Stop(String),
    /// With the path it was pasted as, and the message it is for (`Prompt::message`).
    Image(String, usize),
    /// An approval's answer, after which this is sent.
    Note(String),
    /// The settings, once this one is saved.
    Saved(String),
    /// The names of the keys, and whether a key was sent with it.
    Keys(bool),
    /// The key an agent asked for, by its question.
    Given(String),
    /// The private chat's model, a message to it, and what comes of it.
    PrivateReady,
    PrivateSaid(String),
    PrivateNext,
}

pub struct App {
    themes: Themes,
    skin: Skin,
    scene: Option<Scene>,
    facts: Facts,
    painter: Painter,
    tasks: Tasks,
    answered: Vec<(String, u64)>, // the sub-agents' answers: the task and the row
    prompt: Prompt,
    asks: VecDeque<Ask>,
    dialog: Option<Dialog>,
    later: VecDeque<Dialog>,    // those that came while the screen for keys was open
    left_keys: bool,            // the last Esc closed that screen
    chat: Chat,                 // the private one
    talks: bool,                // that screen, when it is open, shows the chat and not the keys
    sessions: Vec<SessionInfo>, // those in the list, and where the next page starts
    more_sessions: Option<String>,
    working: Option<Instant>,
    resuming: Option<String>, // when abc carries on by itself after a limit, as its line says it
    turn: Option<Instant>,
    queued: Vec<String>,
    steering: Vec<String>,
    frame: usize, // of the working line and the header's picture
    due: Instant, // when the next frame of what moves is
    last_esc: Option<Instant>,
    last_ctrl_c: Option<Instant>,
    flash: Option<(String, Instant)>,
    hits: Vec<(Rect, Hit)>,
    pointer: Option<Position>, // the mouse's, until a key is pressed
    calls: u64,
    asked: HashMap<u64, Asked>,
    link: Sender<String>,
    /// Text for the clipboard, sent to the terminal with the next frame.
    pub copied: Option<String>,
    pub quit: bool,
}

impl App {
    pub fn new(link: Sender<String>) -> App {
        let themes = Themes::read();
        App {
            skin: themes.skin(None, Some(NO_SCENE), 0),
            themes,
            scene: None,
            facts: Facts::default(),
            painter: Painter::default(),
            tasks: Tasks::default(),
            answered: Vec::new(),
            prompt: Prompt::default(),
            asks: VecDeque::new(),
            dialog: None,
            later: VecDeque::new(),
            left_keys: false,
            chat: Chat::new(),
            talks: false,
            sessions: Vec::new(),
            more_sessions: None,
            working: None,
            resuming: None,
            turn: None,
            queued: Vec::new(),
            steering: Vec::new(),
            frame: 0,
            due: Instant::now(),
            last_esc: None,
            last_ctrl_c: None,
            flash: None,
            hits: Vec::new(),
            pointer: None,
            calls: 0,
            asked: HashMap::new(),
            link,
            copied: None,
            quit: false,
        }
    }

    fn call(&mut self, method: &str, params: Value) -> u64 {
        self.calls += 1;
        // the link is gone only when abc is, and then the window closes by itself
        let _ = self.link.send(contract::call(self.calls, method, params));
        self.calls
    }
    fn ask(&mut self, method: &str, params: Value, why: Asked) {
        let id = self.call(method, params);
        self.asked.insert(id, why);
    }

    // --- what abc says ---

    pub fn hear(&mut self, incoming: Incoming) {
        match incoming {
            Incoming::Event(event) => self.event(event),
            Incoming::Answer(id, answer) => {
                let why = self.asked.remove(&id);
                self.hits.clear(); // it may put a list in another's place
                match answer {
                    Ok(value) => self.answer(why, value),
                    Err(line) => self.refused(why, &line),
                }
            }
            Incoming::Unread(why) => self.painter.error(&why),
        }
    }

    fn answer(&mut self, why: Option<Asked>, value: Value) {
        match why {
            Some(Asked::Message(text)) if value != json!(false) => self.prompt.remember(text),
            Some(Asked::ToTask(_, text)) => self.prompt.remember(text),
            Some(Asked::Agents(title)) => {
                if let Some(models) = Models::new(contract::shaped(value)) {
                    self.open(Dialog::Models(title, models));
                }
            }
            Some(Asked::Files) => self.prompt.have_files(contract::shaped(value)),
            Some(Asked::Counts) => self.facts.counts = contract::shaped(value),
            Some(Asked::Image(_, message)) if message != self.prompt.message => {
                self.say("The image came after the message had gone");
            }
            Some(Asked::Image(path, _)) => match value.as_str() {
                Some(mark) => self.prompt.attached(mark, &path),
                None if path.is_empty() => self.say("There is no image in the clipboard"),
                None => {}
            },
            Some(Asked::Note(text)) => self.submit(text),
            Some(Asked::Saved(id)) => {
                self.facts.hello.settings = value;
                match id.as_str() {
                    "theme" | "scene" => self.look(),
                    "vim" => self.vim(),
                    "guess_nvidia" => self.prompt.guess.clear(),
                    _ => {}
                }
                if matches!(&self.dialog, Some(Dialog::List(list)) if matches!(list.what, What::Setting(_))) {
                    self.settings(&id);
                }
            }
            Some(Asked::Keys(sent)) => {
                if let Some(keys) = self.own_keys() {
                    keys.have(contract::shaped(value), sent);
                }
            }
            Some(Asked::Given(question)) => {
                if self.needed().as_ref() == Some(&question) {
                    self.dialog = self.later.pop_front();
                }
                self.say(value.as_str().unwrap_or_default());
            }
            Some(Asked::PrivateReady) => self.chat.ready(Ok(value.as_str().unwrap_or_default())),
            Some(Asked::PrivateNext) => {
                if self.chat.have(contract::shaped(value)) {
                    self.hear_private();
                }
            }
            Some(Asked::Message(_) | Asked::Limits | Asked::Stop(_) | Asked::PrivateSaid(_)) | None => {}
        }
    }

    fn refused(&mut self, why: Option<Asked>, line: &str) {
        if let Some(Asked::Stop(id)) = &why
            && let Some(task) = self.tasks.find(id).map(|n| &self.tasks.list[n]).filter(|t| !t.running())
        {
            return self.say(&format!("{} has already ended", task.name()));
        }
        let keys = match &why {
            Some(Asked::Keys(_)) => self.own_keys(),
            Some(Asked::Given(question)) => self.keys_for(question),
            _ => None,
        };
        if let Some(keys) = keys {
            return keys.refuse(line, !matches!(why, Some(Asked::Keys(false))));
        }
        match why {
            Some(Asked::PrivateReady) => return self.chat.ready(Err(line)),
            Some(Asked::PrivateSaid(text)) => return self.chat.refused(&text, line),
            Some(Asked::PrivateNext) => {
                self.chat.waits = false;
                return self.chat.refused("", line);
            }
            _ => {}
        }
        self.painter.error(line);
        match why {
            Some(Asked::ToTask(id, text)) => {
                self.tasks.went(&id, &text);
                self.prompt.give_back(&text);
            }
            Some(Asked::Message(text) | Asked::Note(text)) => self.prompt.give_back(&text),
            Some(Asked::Limits) => self.facts.reading = false,
            _ => {}
        }
    }

    fn event(&mut self, event: Event) {
        match event {
            Event::Hello(hello) => self.hello(*hello),
            Event::SessionReady(ready) => self.ready(*ready),
            Event::SessionHistory { turns, older } => {
                self.still();
                if older {
                    self.painter.notice("Older turns of this session are not shown.");
                }
                for turn in turns {
                    turn.entries.iter().for_each(|entry| self.painter.paint(entry));
                    self.end_turn(&turn.status, turn.error.as_deref());
                }
            }
            Event::SessionList(list) => self.session_list(list),
            Event::Cleared {} => {
                (self.tasks, self.answered) = (Tasks::default(), Vec::new());
                self.hits.clear();
                (self.facts.usage, self.facts.counts) = Default::default();
                self.fresh();
            }
            Event::UserMessage { text } => {
                self.still();
                self.painter.user(&text);
                self.painter.view.follow();
            }
            Event::Working { on } => {
                self.still();
                self.prompt.guess.clear();
                self.working = on.then(|| self.working.unwrap_or_else(Instant::now));
                self.due = self.due.max(Instant::now());
            }
            Event::Waiting { queued, steering } => (self.queued, self.steering) = (queued, steering),
            Event::GivenBack { text } => self.prompt.give_back(&text),
            Event::Resuming { at } => self.resuming = at.as_deref().and_then(|at| clock(at, Local::now())),
            Event::PlanLimits(plan) => self.facts.plan(plan),
            Event::TurnStarted { origin } => {
                self.facts.counted = false;
                self.turn = Some(Instant::now());
                if origin == "agent" {
                    self.painter.notice("The agent started this turn on its own");
                }
            }
            Event::Activity { event } => self.painter.paint(&event),
            Event::TurnEnded { status, error, usage } => {
                self.end_turn(&status, error.as_deref());
                self.facts.turn_ended(usage);
                let took = self.turn.take().map(|t| t.elapsed()).unwrap_or_default();
                if status == "completed" && took >= Duration::from_secs(1) {
                    let took = span(TimeDelta::from_std(took).unwrap_or_default());
                    self.painter.took(format!("✻ Worked for {took} · done at {}", Local::now().format("%H:%M")));
                }
            }
            Event::SessionEnded { reason, error } => {
                (self.facts.ended, self.working, self.turn) = (true, None, None);
                self.asks.retain(|a| a.request.task_id.is_some()); // a job's question stays
                self.hits.clear();
                self.painter.close("The session ended");
                if let Some(error) = error {
                    self.painter.error(&error);
                } else if reason != "closed" {
                    self.painter.error(&format!("The session ended ({}).", reason.replace('_', " ")));
                }
                if reason == "failed_to_start" {
                    self.ask("agents", json!({}), Asked::Agents(PICK_ANOTHER));
                }
            }
            Event::ApprovalRequested(request) => self.asks.push_back(Ask::new(*request, !self.asks.is_empty())),
            Event::ApprovalClosed { request_id } => {
                self.asks.retain(|a| a.request.request_id != request_id);
                self.hits.clear();
                if self.keys_for(&request_id).is_some_and(|keys| !keys.gives()) {
                    self.dialog = self.later.pop_front();
                    self.say("Your agent does not wait for this key any more");
                }
            }
            Event::TaskUpdated(task) => self.task(*task),
            Event::TaskActivity { task_id, event } => self.tasks.did(&task_id, &event),
            Event::TaskAnswer(answer) => {
                let task = self.tasks.find(&answer.task_id).map(|n| &self.tasks.list[n]);
                let named = answer.name.or(answer.label);
                let who = task.map(|t| t.whose()).or(named).unwrap_or_else(|| "Sub-agent".into());
                let row = self.painter.answer(&who, task.map_or("DIM", |t| t.colour), &answer.text);
                self.answered.push((answer.task_id, row));
            }
            Event::UsageUpdated(usage) => self.facts.used(usage),
            Event::StateChanged(now) => {
                let fast = now.fast.filter(|on| Some(*on) != self.facts.ready.fast);
                self.facts.changed(now);
                self.head();
                if let Some(on) = fast {
                    let about = self.facts.ready.capabilities.fast.as_ref().map(|f| f.description.clone());
                    let about = about.filter(|a| on && !a.is_empty()).map(|a| format!(": {a}")).unwrap_or_default();
                    self.painter.notice(&format!("Fast is {}{about}", if on { "on" } else { "off" }));
                }
            }
            Event::CommandsChanged { slash_commands } => {
                self.facts.ready.slash_commands = slash_commands;
                self.commands();
            }
            Event::CallFailed { call, message } => {
                self.facts.reading &= call != "read_limits";
                self.painter.error(&message);
            }
            Event::MessageGuess { text } => {
                if self.working.is_none() {
                    self.prompt.guess = text;
                }
            }
            Event::Notice { text } => self.painter.notice(&text),
            Event::McpChangeReady(change) => {
                let yes_no = vec![Item::new("no", "No", ""), Item::new("yes", "Yes, do it", "")];
                let mut list = List::new(What::Mcp(change.change_id), "Change the agent's MCP servers?", yes_no, None);
                let loads =
                    (!change.loads.is_empty()).then(|| format!("In use from: {}.", change.loads.replace('_', " ")));
                list.note = change.lines.into_iter().chain(loads).collect::<Vec<_>>().join("\n");
                self.open(Dialog::List(list));
            }
            Event::McpChanged { lines } => self.painter.notice(&lines.join("\n")),
            Event::SteerDelivered {} | Event::SteerReturned {} => {}
        }
    }

    fn hello(&mut self, hello: Hello) {
        self.prompt.history = hello.history.clone();
        self.prompt.set(&hello.prompt);
        self.painter.cwd = hello.cwd.clone();
        self.facts.hello = hello;
        self.look();
        self.vim();
        self.commands();
        self.fresh();
        for key in ["theme", "scene"] {
            let saved = settings::saved(&self.facts, &[key]);
            if let Some(name) = saved.filter(|name| !self.themes.has(key, name)) {
                self.painter.notice(&format!("The saved {key} {name} is not one abc has. /config picks one."));
            }
        }
    }

    fn ready(&mut self, ready: SessionReady) {
        (self.facts.started, self.facts.ended) = (true, false);
        self.painter.cwd = if ready.cwd.is_empty() { self.facts.hello.cwd.clone() } else { ready.cwd.clone() };
        self.facts.ready = ready;
        self.commands();
        self.head();
    }

    /// The menu's commands: the window's, abc's, then the agent's own.
    fn commands(&mut self) {
        let resume = self.facts.ready.capabilities.sessions.then_some(RESUME);
        let ours = OWN.into_iter().chain(ABCS).chain(resume).map(|(name, about)| Item::new(name, name, about));
        let mut all: Vec<Item> = ours.collect();
        for command in &self.facts.ready.slash_commands {
            if !all.iter().any(|item| item.id == command.name) {
                all.push(Item::new(&command.name, &command.name, &command.description));
            }
        }
        self.prompt.commands = all;
    }

    /// A conversation with nothing in it but the scene and the header.
    fn fresh(&mut self) {
        self.painter = Painter::new(&self.painter.cwd, self.painter.expanded);
        if self.scene.is_some() {
            self.painter.row(vec![Part::Scene]);
        }
        self.painter.row(vec![Part::Head(Vec::new())]);
        self.head();
    }

    /// The header says what the session runs on.
    fn head(&mut self) {
        let facts = &self.facts;
        let inside = short_path(facts.cwd(), &facts.hello.home);
        let folder = if inside == facts.cwd() { inside } else { format!("~/{inside}") };
        let effort = facts.ready.effort.as_ref().map(|e| format!("{e} effort"));
        let agent = words([Some(facts.title().to_string()), facts.ready.version.clone()], " ");
        let lines = vec![
            vec![("abc".into(), "TEXT b"), (format!(" v{}", facts.hello.version), "DIM")],
            vec![(words([Some(facts.model_label()), effort, Some(agent)], " · "), "DIM")],
            vec![(folder, "DIM")],
        ];
        self.painter.view.set_head(lines);
    }

    fn end_turn(&mut self, status: &str, error: Option<&str>) {
        let stopped = status == "interrupted";
        self.painter.close(if stopped { "Interrupted" } else { "No result" });
        if let Some(error) = error {
            self.painter.error(error);
        } else if stopped {
            self.painter.notice("Interrupted");
        }
    }

    fn task(&mut self, now: TaskUpdated) {
        let id = now.task_id.clone();
        self.tasks.told(now, &self.painter.cwd);
        if let Some(n) = self.tasks.find(&id) {
            let task = &self.tasks.list[n];
            for (_, row) in self.answered.iter().filter(|(task, _)| *task == id) {
                self.painter.rename(*row, &task.whose(), task.colour);
            }
        }
        self.due = self.due.max(Instant::now());
    }

    fn session_list(&mut self, list: SessionList) {
        if list.cursor.is_none() {
            self.sessions.clear();
        }
        let first = !self.facts.started && self.facts.hello.pick_session;
        let at = self.sessions.len();
        self.sessions.extend(list.sessions);
        self.more_sessions = list.next_cursor;
        if !first && self.dialog.as_ref().is_some_and(|d| !matches!(d, Dialog::List(l) if l.what == What::Sessions)) {
            return; // something else was opened meanwhile; a start waits for its pick, whatever is open
        }
        if self.sessions.is_empty() {
            self.say("There is no saved session in this folder yet");
            if first {
                self.call("open_session", json!({"session_id": null}));
            }
            return;
        }
        let now = Local::now().timestamp() as f64;
        let item = |s: &SessionInfo| {
            let label = s.name.clone().filter(|n| !n.is_empty()).unwrap_or_else(|| s.preview.clone());
            let used = s.used_at.map(|at| format!("{} ago", span(TimeDelta::seconds((now - at).max(0.0) as i64))));
            let here = s.current.then(|| "this one".to_string());
            Item::new(&s.session_id, &label.replace('\n', " "), &words([used, s.made_by.clone(), here], " · "))
        };
        let more = self.more_sessions.iter().map(|_| Item::new(MORE, "More…", ""));
        let items = self.sessions.iter().map(item).chain(more).collect();
        let what = if first { What::FirstSession } else { What::Sessions };
        let mut list = List::new(what, "Open a saved session", items, None);
        list.at = at.min(list.items.len() - 1); // the last page may be empty
        list.note = if first { "Esc starts a new one." } else { "Newest first." }.into();
        self.open(Dialog::List(list));
    }

    // --- the look ---

    fn look(&mut self) {
        let saved = |key| settings::saved(&self.facts, &[key]);
        self.skin = self.themes.skin(saved("theme").as_deref(), saved("scene").as_deref(), Local::now().hour());
        self.scene = self.skin.scene.as_ref().and_then(|(look, focus)| Scene::of(look, *focus));
        self.painter.view.redo();
        self.chat.painter.view.redo();
        self.tasks.list.iter_mut().for_each(|t| t.painter.view.redo());
    }
    fn vim(&mut self) {
        let on = settings::saved(&self.facts, &["vim"]).as_deref() == Some("on");
        self.prompt.vim = on.then(Vim::default);
    }

    /// The opening scene stands still from here on.
    fn still(&mut self) {
        if let Some(scene) = &mut self.scene {
            scene.moving = false;
        }
    }

    // --- what moves by itself ---

    /// When something is to change with no one doing anything; None when nothing is.
    pub fn next_frame(&self) -> Option<Instant> {
        let moves = self.working.is_some() || self.chat.since.is_some() || self.tasks.running() || self.scene_plays();
        let flash = self.flash.as_ref().map(|(_, until)| *until);
        [moves.then_some(self.due), flash, self.prompt.due(), self.tasks.due()].into_iter().flatten().min()
    }
    fn scene_plays(&self) -> bool {
        self.scene.as_ref().is_some_and(|s| s.moving) && self.painter.view.art_shows()
    }

    pub fn advance(&mut self, now: Instant) {
        self.flash.take_if(|(_, until)| *until <= now);
        self.tasks.sweep(now);
        if let Some(path) = self.prompt.pasted() {
            let params = json!({"path": path, "draft": self.prompt.drafts()});
            self.ask("attach_image", params, Asked::Image(path, self.prompt.message));
        }
        if now < self.due {
            return;
        }
        self.frame += 1;
        let step = if self.scene_plays() {
            self.scene.as_mut().into_iter().for_each(Scene::step);
            SCENE_FRAME
        } else if self.working.is_some() || self.chat.since.is_some() {
            WORK_FRAME
        } else {
            TASK_FRAME
        };
        // the next one by the clock, not by when this one came, so the motion is even; late ones are let go
        self.due += step;
        if self.due <= now {
            self.due = now + step;
        }
    }

    // --- the keyboard ---

    pub fn key(&mut self, mut key: KeyEvent) {
        self.still();
        self.hits.clear(); // a click after it is for what it changes
        self.pointer = None;
        let held = |m| key.modifiers.contains(m);
        let (ctrl, alt) = (held(KeyModifiers::CONTROL), held(KeyModifiers::ALT));
        if let KeyCode::Char(c) = &mut key.code
            && ctrl != alt
        {
            c.make_ascii_lowercase(); // with Caps Lock on, Ctrl+C comes as Ctrl+"C"
        }
        match key.code {
            KeyCode::Esc => return self.escape(),
            KeyCode::Char('c') if ctrl => return self.ctrl_c(),
            KeyCode::Char('o') if ctrl => return self.expand(),
            KeyCode::End if ctrl => return self.view().follow(),
            _ => {}
        }
        let private = self.private_open();
        if private && key.code == KeyCode::Tab && self.needed().is_none() {
            return self.talk(!self.talks);
        }
        if self.talking() {
            match key.code {
                KeyCode::PageUp if self.chat.ask.is_none() => self.view().page(-1),
                KeyCode::PageDown if self.chat.ask.is_none() => self.view().page(1),
                _ => {
                    let wish = self.chat.key(&key);
                    self.privately(wish);
                }
            }
            return;
        }
        match self.asks.front_mut().filter(|_| !private) {
            Some(ask) if ask.seen() => {
                let answer = ask.key(&key);
                return self.answered(answer);
            }
            Some(ask) if ask.follows => return,
            _ => {} // none, or one that just came up: the key is for what it covers
        }
        if let Some(dialog) = &mut self.dialog {
            let done = dialog.key(&key);
            return self.done(done);
        }
        match key.code {
            KeyCode::PageUp => self.view().page(-1),
            KeyCode::PageDown => self.view().page(1),
            KeyCode::BackTab => self.next_mode(),
            KeyCode::Char('m') if alt && !ctrl => self.next_mode(),
            KeyCode::Char('p') if alt && !ctrl => self.command("model"),
            KeyCode::Char('t') if ctrl => self.command("tasks"),
            _ if self.tasks.at.is_some() => self.task_key(key.code),
            _ => {
                let act = self.prompt.key(key);
                self.act(act);
            }
        }
    }

    /// Text that came faster than a hand types.
    pub fn paste(&mut self, text: &str, follows: bool) {
        self.still();
        if self.talking() {
            self.chat.editor.insert(text);
        } else if let Some(Dialog::Keys(keys)) = &mut self.dialog {
            keys.paste(text);
        } else if let Some(ask) = self.asks.front_mut().filter(|ask| ask.follows || ask.seen()) {
            if ask.typing() {
                ask.editor.insert(text);
            }
        } else if self.dialog.is_none() {
            self.tasks.at = None;
            let act = self.prompt.paste(text, follows);
            self.act(act);
        }
    }

    fn act(&mut self, act: Act) {
        if let Act::Submit(text) | Act::SendNow(text) = &act
            && let Some(typed) = keys::after_private(text)
        {
            if typed.is_empty() {
                self.prompt.remember("/private".into());
            }
            return self.private(typed); // it may be a key: neither sent nor remembered
        }
        match act {
            Act::Done | Act::Unused => {}
            Act::Files => self.ask("files", json!({}), Asked::Files),
            Act::PasteImage => {
                let draft = json!({"draft": self.prompt.drafts()});
                self.ask("paste_image", draft, Asked::Image(String::new(), self.prompt.message));
            }
            Act::SendNow(text) if self.tasks.open.is_some() => self.submit(text),
            Act::SendNow(text) => self.ask("send_now", json!({"text": text}), Asked::Message(text)),
            Act::Submit(text) => {
                let name = text.trim().strip_prefix('/').unwrap_or_default().to_string();
                if OWN.iter().any(|(own, _)| *own == name) || name == RESUME.0 {
                    self.prompt.remember(text);
                    self.command(&name);
                } else {
                    self.submit(text);
                }
            }
        }
    }
    /// A message goes to whose conversation is on the screen; a task that takes none gives way to the main one.
    fn submit(&mut self, text: String) {
        if let Some(n) = self.tasks.open {
            let task = &self.tasks.list[n].told;
            if task.messages && !text.starts_with(['/', '!']) {
                let params = json!({"task_id": task.task_id, "text": text});
                let told = Asked::ToTask(task.task_id.clone(), text.clone());
                self.tasks.list[n].waiting.push(text);
                self.view().follow();
                return self.ask("tell_task", params, told);
            }
            self.open_task(None);
        }
        self.view().follow();
        self.ask("submit", json!({"text": text}), Asked::Message(text));
    }

    /// One of the window's own commands.
    fn command(&mut self, name: &str) {
        let can = &self.facts.ready.capabilities;
        match name {
            "model" => self.ask("agents", json!({}), Asked::Agents(PICK)),
            "effort" if !can.switch_effort || self.facts.efforts().is_empty() => {
                self.say("This model has no effort to choose");
            }
            "effort" => {
                let items = self.facts.efforts().iter().map(|e| Item::new(e, e, "")).collect();
                self.list(List::new(What::Effort, "Select effort", items, self.facts.ready.effort.clone()));
            }
            "mode" if !can.switch_mode || can.modes.is_empty() => self.say("This session cannot switch its mode"),
            "mode" => {
                let items = can.modes.iter().map(|m| Item::new(&m.id, &m.label, &m.description)).collect();
                self.list(List::new(What::Mode, "Select permission mode", items, self.facts.ready.mode.clone()));
            }
            "help" => self.open(Dialog::Panel(Panel::Help, 0)),
            "status" => self.open(Dialog::Panel(Panel::Status, 0)),
            "mcp" => self.open(Dialog::Panel(Panel::Mcp, 0)),
            "usage" => {
                self.open(Dialog::Panel(Panel::Usage, 0));
                self.ask("counts", json!({}), Asked::Counts);
                self.facts.plans.clear();
                self.call("read_plans", json!({}));
                if !self.facts.ended {
                    self.facts.reading = true;
                    self.ask("read_limits", json!({}), Asked::Limits);
                }
            }
            "config" => self.settings(""),
            "private" => self.private(""),
            "resume" => _ = self.call("list_sessions", json!({"cursor": null})),
            "tasks" if self.tasks.list.is_empty() => self.say("No background tasks"),
            "tasks" => {
                let running = self.tasks.list.iter().position(|t| t.running());
                self.tasks.at = self.tasks.open.or(running).or(Some(self.tasks.list.len() - 1));
            }
            _ => self.quit = true,
        }
    }
    /// The screen for keys, and beside it the private chat. While it is open a question waits: what is typed there is
    /// never taken for an answer.
    fn private(&mut self, typed: &str) {
        self.open(Dialog::Keys(Keys::new(typed)));
        self.ask("keys", json!({}), Asked::Keys(false));
        self.talk(typed.is_empty() && self.chat.used);
    }
    /// Shows the chat there, or the keys. The model starts when the chat is looked at, and not before.
    fn talk(&mut self, on: bool) {
        self.talks = on;
        if on && !self.chat.starts && self.chat.since.is_none() {
            self.chat.starts = true;
            self.ask("private_ready", json!({}), Asked::PrivateReady);
        }
    }
    /// The agent's question that screen is open for.
    fn needed(&self) -> Option<String> {
        if let Some(Dialog::Keys(keys)) = &self.dialog { keys.question().map(String::from) } else { None }
    }
    /// That screen, when it is open for this question.
    fn keys_for(&mut self, question: &str) -> Option<&mut Keys> {
        if let Some(Dialog::Keys(keys)) = &mut self.dialog {
            (keys.question() == Some(question)).then_some(keys)
        } else {
            None
        }
    }
    /// The screen for the user's own keys, when it is that one.
    fn own_keys(&mut self) -> Option<&mut Keys> {
        if let Some(Dialog::Keys(keys)) = &mut self.dialog { keys.question().is_none().then_some(keys) } else { None }
    }
    fn talking(&self) -> bool {
        self.talks && self.private_open()
    }
    fn privately(&mut self, wish: Option<private::Wish>) {
        match wish {
            None => {}
            Some(private::Wish::Say(text)) => {
                self.ask("private_say", json!({"text": text}), Asked::PrivateSaid(text));
                self.hear_private();
            }
            Some(private::Wish::Answer(id, yes)) => _ = self.call("private_answer", json!({"asked": id, "yes": yes})),
            Some(private::Wish::Stop) => _ = self.call("private_stop", json!({})),
            Some(private::Wish::Clear) => _ = self.call("private_clear", json!({})),
        }
    }
    fn hear_private(&mut self) {
        if !std::mem::replace(&mut self.chat.waits, true) {
            self.ask("private_next", json!({}), Asked::PrivateNext);
        }
    }
    fn private_open(&self) -> bool {
        matches!(self.dialog, Some(Dialog::Keys(_)))
    }
    fn open(&mut self, dialog: Dialog) {
        if self.private_open() {
            return self.later.push_back(dialog);
        }
        self.dialog = Some(dialog);
        self.hits.clear(); // a click made before it is drawn is not for it
    }
    fn list(&mut self, list: List) {
        self.open(Dialog::List(list));
    }
    /// The list of the settings, at one of them.
    fn settings(&mut self, at: &str) {
        let rows = settings::all(&self.facts, &self.themes);
        self.list(settings::list(&rows, &self.facts, at));
    }

    fn next_mode(&mut self) {
        let modes = &self.facts.ready.capabilities.modes;
        if !self.facts.ready.capabilities.switch_mode || modes.len() < 2 {
            return self.say("This session cannot switch its mode");
        }
        let now = modes.iter().position(|m| Some(&m.id) == self.facts.ready.mode.as_ref());
        let next = modes[now.map_or(0, |n| (n + 1) % modes.len())].id.clone();
        self.call("set_mode", json!({"mode": next}));
    }

    fn task_key(&mut self, code: KeyCode) {
        match code {
            KeyCode::Up | KeyCode::Down => self.tasks.step(code == KeyCode::Down),
            KeyCode::Enter => self.open_task(self.tasks.at),
            KeyCode::Char('x') => {
                let Some(task) = self.tasks.at.map(|n| &self.tasks.list[n]) else { return };
                let (id, name) = (task.told.task_id.clone(), task.name().to_string());
                // abc stops its own sub-agents itself
                if !self.facts.ready.capabilities.stop_task && task.told.kind != "agent" {
                    self.say("This session cannot stop a task");
                } else if !task.running() && !task.told.activity {
                    self.say(&format!("{name} has already ended"));
                } else {
                    self.say(&format!("Stopping {name}…"));
                    self.ask("stop_task", json!({"task_id": id}), Asked::Stop(id.clone()));
                }
            }
            _ => {}
        }
    }

    /// Shows a task's own conversation, or with None the main one again.
    fn open_task(&mut self, to: Option<usize>) {
        let of_bridge = |tasks: &Tasks, n: usize| {
            let told = &tasks.list[n].told;
            (!told.activity && told.job_id.is_some()).then(|| told.task_id.clone())
        };
        if let Some(id) = self.tasks.open.take().and_then(|n| of_bridge(&self.tasks, n)) {
            self.call("close_task", json!({"task_id": id}));
        }
        self.tasks.at = None;
        let Some(n) = to else { return };
        if let Some(id) = of_bridge(&self.tasks, n) {
            // abc sends a bridge job's work from its start each time it is opened
            self.tasks.list[n].painter = Painter::new(&self.painter.cwd, false);
            self.call("open_task", json!({"task_id": id}));
        } else if !self.tasks.list[n].told.activity {
            return self.say("This task keeps no conversation to open");
        }
        self.tasks.list[n].painter.expand(self.painter.expanded);
        self.tasks.open = Some(n);
    }

    fn escape(&mut self) {
        let again = self.last_esc.replace(Instant::now()).is_some_and(|t| t.elapsed() < TWICE);
        let left_keys = std::mem::take(&mut self.left_keys);
        let talks = self.talking();
        if let Some(question) = self.needed() {
            self.call("answer", json!({"request_id": question, "option_id": "no"}));
        }
        if let Some(Dialog::Keys(keys)) = &mut self.dialog {
            let wish = if talks { self.chat.back() } else { None };
            if wish.is_some() {
                self.privately(wish);
            } else if talks || !keys.back() {
                self.dialog = self.later.pop_front();
                self.left_keys = true;
            }
            return;
        }
        if let Some(ask) = self.asks.front_mut() {
            if again && left_keys && !ask.seen() {
                return; // a second Esc for the screen for keys, which it was waiting behind
            }
            let back = ask.typing();
            let of_turn = ask.request.task_id.is_none() && self.working.is_some();
            let offers = !ask.request.options.is_empty();
            let answer = ask.escape();
            if answer.is_none() && !back && of_turn {
                self.call("interrupt", json!({})); // it offers no refusal, so Esc stops the turn that asks
            }
            if answer.is_none() && !back && !offers {
                self.asks.pop_front(); // no answer can be given to it: Esc puts it away
            }
            return self.answered(answer);
        }
        match self.dialog.take() {
            Some(Dialog::List(list)) => match list.what {
                What::Setting(id) => return self.settings(&id),
                What::FirstSession => {
                    self.call("open_session", json!({"session_id": null}));
                    return;
                }
                What::Mcp(id) => {
                    self.call("drop_mcp_change", json!({"change_id": id}));
                    return;
                }
                _ => return,
            },
            Some(_) => return,
            None => {}
        }
        if self.tasks.at.take().is_some() || self.prompt.escape() {
        } else if self.tasks.open.is_some() {
            self.open_task(None);
        } else if self.working.is_some() || self.resuming.is_some() {
            self.call("interrupt", json!({}));
        } else if !self.prompt.editor.text.is_empty() && self.prompt.vim.is_none() {
            if again {
                self.prompt.remember(self.prompt.editor.text.clone()); // Up brings it back
                self.prompt.set("");
            } else {
                self.say("Press Esc again to clear");
            }
        }
    }

    fn ctrl_c(&mut self) {
        let art = Art { picture: &[], scene: None, scene_rows: 0 };
        let talks = self.talking();
        let painter = match self.tasks.open {
            _ if talks => &self.chat.painter,
            Some(n) => &self.tasks.list[n].painter,
            None => &self.painter,
        };
        let of_view = painter.view.picked_text(&self.skin.palette, &art);
        let editor = match self.asks.front_mut() {
            _ if talks => &mut self.chat.editor,
            Some(ask) => &mut ask.editor,
            None => &mut self.prompt.editor,
        };
        let picked = editor.selection().map(|(from, to)| editor.text[from..to].to_string());
        if let Some(text) = of_view.or(picked) {
            editor.go(editor.at, false);
            self.view().unpick();
            self.copied = Some(text);
            return self.say("Copied");
        }
        if self.last_ctrl_c.replace(Instant::now()).is_some_and(|t| t.elapsed() < TWICE) {
            self.quit = true;
        } else {
            self.say("Press Ctrl+C again to exit");
        }
    }

    fn expand(&mut self) {
        let on = !self.painter.expanded;
        self.painter.expand(on);
        self.tasks.list.iter_mut().for_each(|t| t.painter.expand(on));
    }

    /// A line in the footer for a moment.
    fn say(&mut self, text: &str) {
        self.flash = Some((text.into(), Instant::now() + TWICE));
    }

    // --- what was picked ---

    fn answered(&mut self, answer: Option<Answer>) {
        let Some(mut answer) = answer else { return };
        let ask = self.asks.pop_front();
        if let Some(ask) = ask.filter(|ask| ask.request.kind == "key" && answer.allows()) {
            let ApprovalRequested { request_id, input, about, detail, .. } = &ask.request;
            let about = words([detail.clone(), Some(about.clone())], "\n");
            let name = input["name"].as_str().unwrap_or_default();
            self.talks = false;
            return self.open(Dialog::Keys(Keys::needed(request_id, name, &about)));
        }
        let (params, note) = (answer.params(), answer.note.take());
        let id = self.call("answer", params);
        if let Some(note) = note {
            self.asked.insert(id, Asked::Note(note));
        }
    }

    fn done(&mut self, done: Option<Done>) {
        match done {
            None => {}
            Some(Done::Keys(Wish::Keep(text, name))) => {
                self.ask("keep_keys", json!({"text": text, "name": name}), Asked::Keys(true));
            }
            Some(Done::Keys(Wish::Give(id, text))) => {
                self.ask("give_key", json!({"request_id": id, "text": text}), Asked::Given(id));
            }
            Some(Done::Keys(Wish::Remove(name))) => self.ask("remove_key", json!({"name": name}), Asked::Keys(false)),
            Some(Done::Model(picked)) => {
                self.dialog = None;
                self.model(picked);
            }
            // its list stays until abc has saved it and the settings are shown anew
            Some(Done::Item(What::Setting(id), item)) => {
                let rows = settings::all(&self.facts, &self.themes);
                if let Some(row) = rows.iter().find(|row| row.id() == id) {
                    self.ask("save", row.saves(&item.id), Asked::Saved(id));
                }
            }
            Some(Done::Item(what, item)) => {
                self.dialog = None;
                self.picked(what, item);
            }
        }
    }

    fn model(&mut self, picked: Picked) {
        let ready = &self.facts.ready;
        let effort = picked.effort.filter(|e| !picked.here || Some(e) != ready.effort.as_ref());
        if !picked.here {
            self.call("move", json!({"agent": picked.agent, "model": picked.model, "effort": effort}));
        } else if picked.model.is_some() && picked.model != ready.model {
            self.call("set_model", json!({"model": picked.model, "effort": effort}));
        } else if effort.is_some() {
            self.call("set_effort", json!({"effort": effort}));
        }
    }

    fn picked(&mut self, what: What, item: Item) {
        match what {
            What::Effort => _ = self.call("set_effort", json!({"effort": item.id})),
            What::Mode => _ = self.call("set_mode", json!({"mode": item.id})),
            What::Sessions | What::FirstSession if item.id == MORE => {
                self.call("list_sessions", json!({"cursor": self.more_sessions}));
            }
            What::Sessions | What::FirstSession => _ = self.call("open_session", json!({"session_id": item.id})),
            What::Mcp(id) => {
                let method = if item.id == "yes" { "apply_mcp_change" } else { "drop_mcp_change" };
                self.call(method, json!({"change_id": id}));
            }
            What::Settings => {
                let rows = settings::all(&self.facts, &self.themes);
                if let Some(row) = rows.iter().find(|row| row.id() == item.id) {
                    self.list(row.values(&self.facts));
                }
            }
            What::Setting(_) => {} // `done` keeps its list open
        }
    }

    // --- the mouse ---

    /// Whether there is anything new to draw: the mouse moving over what cannot be clicked is nothing.
    pub fn mouse(&mut self, event: MouseEvent) -> bool {
        let at = Position::new(event.column, event.row);
        let before = self.pointer.replace(at);
        if event.kind == MouseEventKind::Moved {
            let row = |at: Position| {
                let mut rows = self.hits.iter().filter(|(_, hit)| !matches!(hit, Hit::Conversation | Hit::Prompt));
                rows.position(|(area, _)| area.contains(at))
            };
            return before.and_then(row) != row(at);
        }
        let hit = self.hits.iter().find(|(area, _)| area.contains(at)).copied();
        let of_view = self.hits.iter().find(|(_, hit)| matches!(hit, Hit::Conversation)).map(|(area, _)| *area);
        let of_view = of_view.filter(|area| !area.is_empty());
        match event.kind {
            MouseEventKind::ScrollUp => self.view().scroll(-WHEEL),
            MouseEventKind::ScrollDown => self.view().scroll(WHEEL),
            MouseEventKind::Down(MouseButton::Left) => {
                self.still();
                self.view().unpick();
                if let Some((area, hit)) = hit {
                    if !matches!(hit, Hit::Conversation | Hit::Prompt) {
                        self.hits.clear(); // what is there changes now: the next click is for the next frame
                    }
                    self.press(hit, at.x - area.x, at.y - area.y);
                }
            }
            MouseEventKind::Drag(MouseButton::Left) => {
                if let Some(area) = of_view {
                    let x = at.x.clamp(area.left(), area.right().max(1) - 1) - area.x;
                    let y = at.y.clamp(area.top(), area.bottom().max(1) - 1) - area.y;
                    self.view().drag(x, y);
                }
            }
            MouseEventKind::Up(MouseButton::Left) => {
                if let Some((area, Hit::Conversation)) = hit {
                    let painter = self.painter();
                    if let Some(row) = painter.view.clicked(at.y - area.y) {
                        painter.toggle(row);
                    }
                }
            }
            _ => {}
        }
        true
    }

    fn press(&mut self, hit: Hit, x: u16, y: u16) {
        match hit {
            Hit::Conversation => self.view().press(x, y),
            Hit::Prompt => {
                self.tasks.at = None;
                self.prompt.editor.click(x as usize, y as usize);
            }
            Hit::Menu(n) => {
                let act = self.prompt.click_menu(n);
                self.act(act);
            }
            Hit::Task(n) => self.open_task(Some(n)),
            Hit::Spot(spot) if self.talking() => {
                let wish = self.chat.click(spot);
                self.privately(wish);
            }
            Hit::Spot(spot) => {
                let private = self.private_open();
                if let Some(ask) = self.asks.front_mut().filter(|_| !private) {
                    let answer = if ask.seen() { ask.click(spot) } else { None };
                    self.answered(answer);
                } else if let Some(dialog) = &mut self.dialog {
                    let done = dialog.click(spot);
                    self.done(done);
                }
            }
        }
    }

    pub fn coloured(&mut self) {
        self.painter.view.coloured();
        self.chat.painter.view.coloured();
        self.tasks.list.iter_mut().for_each(|t| t.painter.view.coloured());
    }

    /// The conversation on the screen: the private one, a task's, or the main one.
    fn painter(&mut self) -> &mut Painter {
        let talks = self.talking();
        match self.tasks.open {
            _ if talks => &mut self.chat.painter,
            Some(n) => &mut self.tasks.list[n].painter,
            None => &mut self.painter,
        }
    }
    fn view(&mut self) -> &mut Transcript {
        &mut self.painter().view
    }
}

/// The words there are, with `between` them.
fn words<const N: usize>(words: [Option<String>; N], between: &str) -> String {
    words.into_iter().flatten().filter(|w| !w.is_empty()).collect::<Vec<_>>().join(between)
}
