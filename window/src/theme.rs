//! The colours, the scenes' looks and the glyphs that go with them, all read from `assets/themes.json`.

use crate::style::{Ln, Palette, hex};
use ratatui::style::{Color, Style};
use serde::Deserialize;
use std::collections::HashMap;

#[derive(Deserialize)]
pub struct Themes {
    pub themes: Vec<Theme>,
    pub looks: Vec<Look>,
    pub cycles: Vec<Cycle>,
    pub families: HashMap<String, Family>,
    /// The scene a random opening shows, the same for as long as the window is open.
    #[serde(skip)]
    random: String,
}

#[derive(Deserialize)]
pub struct Theme {
    pub id: String,
    pub label: String,
    pub about: String,
    pub colours: HashMap<String, String>,
}

/// A scene's own colours, over the dark or the light theme's.
#[derive(Deserialize)]
pub struct Look {
    pub id: String,
    pub label: String,
    pub about: String,
    /// Offered in `/config`; a look only a scene of the day takes is not.
    pub listed: bool,
    pub family: String,
    pub dark: Shades,
    pub light: Shades,
}

#[derive(Deserialize)]
pub struct Shades {
    pub colours: HashMap<String, String>,
    /// The working strip's, from its far end to the bright bead.
    pub strip: Vec<String>,
    /// The header picture's colours, by their letters in it.
    pub picture: HashMap<char, String>,
}

/// A scene that follows the time of day: the look from each hour on.
#[derive(Deserialize)]
pub struct Cycle {
    pub id: String,
    pub label: String,
    pub about: String,
    pub hours: Vec<(u32, String)>,
}

#[derive(Deserialize)]
pub struct Family {
    pub glyphs: Vec<String>,
    /// The column of the landscape a narrow window is cut around.
    pub focus: usize,
    /// The header's picture: nine pixels by six, each with how many frames it stands.
    pub picture: Vec<(usize, Vec<String>)>,
}

/// What is in use: one theme, with one look over it or none.
pub struct Skin {
    pub palette: Palette,
    pub glyphs: Vec<String>,
    pub strip: Vec<Color>,
    /// The look's id and the column its landscape is cut around.
    pub scene: Option<(String, usize)>,
    pictures: Vec<Vec<Ln>>,
}

pub const DEFAULT_THEME: &str = "dark";
/// Another scene at each opening.
pub const RANDOM_SCENE: &str = "random";
pub const DEFAULT_SCENE: &str = RANDOM_SCENE;
pub const AUTO_SCENE: &str = "auto";
pub const NO_SCENE: &str = "off";
const GLYPHS: [&str; 5] = ["·", "✢", "✶", "✻", "✽"];
const MARK: [&str; 3] = [" ▄▀▀▀▄ ", "▄█▄▄▄█▄", "▀ ▀ ▀ ▀"];
/// Names that take one of the look's own colours, so the whole window is in them.
const FOLLOW: [(&str, &str); 6] = [
    ("METER_FILL", "ACCENT"),
    ("SCROLLBAR", "SUBTLE"),
    ("BYPASS", "ERROR"),
    ("CODE_INLINE", "ACCENT"),
    ("PROMPT_BORDER", "BRAND"),
    ("CURSOR", "BRAND"),
];

impl Themes {
    pub fn read() -> Themes {
        let text = include_str!("../assets/themes.json");
        let mut themes: Themes = serde_json::from_str(text).expect("assets/themes.json is part of the program");
        let now = std::time::UNIX_EPOCH.elapsed().unwrap_or_default().as_micros() as usize;
        let mut each = themes.each();
        themes.random = each.swap_remove(now % each.len());
        themes
    }

    /// The scenes a random opening takes from: one of each, those that follow the day in the picture of the hour.
    fn each(&self) -> Vec<String> {
        let cycles = self.cycles.iter().map(|c| &c.id).filter(|id| *id != AUTO_SCENE);
        cycles.chain(self.looks.iter().filter(|l| l.listed).map(|l| &l.id)).cloned().collect()
    }

