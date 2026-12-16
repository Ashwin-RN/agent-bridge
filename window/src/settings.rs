//! abc's settings as `/config` shows them: each a row with its values. What is saved is kept by abc (Python); this
//! holds a copy, by the names in the file.

use crate::dialog::{Item, List, What};
use crate::facts::Facts;
use crate::theme::Themes;
use serde_json::{Value, json};

/// Stands for "nothing saved" in a list of values.
const NONE: &str = "";

pub struct Setting {
    pub key: Vec<String>,
    label: &'static str,
    values: Vec<Item>,
    /// What holds when nothing is saved.
    usual: &'static str,
}

/// The rows, for the agent of this session and for abc itself.
pub fn all(facts: &Facts, themes: &Themes) -> Vec<Setting> {
    let on_off = |on: &str| vec![Item::new("on", "On", on), Item::new("off", "Off", "")];
    let row = |key: &str, label, values, usual| Setting { key: vec![key.into()], label, values, usual };
    let agent = facts.agent().to_string();
    let of_agent = |key: &str, label, values| Setting {
        key: vec!["agents".into(), agent.clone(), key.into()],
        label,
        values,
        usual: "the agent's own",
    };
    let can = &facts.ready.capabilities;
    let agents = facts.hello.agents.iter().map(|a| Item::new(&a.id, &a.label, &a.description)).collect();
    let mut rows = vec![row("default_agent", "Agent abc starts with", agents, "the best with room on its plan")];
    if facts.hello.agents.iter().any(|a| a.id == agent) {
        let models = can.models.iter().map(|m| Item::new(&m.id, &m.label, &m.description)).collect();
        let saved = saved(facts, &["agents", &agent, "model"]);
        let model = can.models.iter().find(|m| Some(&m.id) == saved.as_ref());
        let efforts = model.map(|m| &m.efforts[..]).filter(|e| !e.is_empty()).unwrap_or(facts.efforts());
        let asks = can.modes.iter().filter(|m| !can.unattended_modes.contains(&m.id));
        rows.push(of_agent("model", "Model", models));
        rows.push(of_agent("effort", "Effort", efforts.iter().map(|e| Item::new(e, e, "")).collect()));
        rows.push(of_agent(
            "mode",
            "Permission mode",
            asks.map(|m| Item::new(&m.id, &m.label, &m.description)).collect(),
        ));
        rows.push(if agent == "claude" {
            row(
                "guess",
                "Next-message guess",
                on_off("A small extra request of your Claude plan after each reply"),
                "on",
            )
        } else {
            let about = "Sends your last message and the end of each reply to a free NVIDIA model";
            row("guess_nvidia", "Next-message guess by NVIDIA", on_off(about), "off")
        });
    }
    rows.push(row("vim", "Vim keys", on_off(""), "off"));
    let looks = themes.themes.iter().map(|t| Item::new(&t.id, &t.label, &t.about)).collect();
    rows.push(row("theme", "Theme", looks, crate::theme::DEFAULT_THEME));
    let cycles = themes.cycles.iter().map(|c| Item::new(&c.id, &c.label, &c.about));
    let looks = themes.looks.iter().filter(|l| l.listed).map(|l| Item::new(&l.id, &l.label, &l.about));
    let none = Item::new(crate::theme::NO_SCENE, "Off", "abc's mark and colours, with no scene");
    rows.push(row("scene", "Scene", cycles.chain(looks).chain([none]).collect(), crate::theme::DEFAULT_SCENE));
    rows.push(row(
        "strip",
        "Working strip",
        on_off("A band of the scene's colours on the prompt while abc works"),
        "off",
    ));
    rows
}

/// A saved value as a word; None when nothing is saved.
pub fn saved<S: AsRef<str>>(facts: &Facts, key: &[S]) -> Option<String> {
    let value = key.iter().try_fold(&facts.hello.settings, |at, part| at.get(part.as_ref()))?;
    match value {
        Value::Bool(on) => Some(if *on { "on" } else { "off" }.into()),
        Value::String(word) => Some(word.clone()),
        _ => None,
    }
}

