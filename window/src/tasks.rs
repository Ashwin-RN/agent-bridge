//! The agent's sub-agents and background tasks: a row for each under the prompt, and each one's own conversation, built
//! by the same painter as the main one and shown in its place when opened.

use crate::contract::{Step, TaskUpdated};
use crate::facts::{grouped, span};
use crate::rows::Painter;
use crate::style::{Ln, Palette, Run, cut};
use chrono::TimeDelta;
use std::time::{Duration, Instant};

const COLOURS: [&str; 8] = ["TASK_0", "TASK_1", "TASK_2", "TASK_3", "TASK_4", "TASK_5", "TASK_6", "TASK_7"];
/// An ended task's row stays this long; after that it shows under Ctrl+T only.
const KEPT: Duration = Duration::from_secs(5);

pub struct Task {
    pub told: TaskUpdated, // all that was said of it, the newest over the older
    pub colour: &'static str,
    started: Instant,
    ended: Option<Instant>,
    gone: bool, // its row was taken off once its time was up
    pub painter: Painter,
    /// What the user wrote to it that is not in its conversation yet.
    pub waiting: Vec<String>,
}

impl Task {
    pub fn running(&self) -> bool {
        matches!(self.told.state.as_str(), "started" | "progress")
    }
    pub fn name(&self) -> &str {
        self.told.name.as_deref().or(self.told.label.as_deref()).unwrap_or(&self.told.task_id)
    }
    /// The name, with the agent's own word for the task when that says something else.
    /// It ended as long ago as its row stays.
    #[cfg(test)]
    pub fn age(&mut self) {
        self.ended = self.ended.and_then(|at| at.checked_sub(KEPT));
    }
    pub fn whose(&self) -> String {
        match &self.told.label {
            Some(label) if label != self.name() && self.told.activity => format!("{} ({label})", self.name()),
            _ => self.name().into(),
        }
    }
    /// Who does it, its time, its state and what it does now.
    fn about(&self) -> Vec<Run> {
        let told = &self.told;
        let taken = self.ended.unwrap_or_else(Instant::now) - self.started;
        let (word, colour) = match told.state.as_str() {
            "started" | "progress" => ("running", "DIM"),
            "finished" => ("✓ done", "SUCCESS"),
            "failed" => ("failed", "ERROR"),
            other => (other, "DIM"),
        };
        let model = told.ran_on.as_ref().or(told.model.as_ref()).filter(|_| told.activity);
        let who = [told.backend.as_ref(), model].into_iter().flatten().filter(|w| !w.is_empty());
        let mut runs: Vec<Run> = who.map(|who| (format!(" · {who}"), "DIM")).collect();
        runs.push((format!(" · {} · ", span(TimeDelta::from_std(taken).unwrap_or_default())), "DIM"));
        runs.push((word.into(), colour));
        let tokens = told.usage.as_ref().and_then(|u| u.get("total_tokens")).filter(|n| **n > 0 && !self.running());
        runs.extend(tokens.map(|n| (format!(" · {} tokens", grouped(*n)), "DIM")));
        let detail = told.detail.as_deref().unwrap_or_default().split_whitespace().collect::<Vec<_>>().join(" ");
        if !detail.is_empty() && !detail.starts_with('{') {
            runs.push((format!(" · {detail}"), "DIM"));
        }
        runs
    }
}

#[derive(Default)]
pub struct Tasks {
    pub list: Vec<Task>,
    /// The row with the keyboard; with one, the ended tasks show too.
    pub at: Option<usize>,
    /// The task whose conversation is on the screen.
    pub open: Option<usize>,
}

impl Tasks {
    pub fn find(&self, id: &str) -> Option<usize> {
        self.list.iter().position(|t| t.told.task_id == id)
    }

    pub fn told(&mut self, now: TaskUpdated, cwd: &str) {
        let n = self.find(&now.task_id).unwrap_or_else(|| {
            let colour = COLOURS[self.list.len() % COLOURS.len()];
            let painter = Painter::new(cwd, false);
            // running until told otherwise: what is first heard of as ended ends here
            let told = TaskUpdated { state: "started".into(), ..Default::default() };
            let started = Instant::now();
            self.list.push(Task { told, colour, started, ended: None, gone: false, painter, waiting: Vec::new() });
            self.list.len() - 1
        });
        let task = &mut self.list[n];
        let ran = task.running();
        let old = std::mem::take(&mut task.told);
        let kind = if now.kind.is_empty() { old.kind } else { now.kind };
        task.told = TaskUpdated {
            kind,
            label: now.label.or(old.label),
            detail: now.detail.or(old.detail),
            job_id: now.job_id.or(old.job_id),
            backend: now.backend.or(old.backend),
            usage: now.usage.or(old.usage),
            item_id: now.item_id.or(old.item_id),
            name: now.name.or(old.name),
            model: now.model.or(old.model),
            ran_on: now.ran_on.or(old.ran_on),
            activity: now.activity || old.activity,
            ..now
        };
        // a sub-agent may be given more work after it ended: its row counts each run by itself
        match (ran, task.running()) {
            (true, false) => {
                (task.ended, task.gone) = (Some(Instant::now()), false);
                task.painter.close("Ended");
                if !task.told.messages {
                    task.waiting.clear();
                }
            }
            (false, true) => {
                (task.started, task.ended) = (Instant::now(), None);
                task.painter.notice("It was given more work and runs again.");
            }
            _ => {}
        }
    }