    /// The skin of a saved theme and scene; a name there is none of takes the default.
    pub fn skin(&self, theme: Option<&str>, scene: Option<&str>, hour: u32) -> Skin {
        let by = |id: &str| self.themes.iter().find(|t| t.id == id);
        let theme = theme.and_then(by).or_else(|| by(DEFAULT_THEME)).expect("a default theme");
        let mut palette = Palette::default();
        let named = |(name, c): (&String, &String)| Some((name.clone(), hex(c)?));
        palette.0.extend(theme.colours.iter().filter_map(named));
        palette.0.insert("CURSOR".into(), palette.get("TEXT"));
        let Some(look) = self.look(scene, hour) else {
            let mark = MARK.iter().map(|m| Ln::of(palette.fg("BRAND"), format!(" {m}  "))).collect();
            let glyphs = GLYPHS.map(String::from).to_vec();
            return Skin { palette, glyphs, strip: Vec::new(), scene: None, pictures: vec![mark] };
        };
        let shades = if theme.id == "light" { &look.light } else { &look.dark };
        palette.0.extend(shades.colours.iter().filter_map(named));
        for (name, from) in FOLLOW {
            palette.0.insert(name.into(), palette.get(from));
        }
        let family = &self.families[&look.family];
        let ink = |letter: char| match letter {
            '.' => None,
            't' => Some(palette.get("TEXT")),
            'd' => Some(palette.get("DIM")),
            c => Some(shades.picture.get(&c).and_then(|c| hex(c)).unwrap_or(match c {
                'b' => palette.get("BRAND_SHIMMER"),
                _ => palette.get("BRAND"),
            })),
        };
        let pictures =
            family.picture.iter().flat_map(|(times, rows)| std::iter::repeat_n(picture(rows, ink), *times)).collect();
        let scene = Some((look.id.clone(), family.focus));
        let strip = shades.strip.iter().filter_map(|c| hex(c)).collect();
        Skin { palette, glyphs: family.glyphs.clone(), strip, scene, pictures }
    }

    /// Whether a saved theme or scene is one there is.
    pub fn has(&self, key: &str, id: &str) -> bool {
        match key {
            "theme" => self.themes.iter().any(|t| t.id == id),
            _ => {
                [DEFAULT_SCENE, NO_SCENE].contains(&id)
                    || self.cycles.iter().any(|c| c.id == id)
                    || self.looks.iter().any(|l| l.id == id)
            }
        }
    }

    fn look(&self, scene: Option<&str>, hour: u32) -> Option<&Look> {
        let find = |id: &str| {
            let cycle = self.cycles.iter().find(|c| c.id == id);
            let id = cycle.and_then(|c| c.hours.iter().rev().find(|(from, _)| hour >= *from)).map_or(id, |(_, l)| l);
            self.looks.iter().find(|l| l.id == id)
        };
        let scene = scene.unwrap_or(DEFAULT_SCENE);
        if scene == NO_SCENE { None } else { find(scene).or_else(|| find(&self.random)) }
    }
}

/// Pixel rows as lines, two pixels a cell, with a blank cell on the left and two on the right.
fn picture(rows: &[String], ink: impl Fn(char) -> Option<Color>) -> Vec<Ln> {
    rows.chunks(2)
        .map(|pair| {
            let mut line = Ln::of(Style::new(), " ");
            for (top, bottom) in pair[0].chars().zip(pair[1].chars()) {
                match (ink(top), ink(bottom)) {
                    (Some(a), Some(b)) => line.push(Style::new().fg(a).bg(b), "▀"),
                    (Some(a), None) => line.push(Style::new().fg(a), "▀"),
                    (None, Some(b)) => line.push(Style::new().fg(b), "▄"),
                    (None, None) => line.push(Style::new(), " "),
                }
            }
            line.push(Style::new(), "  ");
            line
        })
        .collect()
}

