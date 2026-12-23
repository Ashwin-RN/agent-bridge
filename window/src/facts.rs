//! What is known of the session, and the panels that say it: `/status`, `/usage`, `/mcp` and `/help`.

use crate::contract::{Hello, ModelChoice, PlanLimits, RateLimit, SessionReady, StateChanged, UsageUpdated};
use crate::style::Run;
use chrono::{DateTime, Local, TimeDelta};
use std::collections::BTreeMap;
use unicode_width::UnicodeWidthStr;

const BAR: usize = 20;
/// A name longer than this has its line to itself, so the short ones keep a narrow column.
const NAME_MOST: usize = 18;
const HELP: &str = "\
Writing
  enter send · shift+enter, ctrl+j or \\ then enter: new line · ctrl+enter: send now, with all that waits
  enter while the agent works: into its turn when the session can take it, else sent after the turn
  up/down on the first or last line: earlier messages · ctrl+r: search them
  @: name a file · !command: run it in your shell; the agent sees the result with your next message
  alt+v, or ctrl+v where the terminal passes it on: paste the clipboard's image · a pasted image path attaches it
  tab or → in the empty prompt: take the guessed next message · vim keys: /config
Moving
  esc: close what is open, or interrupt the agent · esc twice: clear what is typed
  pageup/pagedown or the mouse wheel: scroll · ctrl+end: newest text
  click a step to open it · ctrl+o: open or close them all · drag to select, ctrl+c to copy it
  shift+tab or alt+m: next permission mode · alt+p: model and agent · ctrl+c twice: leave
  ctrl+t or /tasks: sub-agents and background tasks · enter opens one · x stops it