    /// A message to a task is in its conversation, or was refused: it waits no longer.
    pub fn went(&mut self, id: &str, text: &str) {
        if let Some(task) = self.find(id).map(|n| &mut self.list[n])
            && let Some(at) = task.waiting.iter().position(|t| t == text)
        {
            task.waiting.remove(at);
        }
    }

    pub fn did(&mut self, id: &str, step: &Step) {
        if let (true, Some(text)) = (step.kind.is_empty(), &step.text) {
            self.went(id, text);
        }
        if let Some(n) = self.find(id) {
            self.list[n].painter.paint(step);
        }
    }

    pub fn running(&self) -> bool {
        self.list.iter().any(Task::running)
    }
    /// The rows in view.
    pub fn shown(&self) -> Vec<usize> {
        let recent = |t: &Task| t.ended.is_none_or(|at| at.elapsed() < KEPT);
        (0..self.list.len()).filter(|n| self.at.is_some() || recent(&self.list[*n])).collect()
    }
    /// When an ended task's row is to go: a time already past until `sweep` has taken it off.
    pub fn due(&self) -> Option<Instant> {
        self.list.iter().filter(|t| !t.gone).filter_map(|t| t.ended).map(|at| at + KEPT).min()
    }
    /// The rows whose time is up are taken off at the next frame.
    pub fn sweep(&mut self, now: Instant) {
        for task in self.list.iter_mut().filter(|t| t.ended.is_some_and(|at| at + KEPT <= now)) {
            task.gone = true;
        }
    }
    pub fn step(&mut self, down: bool) {
        if let Some(at) = self.at {
            let all = self.list.len();
            self.at = Some((at + if down { 1 } else { all - 1 }) % all);
        }
    }

    pub fn line(&self, n: usize, width: usize, palette: &Palette) -> Ln {
        let task = &self.list[n];
        let mark = if self.at == Some(n) { "❯ " } else { "● " };
        let mut runs: Vec<Run> = vec![(format!("  {mark}"), task.colour), (task.whose(), "TEXT")];
        runs.extend(task.about());
        cut(&palette.runs(&runs), width)
    }
    /// The line over an open task's conversation.
    pub fn head(&self, n: usize, width: usize, palette: &Palette) -> Ln {
        let task = &self.list[n];
        let mut runs: Vec<Run> = vec![("❯ ".into(), task.colour), (task.whose(), "TEXT b")];
        runs.extend(task.about().into_iter().take(4));
        runs.push(("   esc to go back".into(), "DIM"));
        cut(&palette.runs(&runs), width)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn told(state: &str, name: Option<&str>) -> TaskUpdated {
        TaskUpdated { task_id: "t".into(), state: state.into(), name: name.map(String::from), ..Default::default() }
    }

    #[test]
    fn a_task_keeps_its_name_and_counts_each_run_by_itself() {
        let mut tasks = Tasks::default();
        tasks.told(told("started", Some("Ada")), "");
        tasks.told(told("progress", None), "");
        assert_eq!(tasks.list[0].name(), "Ada");
        tasks.told(told("finished", None), "");
        assert!(!tasks.running() && tasks.due().is_some());
        tasks.told(told("started", None), "");
        assert!(tasks.running() && tasks.list[0].ended.is_none());
        assert_eq!(tasks.list.len(), 1);
    }

    #[test]
    fn an_ended_task_goes_from_view_unless_the_keyboard_is_on_the_rows() {
        let mut tasks = Tasks::default();
        tasks.told(told("finished", None), "");
        assert!(tasks.due().is_some(), "also one first heard of as ended");
        tasks.list[0].ended = Instant::now().checked_sub(KEPT);
        assert!(tasks.shown().is_empty());
        tasks.at = Some(0);
        assert_eq!(tasks.shown(), [0]);
    }
}