impl Setting {
    /// The list of its values.
    pub fn values(&self, n: usize, facts: &Facts) -> List {
        let mut items = vec![Item::new(NONE, "Nothing saved", self.usual)];
        items.extend(self.values.iter().cloned());
        let now = saved(facts, &self.key).unwrap_or_default();
        let mut list = List::new(What::Setting(n), self.label, items, Some(now));
        if self.values.is_empty() {
            list.note = "This session lists none yet.".into();
        }
        list
    }

    /// Takes a value into the copy; gives what abc is to save.
    pub fn take(&self, picked: &str, facts: &mut Facts) -> Value {
        let value = match (self.key[0].as_str(), picked) {
            (_, NONE) => Value::Null,
            ("vim", word) => json!(word == "on"),
            (_, word) => json!(word),
        };
        let mut at = &mut facts.hello.settings;
        for part in &self.key {
            if !at.is_object() {
                *at = json!({});
            }
            at = &mut at[part];
        }
        *at = value.clone();
        json!({"key": self.key, "value": value})
    }
}

pub fn list(rows: &[Setting], facts: &Facts, at: usize) -> List {
    let item = |row: &Setting| {
        let now = saved(facts, &row.key);
        let value = now.as_ref().map(|v| row.values.iter().find(|i| i.id == *v).map_or(v.as_str(), |i| &i.label));
        Item::new(&row.key.join("/"), row.label, value.unwrap_or(row.usual))
    };
    let mut list = List::new(What::Settings, "Settings", rows.iter().map(item).collect(), None);
    list.at = at;
    list.note = "The look and vim keys change now, the rest from the next start.".into();
    list
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::contract::{Capabilities, Choice, Hello, ModelChoice, SessionReady};

    fn facts() -> Facts {
        let agent = Choice { id: "codex".into(), label: "Codex".into(), ..Default::default() };
        let model =
            ModelChoice { id: "m".into(), label: "M".into(), efforts: vec!["low".into()], ..Default::default() };
        let mode = |id: &str| Choice { id: id.into(), label: id.into(), ..Default::default() };
        let modes = vec![mode("ask"), mode("full-access")];
        let unattended_modes = vec!["full-access".into()];
        let capabilities = Capabilities { models: vec![model], modes, unattended_modes, ..Default::default() };
        Facts {
            hello: Hello { agents: vec![agent], settings: json!({"vim": true}), ..Default::default() },
            ready: SessionReady { orchestrator: "codex".into(), capabilities, ..Default::default() },
            ..Default::default()
        }
    }
    fn row(facts: &Facts, label: &str) -> usize {
        all(facts, &Themes::read()).iter().position(|r| r.label == label).unwrap()
    }

    #[test]
    fn a_value_taken_is_shown_and_given_to_abc_under_its_key() {
        let mut facts = facts();
        let n = row(&facts, "Model");
        let rows = all(&facts, &Themes::read());
        assert_eq!(rows[n].take("m", &mut facts), json!({"key": ["agents", "codex", "model"], "value": "m"}));
        assert_eq!(list(&rows, &facts, n).items[n].description, "M");
        assert_eq!(rows[n].take(NONE, &mut facts)["value"], Value::Null);
        assert_eq!(saved(&facts, &rows[n].key), None);
        let vim = row(&facts, "Vim keys");
        assert_eq!(saved(&facts, &rows[vim].key).as_deref(), Some("on"));
        assert_eq!(rows[vim].take("off", &mut facts)["value"], json!(false));
    }

    #[test]
    fn a_mode_that_asks_nothing_is_not_offered() {
        let facts = facts();
        let modes = all(&facts, &Themes::read())[row(&facts, "Permission mode")].values(0, &facts);
        assert!(modes.items.iter().any(|i| i.id == "ask") && !modes.items.iter().any(|i| i.id == "full-access"));
    }
}