Commands
  /mcp add [--env KEY=VALUE]... [--header \"Key: Value\"]... [--scope WORD] NAME COMMAND [ARGS...], or NAME URL
  /mcp remove [--scope WORD] NAME: change the agent's own MCP servers; abc shows what will happen and asks first
  /resume ID: open that session · /jobs edit terra: the model for a kind of sub-agent job";

#[derive(Clone, Copy, PartialEq)]
pub enum Panel {
    Status,
    Usage,
    Mcp,
    Help,
}

#[derive(Default)]
pub struct Facts {
    pub hello: Hello,
    pub ready: SessionReady,
    pub started: bool, // a session has been ready
    pub ended: bool,
    pub reading: bool, // the limits are being read
    pub counted: bool, // the turn's tokens came before its end
    pub counts: Vec<String>,
    pub usage: UsageUpdated,
    pub plans: Vec<PlanLimits>, // those of the other agents
}

#[derive(Clone, Copy, PartialEq)]
pub enum Mode {
    Asks,
    Plan,
    Accepts,
    Bypasses,
    Other,
}

impl Facts {
    /// The session's agent by its name in the settings.
    pub fn agent(&self) -> &str {
        &self.ready.orchestrator
    }
    pub fn title(&self) -> &str {
        self.hello.agents.iter().find(|a| a.id == self.agent()).map_or(self.agent(), |a| &a.label)
    }
    pub fn cwd(&self) -> &str {
        if self.ready.cwd.is_empty() { &self.hello.cwd } else { &self.ready.cwd }
    }
    pub fn model(&self) -> Option<&ModelChoice> {
        self.ready.capabilities.models.iter().find(|m| Some(&m.id) == self.ready.model.as_ref())
    }
    pub fn model_label(&self) -> String {
        self.model().map(|m| m.label.clone()).or(self.ready.model.clone()).unwrap_or_default()
    }
    pub fn efforts(&self) -> &[String] {
        self.model().map(|m| &m.efforts).filter(|e| !e.is_empty()).unwrap_or(&self.ready.capabilities.efforts)
    }
    pub fn context_left(&self) -> Option<u8> {
        let (used, size) = (self.usage.context_used?, self.usage.context_size.filter(|s| *s > 0.0)?);
        Some((100.0 - used * 100.0 / size).clamp(0.0, 100.0).round() as u8)
    }

    /// The permission mode: what it lets the agent do, as far as its name says, and that name.
    pub fn mode(&self) -> (Mode, String) {
        let can = &self.ready.capabilities;
        let Some(id) = &self.ready.mode else { return (Mode::Asks, String::new()) };
        let at = can.modes.iter().position(|m| m.id == *id);
        let label = at.map_or(id, |n| &can.modes[n].label);
        let words = format!("{id} {label}").to_lowercase();
        let says = |any: &[&str]| any.iter().any(|word| words.contains(word));
        let mode = if can.plan_mode_id.as_ref() == Some(id) {
            Mode::Plan
        } else if says(&["bypass", "skip", "danger", "yolo", "full access"]) {
            Mode::Bypasses
        } else if says(&["accept", "auto edit", "autoedit"]) {
            Mode::Accepts
        } else if at == Some(0) {
            Mode::Asks
        } else {
            Mode::Other
        };
        (mode, label.to_lowercase())
    }

    pub fn changed(&mut self, now: StateChanged) {
        let ready = &mut self.ready;
        ready.model = now.model.or(ready.model.take());
        ready.effort = now.effort.or(ready.effort.take());
        ready.mode = now.mode.or(ready.mode.take());
        ready.fast = now.fast.or(ready.fast);
    }

    /// What an update leaves out stays as it was; each limit is kept by its name.
    pub fn used(&mut self, now: UsageUpdated) {
        self.reading &= now.answers.is_none();
        let usage = &mut self.usage;
        usage.context_used = now.context_used.or(usage.context_used);
        usage.context_size = now.context_size.or(usage.context_size);
        usage.cost_usd = now.cost_usd.or(usage.cost_usd);
        if now.tokens.values().any(|n| *n > 0) {
            (usage.tokens, self.counted) = (now.tokens, true);
        }
        if now.answers.as_deref() == Some("read_limits") {
            usage.limits.clear(); // it gives all there are
        }
        for limit in now.limits {
            match usage.limits.iter_mut().find(|l| l.name == limit.name) {
                Some(old) => *old = limit,
                None => usage.limits.push(limit),
            }
        }
    }

    /// What is known of another agent's plan now, in the place it had.
    pub fn plan(&mut self, now: PlanLimits) {
        match self.plans.iter_mut().find(|plan| plan.plan == now.plan) {
            Some(old) => *old = now,
            None => self.plans.push(now),
        }
    }

    /// A turn ended: its tokens, unless they came before; a turn that ran no model has none, and the last ones stay.
    pub fn turn_ended(&mut self, tokens: BTreeMap<String, i64>) {
        if !self.counted && tokens.values().any(|n| *n > 0) {
            self.usage.tokens = tokens;
        }
    }

    // --- the panels ---

    pub fn panel(&self, panel: Panel) -> Vec<Vec<Run>> {
        let (title, rows) = match panel {
            Panel::Status => ("Status".into(), self.status()),
            Panel::Usage => (format!("Usage · {}", self.title()), self.usage()),
            Panel::Mcp => ("MCP servers".into(), self.mcp()),
            Panel::Help => return self.help(),
        };
        let short = rows.iter().map(|(name, _)| name.width()).filter(|w| *w <= NAME_MOST).max().unwrap_or(0);
        let mut lines: Vec<Vec<Run>> = vec![vec![(title, "ACCENT b")]];
        for (name, value) in rows {
            if name.width() > NAME_MOST {
                lines.push(vec![(format!("  {name}"), "DIM")]);
                lines.push(vec![(format!("    {value}"), "TEXT")]);
            } else {
                let gap = " ".repeat(short + 2 - name.width());
                lines.push(vec![(format!("  {name}{gap}"), "DIM"), (value, "TEXT")]);
            }
        }
        if panel == Panel::Usage {
            lines.extend(self.other_plans(Local::now()));
            lines.extend(self.counts.iter().map(|line| vec![(line.clone(), "DIM")]));
        }
        lines
    }

    fn context(&self) -> String {
        match (self.usage.context_used, self.usage.context_size) {
            (Some(used), Some(size)) => {
                let left = self.context_left().map(|n| format!(" · {n}% left")).unwrap_or_default();
                format!("{} of {} tokens used{left}", grouped(used as i64), grouped(size as i64))
            }
            _ => "not reported yet".into(),
        }
    }

    fn status(&self) -> Vec<(String, String)> {
        let ready = &self.ready;
        let named = |label: &str, id: &Option<String>| match id {
            Some(id) if !label.is_empty() && !label.eq_ignore_ascii_case(id) => format!("{label} ({id})"),
            Some(id) => id.clone(),
            None => "not reported".into(),
        };
        let mut rows = vec![
            ("Agent", format!("{} {}", self.title(), ready.version.as_deref().unwrap_or("version not reported"))),
            ("Session", ready.session_id.clone().unwrap_or_else(|| "not started".into())),
        ];
        rows.extend(ready.name.clone().map(|name| ("Name", name)));
        rows.push(("Folder", self.cwd().into()));
        rows.push(("Model", named(&self.model_label(), &ready.model)));
        rows.push(("Effort", ready.effort.clone().unwrap_or_else(|| "not reported".into())));
        rows.push(("Mode", named(&self.mode().1, &ready.mode)));
        if let Some(fast) = &ready.capabilities.fast {
            let on = match fast.description.as_str() {
                _ if ready.fast != Some(true) => "off".into(),
                "" => "on".into(),
                about => format!("on ({about})"),
            };
            rows.push(("Fast", on));
        }
        rows.push(("Context", self.context()));
        rows.push((
            "MCP servers",
            match ready.mcp_servers.len() {
                0 => "none named".into(),
                n => format!("{n} (/mcp lists them)"),
            },
        ));
        rows.push(("Settings", self.hello.settings_path.clone().unwrap_or_else(|| "none".into())));
        let mut rows: Vec<(String, String)> = rows.into_iter().map(|(name, value)| (name.into(), value)).collect();
        rows.extend(self.usage.limits.iter().map(|limit| (limit_name(limit), limit_words(limit, Local::now()))));
        rows
    }

    fn usage(&self) -> Vec<(String, String)> {
        let usage = &self.usage;
        let mut rows = vec![("Context".to_string(), self.context())];
        for limit in &usage.limits {
            rows.push((limit_name(limit), format!("{} {}", bar(limit.used_percent), limit_words(limit, Local::now()))));
        }
        if self.reading {
            rows.push(("Limits".into(), "reading…".into()));
        } else if usage.limits.is_empty() {
            rows.push(("Limits".into(), "none reported".into()));
        }
        let spent = usage.tokens.iter().filter(|(_, n)| **n > 0);
        let spent = spent.map(|(name, n)| format!("{} {}", plain_name(name).replace(" tokens", ""), grouped(*n)));
        let last = Some(spent.collect::<Vec<_>>().join(" · ")).filter(|said| !said.is_empty());
        rows.push(("Last turn's tokens".into(), last.unwrap_or_else(|| "none reported yet".into())));
        rows.extend(usage.cost_usd.map(|cost| ("Session cost".to_string(), format!("${cost:.2}"))));
        rows
    }

    /// The other agents' plans: each under its name, with how old its figures are when they are not of now.
    fn other_plans(&self, now: DateTime<Local>) -> Vec<Vec<Run>> {
        if self.plans.is_empty() {
            return Vec::new();
        }
        let names = self.plans.iter().flat_map(|plan| &plan.limits).map(|limit| limit_name(limit).width());
        let short = names.max().unwrap_or(0);
        let mut lines = vec![vec![("Other plans".into(), "ACCENT b")]];
        // one with nothing to say is told of in the line of another, as agy's two plans are when agy is not here
        let told = |plan: &&PlanLimits| plan.reading || plan.note.is_some() || !plan.limits.is_empty();
        for plan in self.plans.iter().filter(told) {
            let read = plan.read_at.as_deref().and_then(|at| DateTime::parse_from_rfc3339(at).ok());
            let age = read.map(|at| now - at.with_timezone(&Local)).filter(|age| *age >= TimeDelta::minutes(1));
            let said = [
                age.map(|age| format!("read {} ago", span(age))),
                plan.note.clone(),
                plan.reading.then(|| "reading…".into()),
            ];
            let said: String = said.into_iter().flatten().map(|said| format!(" · {said}")).collect();
            lines.push(vec![(format!("  {}", plan.title), "TEXT"), (said, "DIM")]);
            for limit in &plan.limits {
                let name = limit_name(limit);
                let gap = " ".repeat(short + 2 - name.width());
                let left = format!("{} {}", bar(limit.used_percent), limit_words(limit, now));
                lines.push(vec![(format!("    {name}{gap}"), "DIM"), (left, "TEXT")]);
            }
        }
        lines
    }

    fn mcp(&self) -> Vec<(String, String)> {
        let servers = &self.ready.mcp_servers;
        if servers.is_empty() {
            return vec![(String::new(), "This session has none.".into())];
        }
        servers.iter().map(|s| (s.name.clone(), s.status.clone())).collect()
    }

    fn help(&self) -> Vec<Vec<Run>> {
        let style = |line: &str| if line.starts_with(' ') { "TEXT" } else { "ACCENT b" };
        let mut lines: Vec<Vec<Run>> = HELP.lines().map(|line| vec![(line.to_string(), style(line))]).collect();
        let theirs = &self.ready.slash_commands;
        if !theirs.is_empty() {
            lines.push(vec![(format!("{}'s own commands", self.title()), "ACCENT b")]);
        }
        lines.extend(theirs.iter().map(|c| vec![(format!("  /{}  {}", c.name, c.description), "TEXT")]));
        lines
    }
}

fn limit_name(limit: &RateLimit) -> String {
    limit.label.clone().unwrap_or_else(|| plain_name(&limit.name))
}

fn limit_words(limit: &RateLimit, now: DateTime<Local>) -> String {
    let used = limit.used_percent.map_or("use not reported".into(), |n| format!("{n:.0}% used"));
    let resets = limit.resets_at.as_deref().and_then(|at| resets(at, now));
    [Some(used), resets, limit.status.clone()].into_iter().flatten().collect::<Vec<_>>().join(" · ")
}

/// "14:30", with the date when it is not today.
pub fn clock(at: &str, now: DateTime<Local>) -> Option<String> {
    let at = DateTime::parse_from_rfc3339(at.trim()).ok()?.with_timezone(&Local);
    Some(at.format(if at.date_naive() == now.date_naive() { "%H:%M" } else { "%-d %b %H:%M" }).to_string())
}

/// "resets in 2h 14m (14:30)"
fn resets(at: &str, now: DateTime<Local>) -> Option<String> {
    let clock = clock(at, now)?;
    let left = DateTime::parse_from_rfc3339(at.trim()).ok()?.with_timezone(&Local) - now;
    Some(if left <= TimeDelta::zero() {
        format!("reset at {clock}")
    } else {
        format!("resets in {} ({clock})", span(left))
    })
}

/// How long, in two words at most.
pub fn span(time: TimeDelta) -> String {
    let (days, hours, minutes) = (time.num_days(), time.num_hours() % 24, time.num_minutes() % 60);
    match (days, hours, minutes) {
        (0, 0, 0) => format!("{}s", time.num_seconds()),
        (0, 0, _) => format!("{minutes}m"),
        (0, ..) => format!("{hours}h {minutes}m"),
        _ => format!("{days}d {hours}h"),
    }
}

/// Something used never draws as nothing, and the bar is full only when nothing is left.
fn bar(used: Option<f64>) -> String {
    let share = used.unwrap_or(0.0).clamp(0.0, 100.0) / 100.0;
    let full = (share * BAR as f64).round() as usize;
    let full = full.max(usize::from(share > 0.0)).min(if share < 1.0 { BAR - 1 } else { BAR });
    "█".repeat(full) + &"░".repeat(BAR - full)
}

/// An agent's own name for a count, made readable: `cachedInputTokens` is "cached input tokens".
fn plain_name(name: &str) -> String {
    let mut out = String::new();
    for c in name.chars() {
        if c.is_uppercase() && out.chars().last().is_some_and(char::is_alphanumeric) {
            out.push(' ');
        }
        out.extend(if c == '_' { ' ' } else { c }.to_lowercase());
    }
    out
}

pub fn grouped(n: i64) -> String {
    let digits = n.abs().to_string();
    let mut out = String::new();
    for (at, c) in digits.chars().enumerate() {
        if at > 0 && (digits.len() - at).is_multiple_of(3) {
            out.push(',');
        }
        out.push(c);
    }
    if n < 0 { format!("-{out}") } else { out }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_update_keeps_what_it_does_not_name() {
        let mut facts = Facts { reading: true, ..Default::default() };
        let limit = |name: &str, used| RateLimit { name: name.into(), used_percent: Some(used), ..Default::default() };
        facts.used(UsageUpdated {
            context_used: Some(50.0),
            context_size: Some(200.0),
            limits: vec![limit("a", 1.0)],
            ..Default::default()
        });
        assert!(facts.reading);
        let read = Some("read_limits".into());
        facts.used(UsageUpdated {
            limits: vec![limit("b", 2.0), limit("c", 3.0)],
            answers: read, // all there are: "a" is one no more
            ..Default::default()
        });
        facts.used(UsageUpdated { limits: vec![limit("c", 4.0)], ..Default::default() });
        assert_eq!((facts.context_left(), facts.reading), (Some(75), false));
        assert_eq!(facts.usage.limits.iter().map(|l| l.used_percent.unwrap()).collect::<Vec<_>>(), [2.0, 4.0]);
    }

    #[test]
    fn a_reset_is_told_by_the_time_left() {
        let now = DateTime::parse_from_rfc3339("2026-12-16T10:00:00Z").unwrap().with_timezone(&Local);
        assert!(resets("2026-12-16T12:14:00Z", now).unwrap().starts_with("resets in 2h 14m ("));
        assert!(resets("2026-12-19T14:00:00+00:00", now).unwrap().starts_with("resets in 3d 4h ("));
        assert!(resets("2026-12-16T09:00:00Z", now).unwrap().starts_with("reset at"));
        assert_eq!(resets("soon", now), None);
    }

    #[test]
    fn counts_and_bars_read_well() {
        assert_eq!((grouped(1234567), grouped(-12), grouped(999)), ("1,234,567".into(), "-12".into(), "999".into()));
        assert_eq!(
            (plain_name("cachedInputTokens"), plain_name("five_hour")),
            ("cached input tokens".into(), "five hour".into())
        );
        let full = |used| bar(Some(used)).matches('█').count();
        assert_eq!((full(0.0), full(0.1), full(99.9), full(100.0)), (0, 1, BAR - 1, BAR));
    }
}
