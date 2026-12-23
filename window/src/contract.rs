//! The link to abc (Python), one JSON-RPC object a line. abc sends the events of `contract.py` by their class names,
//! `Hello` first; the window sends the calls of its `WindowCalls`, each answered with its result or with the line that
//! says why it was refused. A field that says nothing is left out, so every field here has a default.

use serde::Deserialize;
use serde::de::DeserializeOwned;
use serde_json::{Value, json};
use std::collections::BTreeMap;

/// A struct of the contract, each of its fields with a default.
macro_rules! said {
    ($($(#[$about:meta])* $name:ident { $($(#[$on:meta])* $field:ident: $type:ty),* $(,)? })*) => {$(
        $(#[$about])*
        #[derive(Debug, Clone, Default, PartialEq, Deserialize)]
        #[serde(default)]
        pub struct $name { $($(#[$on])* pub $field: $type),* }
    )*};
}

said! {
    Hello {
        version: String,
        cwd: String,
        home: String,
        settings: Value,
        settings_path: Option<String>,
        agents: Vec<Choice>,
        history: Vec<String>,
        prompt: String,
        pick_session: bool,
    }
    Choice { id: String, label: String, description: String }
    ModelChoice {
        id: String,
        label: String,
        description: String,
        efforts: Vec<String>,
        default_effort: Option<String>,
    }
    Capabilities {
        models: Vec<ModelChoice>,
        efforts: Vec<String>,
        modes: Vec<Choice>,
        plan_mode_id: Option<String>,
        switch_model: bool,
        switch_effort: bool,
        switch_mode: bool,
        images: bool,
        stop_task: bool,
        sessions: bool,
        unattended_modes: Vec<String>,
        fast: Option<Choice>,
    }
    SlashCommand { name: String, description: String, argument_hint: String, source: String }
    McpServer { name: String, status: String }
    SessionReady {
        session_id: Option<String>,
        model: Option<String>,
        effort: Option<String>,
        mode: Option<String>,
        cwd: String,
        capabilities: Capabilities,
        slash_commands: Vec<SlashCommand>,
        mcp_servers: Vec<McpServer>,
        orchestrator: String,
        version: Option<String>,
        name: Option<String>,
        fast: Option<bool>,
    }
    /// One step of the agent's work (`stream_events.StreamEvent`); with no `kind`, a message of the user's
    /// (`contract.UserMessage`).
    Step {
        kind: String,
        text: Option<String>,
        tool: Option<String>,
        input: Value,
        output: Option<String>,
        exit_code: Option<i64>,
        path: Option<String>,
        item_id: Option<String>,
        parent_id: Option<String>,
        status: Option<String>,
    }
    PastTurn { entries: Vec<Step>, status: String, error: Option<String> }
    ApprovalOption { id: String, label: String, kind: String, description: String, wording: String }
    QuestionOption { label: String, description: String }
    Question {
        id: String,
        text: String,
        header: String,
        options: Vec<QuestionOption>,
        multi_select: bool,
        allow_text: bool,
    }
    ApprovalRequested {
        request_id: String,
        kind: String,
        title: String,
        options: Vec<ApprovalOption>,
        input: Value,
        detail: Option<String>,
        can_edit_input: bool,
        edit_text: Option<String>,
        questions: Vec<Question>,
        can_add_message: bool,
        parent_id: Option<String>,
        heading: String,
        about: String,
        question: String,
        diff: Option<String>,
        task_id: Option<String>,
    }
    TaskUpdated {
        task_id: String,
        state: String,
        kind: String,
        label: Option<String>,
        detail: Option<String>,
        job_id: Option<String>,
        backend: Option<String>,
        usage: Option<BTreeMap<String, i64>>,
        item_id: Option<String>,
        name: Option<String>,
        model: Option<String>,
        activity: bool,
        messages: bool,
        ran_on: Option<String>,
    }
    TaskAnswer { task_id: String, text: String, name: Option<String>, label: Option<String> }
    RateLimit {
        name: String,
        used_percent: Option<f64>,
        resets_at: Option<String>,
        status: Option<String>,
        label: Option<String>,
    }
    UsageUpdated {
        context_used: Option<f64>,
        context_size: Option<f64>,
        tokens: BTreeMap<String, i64>,
        cost_usd: Option<f64>,
        limits: Vec<RateLimit>,
        answers: Option<String>,
    }
    PlanLimits {
        plan: String,
        title: String,
        limits: Vec<RateLimit>,
        read_at: Option<String>,
        note: Option<String>,
        reading: bool,
    }
    StateChanged { model: Option<String>, effort: Option<String>, mode: Option<String>, fast: Option<bool> }
    SessionInfo {
        session_id: String,
        name: Option<String>,
        preview: String,
        used_at: Option<f64>,
        made_by: Option<String>,
        current: bool,
    }
    SessionList { sessions: Vec<SessionInfo>, cursor: Option<String>, next_cursor: Option<String> }
    McpChangeReady { change_id: String, lines: Vec<String>, loads: String }
    AgentColumn {
        agent: String,
        title: String,
        models: Vec<ModelChoice>,
        efforts: Vec<String>,
        model: Option<String>,
        effort: Option<String>,
        plan: String,
        here: bool,
        refused: String,
    }
}

#[derive(Debug, Deserialize)]
#[serde(tag = "method", content = "params")]
pub enum Event {
    Hello(Box<Hello>),
    SessionReady(Box<SessionReady>),
    #[serde(rename_all = "snake_case")]
    SessionHistory {
        #[serde(default)]
        turns: Vec<PastTurn>,
        #[serde(default)]
        older: bool,
    },
    SessionEnded {
        #[serde(default)]
        reason: String,
        error: Option<String>,
    },
    SessionList(SessionList),
    Cleared {},
    UserMessage {
        text: String,
    },
    Working {
        on: bool,
    },
    Waiting {
        #[serde(default)]
        queued: Vec<String>,
        #[serde(default)]
        steering: Vec<String>,
    },
    GivenBack {
        text: String,
    },
    /// When abc sends "continue" by itself; None when it does not, or no longer.
    Resuming {
        at: Option<String>,
    },
    PlanLimits(PlanLimits),
    TurnStarted {
        #[serde(default)]
        origin: String,
    },
    Activity {
        event: Box<Step>,
    },
    TurnEnded {
        #[serde(default)]
        status: String,
        error: Option<String>,
        #[serde(default)]
        usage: BTreeMap<String, i64>,
    },
    ApprovalRequested(Box<ApprovalRequested>),
    ApprovalClosed {
        request_id: String,
    },
    TaskUpdated(Box<TaskUpdated>),
    TaskActivity {
        task_id: String,
        event: Box<Step>,
    },
    TaskAnswer(TaskAnswer),
    UsageUpdated(UsageUpdated),
    StateChanged(StateChanged),
    CommandsChanged {
        #[serde(default)]
        slash_commands: Vec<SlashCommand>,
    },
    CallFailed {
        #[serde(default)]
        call: String,
        message: String,
    },
    MessageGuess {
        text: String,
    },
    Notice {
        text: String,
    },
    McpChangeReady(McpChangeReady),
    McpChanged {
        #[serde(default)]
        lines: Vec<String>,
    },
    /// Told by `Waiting` and `GivenBack` too, which is all the window needs of them.
    SteerDelivered {},
    SteerReturned {},
}

pub enum Incoming {
    Event(Event),
    /// The answer to a call, by its number.
    Answer(u64, Result<Value, String>),
    /// A line this window cannot read: the two sides do not fit, which the user is to see.
    Unread(String),
}

pub fn read(line: &[u8]) -> Incoming {
    let unread = |why: serde_json::Error| {
        Incoming::Unread(format!("abc's window could not read what abc said: {why}: {}", String::from_utf8_lossy(line)))
    };
    let value: Value = match serde_json::from_slice(line) {
        Ok(value) => value,
        Err(why) => return unread(why),
    };
    if let Some(id) = value.get("id").and_then(Value::as_u64) {
        let refused = value.pointer("/error/message").and_then(Value::as_str).map(String::from);
        return Incoming::Answer(id, refused.map_or_else(|| Ok(value["result"].clone()), Err));
    }
    serde_json::from_value(value).map_or_else(unread, Incoming::Event)
}

pub fn call(id: u64, method: &str, params: Value) -> String {
    json!({"id": id, "method": method, "params": params}).to_string() + "\n"
}

/// A value inside an answer, in the shape the contract gives it.
pub fn shaped<T: DeserializeOwned + Default>(value: Value) -> T {
    serde_json::from_value(value).unwrap_or_default()
}

#[cfg(test)]
mod tests {
    use super::*;

    /// `tests/test_window.py` keeps the file to what the Python side sends today: every event there is.
    #[test]
    fn every_event_abc_sends_is_read() {
        for line in include_str!("../tests/events.jsonl").lines() {
            match read(line.as_bytes()) {
                Incoming::Unread(why) => panic!("{why}"),
                Incoming::Answer(..) => panic!("an event, not an answer: {line}"),
                Incoming::Event(_) => {}
            }
        }
    }
}