impl Skin {
    pub fn picture(&self, frame: usize) -> &[Ln] {
        &self.pictures[frame % self.pictures.len()]
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_look_gives_a_whole_skin_on_both_themes() {
        let themes = Themes::read();
        for theme in &themes.themes {
            for look in &themes.looks {
                let skin = themes.skin(Some(&theme.id), Some(&look.id), 0);
                assert_eq!(skin.scene.as_ref().unwrap().0, look.id);
                assert!(!skin.glyphs.is_empty());
                for frame in 0..32 {
                    assert_eq!(skin.picture(frame).len(), 3);
                }
            }
        }
    }

    #[test]
    fn a_scene_of_the_day_changes_with_the_hour_and_an_unknown_one_is_the_default() {
        let themes = Themes::read();
        let at = |scene, hour| themes.skin(None, scene, hour).scene.map(|s| s.0);
        for cycle in &themes.cycles {
            let seen: std::collections::HashSet<_> = (0..24).map(|h| at(Some(cycle.id.as_str()), h)).collect();
            assert!(seen.len() > 1, "{}", cycle.id);
        }
        assert_eq!(at(Some("no such scene"), 9), at(None, 9));
        assert_eq!(at(Some(NO_SCENE), 9), None);
    }

    #[test]
    fn a_random_scene_is_one_for_the_whole_window_and_any_of_them_can_come() {
        let mut themes = Themes::read();
        let at = |themes: &Themes| themes.skin(None, Some(RANDOM_SCENE), 9).scene.unwrap().0;
        assert!(themes.each().contains(&themes.random));
        assert_eq!(at(&themes), at(&themes));
        let mut seen = std::collections::HashSet::new();
        for id in themes.each() {
            themes.random = id;
            seen.insert(at(&themes));
        }
        assert_eq!(seen.len(), themes.each().len());
    }

    /// How far apart two colours are to read one on the other (WCAG): 4.5 is the least for text.
    fn contrast(a: Color, b: Color) -> f64 {
        let light = |colour: Color| {
            let Color::Rgb(r, g, b) = colour else { panic!("{colour:?} is not a colour of abc's own") };
            let part = |c: u8| {
                let c = f64::from(c) / 255.0;
                if c <= 0.04045 { c / 12.92 } else { ((c + 0.055) / 1.055).powf(2.4) }
            };
            0.2126 * part(r) + 0.7152 * part(g) + 0.0722 * part(b)
        };
        let (a, b) = (light(a), light(b));
        (a.max(b) + 0.05) / (a.min(b) + 0.05)
    }

    #[test]
    fn text_reads_on_the_page_its_theme_paints() {
        let themes = Themes::read();
        for theme in &themes.themes {
            for look in std::iter::once(NO_SCENE).chain(themes.looks.iter().map(|l| l.id.as_str())) {
                let palette = themes.skin(Some(&theme.id), Some(look), 12).palette;
                for text in ["TEXT", "DIM", "ACCENT", "ERROR", "WARNING", "SUCCESS", "CODE", "LINK"] {
                    let far = contrast(palette.get(text), palette.get("PAGE"));
                    assert!(far >= 4.5, "{text} on the page of {}, {look}: {far:.2}", theme.id);
                }
            }
        }
    }

    #[test]
    fn every_text_colour_reads_in_every_look() {
        let themes = Themes::read();
        let mut faint = Vec::new();
        for (theme, behind) in [("dark", Color::Rgb(0, 0, 0)), ("light", Color::Rgb(255, 255, 255))] {
            for look in std::iter::once(NO_SCENE).chain(themes.looks.iter().map(|l| l.id.as_str())) {
                let palette = themes.skin(Some(theme), Some(look), 12).palette;
                let text = [
                    "TEXT",
                    "DIM",
                    "ACCENT",
                    "PLAN",
                    "ACCEPT_EDITS",
                    "SUCCESS",
                    "ERROR",
                    "WARNING",
                    "BYPASS",
                    "CODE",
                    "CODE_INLINE",
                    "FOREGROUND",
                    "LINK",
                    "LIST_MARK",
                    "TASK_0",
                    "TASK_1",
                    "TASK_2",
                    "TASK_3",
                    "TASK_4",
                    "TASK_5",
                    "TASK_6",
                    "TASK_7",
                ];
                let on_own = ["USER_BG", "DIFF_ADDED_BG", "DIFF_REMOVED_BG", "SELECTION_BG"];
                let pairs = text.map(|t| (t, behind)).into_iter().chain(on_own.map(|g| ("TEXT", palette.get(g))));
                for (name, ground) in pairs {
                    let much = contrast(palette.get(name), ground);
                    if much < 4.5 {
                        faint.push(format!("{theme}/{look} {name} on {ground:?}: {much:.2}"));
                    }
                }
            }
        }
        assert!(faint.is_empty(), "{}", faint.join("\n"));
    }
}
