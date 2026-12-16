//! The link to abc (Python), one JSON-RPC object a line. abc sends the events of `contract.py` by their class names,
//! and `Hello` first; the window sends the calls of its `Orchestrator`, each answered with nothing or with an error
//! fit to show. What this window does not know is skipped.

use serde::Deserialize;
use serde_json::{Value, json};

#[derive(Debug, Deserialize)]
pub struct Hello {
    pub version: String,
    pub cwd: String,
    pub home: String,
    pub hour: u32,
    #[serde(default)]
    pub settings: Settings,
}

#[derive(Debug, Default, Deserialize)]
pub struct Settings {
    pub theme: Option<String>,
    pub scene: Option<String>,
}

#[derive(Debug, Clone, Default, Deserialize)]
#[serde(default)]
pub struct Choice {
    pub id: String,
    pub label: String,
}

#[derive(Debug, Clone, Default, Deserialize)]
#[serde(default)]
pub struct Capabilities {
    pub models: Vec<Choice>,
    pub modes: Vec<Choice>,
    pub plan_mode_id: Option<String>,
}

#[derive(Debug, Default, Deserialize)]
#[serde(default)]
pub struct SessionReady {
    pub model: Option<String>,
    pub effort: Option<String>,
    pub mode: Option<String>,
    pub cwd: String,
    pub capabilities: Capabilities,
    pub orchestrator: String,
    pub version: Option<String>,
    pub name: Option<String>,
}

/// One step of the agent's work (`stream_events.StreamEvent`).
#[derive(Debug, Clone, Default, Deserialize)]
#[serde(default)]
pub struct Step {
    pub kind: String,
    pub text: Option<String>,
    pub tool: Option<String>,
    pub input: Value,
    pub output: Option<String>,
    pub exit_code: Option<i64>,
    pub path: Option<String>,
    pub item_id: Option<String>,
    pub parent_id: Option<String>,
    pub status: Option<String>,
}

#[derive(Debug, Deserialize)]
pub struct PastTurn {
    /// A step, or with no `kind` a message of the user's (`contract.UserMessage`).
    #[serde(default)]
    pub entries: Vec<Step>,
    #[serde(default)]
    pub status: String,
    pub error: Option<String>,
}

#[derive(Debug, Deserialize)]
#[serde(tag = "method", content = "params")]
pub enum Event {
    Hello(Hello),
    SessionReady(Box<SessionReady>),
    SessionHistory {
        turns: Vec<PastTurn>,
        #[serde(default)]
        older: bool,
    },
    SessionEnded {
        #[serde(default)]
        reason: String,
        error: Option<String>,
    },
    TurnStarted {},
    Activity {
        event: Box<Step>,
    },
    TurnEnded {
        #[serde(default)]
        status: String,
        error: Option<String>,
    },
    UsageUpdated {
        context_used: Option<f64>,
        context_size: Option<f64>,
    },
    StateChanged {
        model: Option<String>,
        effort: Option<String>,
        mode: Option<String>,
    },
    CallFailed {
        message: String,
    },
    Notice {
        text: String,
    },
}

pub enum Incoming {
    Event(Event),
    /// A call was refused, with the line that says why.
    Refused(u64, String),
}

pub fn read(line: &[u8]) -> Option<Incoming> {
    let value: Value = serde_json::from_slice(line).ok()?;
    if let Some(id) = value.get("id").and_then(Value::as_u64) {
        let said = value.get("error")?.get("message")?.as_str()?.to_string();
        return Some(Incoming::Refused(id, said));
    }
    serde_json::from_value(value).ok().map(Incoming::Event)
}

pub fn call(id: u64, method: &str, params: Value) -> String {
    json!({"id": id, "method": method, "params": params}).to_string() + "\n"
}
