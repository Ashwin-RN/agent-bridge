//! abc's settings as `/config` shows them: each a row with its values. abc (Python) keeps and saves them;
//! this shows them as it last gave them, by the names in the file.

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
                "off",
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
    let random = Item::new(crate::theme::RANDOM_SCENE, "Random", "Another one each time abc opens");
    let scenes = [random].into_iter().chain(cycles).chain(looks).chain([none]).collect();
    rows.push(row("scene", "Scene", scenes, crate::theme::DEFAULT_SCENE));
    rows.push(row(
        "strip",
        "Working strip",
        on_off("A band of the scene's colours on the prompt while abc works"),
        "on",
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
    pub fn values(&self, facts: &Facts) -> List {
        let mut items = vec![Item::new(NONE, "Nothing saved", self.usual)];
        items.extend(self.values.iter().cloned());
        let now = saved(facts, &self.key).unwrap_or_default();
        let mut list = List::new(What::Setting(self.id()), self.label, items, Some(now));
        if self.values.is_empty() {
            list.note = "This session lists none yet.".into();
        }
        list
    }

    /// What abc is to save for a value picked.
    pub fn saves(&self, picked: &str) -> Value {
        let value = match (self.key[0].as_str(), picked) {
            (_, NONE) => Value::Null,
            ("vim", word) => json!(word == "on"),
            (_, word) => json!(word),
        };
        json!({"key": self.key, "value": value})
    }
    /// Its key as one word.
    pub fn id(&self) -> String {
        self.key.join("/")
    }
}

pub fn list(rows: &[Setting], facts: &Facts, at: &str) -> List {
    let item = |row: &Setting| {
        let now = saved(facts, &row.key);
        let value = now.as_ref().map(|v| row.values.iter().find(|i| i.id == *v).map_or(v.as_str(), |i| &i.label));
        Item::new(&row.id(), row.label, value.unwrap_or(row.usual))
    };
    let mut list = List::new(What::Settings, "Settings", rows.iter().map(item).collect(), None);
    list.at = list.items.iter().position(|item| item.id == at).unwrap_or(0);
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
    fn a_value_is_given_to_abc_under_its_key_and_shown_by_its_name() {
        let mut facts = facts();
        let rows = all(&facts, &Themes::read());
        let (model, vim) = (row(&facts, "Model"), row(&facts, "Vim keys"));
        assert_eq!(rows[model].saves("m"), json!({"key": ["agents", "codex", "model"], "value": "m"}));
        assert_eq!(rows[model].saves(NONE)["value"], Value::Null);
        assert_eq!(rows[vim].saves("off")["value"], json!(false));
        assert_eq!(saved(&facts, &rows[vim].key).as_deref(), Some("on"));
        facts.hello.settings = json!({"agents": {"codex": {"model": "m"}}});
        let list = list(&rows, &facts, "vim");
        assert_eq!((list.items[model].description.as_str(), list.at), ("M", vim));
    }

    #[test]
    fn a_mode_that_asks_nothing_is_not_offered() {
        let facts = facts();
        let modes = all(&facts, &Themes::read())[row(&facts, "Permission mode")].values(&facts);
        assert!(modes.items.iter().any(|i| i.id == "ask") && !modes.items.iter().any(|i| i.id == "full-access"));
    }
}
