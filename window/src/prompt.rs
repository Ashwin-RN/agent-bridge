//! The prompt: the text being written, and what helps write it: earlier messages, the menu of commands, files and
//! earlier messages, vim keys and the guessed next message.

use crate::dialog::{Item, in_view};
use crate::editor::Editor;
use crate::keys;
use crate::style::{Ln, Palette, Run, cut};
use crate::vim::Vim;
use crossterm::event::{KeyCode, KeyEvent, KeyModifiers};
use std::time::{Duration, Instant};
use unicode_width::UnicodeWidthStr;

const MENU_ROWS: usize = 8;
const MOST_FOUND: usize = 50;
/// After a paste is quiet this long it has all come.
const PASTE_OVER: Duration = Duration::from_millis(80);
/// What the empty prompt offers while there is no guess.
const EXAMPLE: &str = "explain how this project is laid out";
const SHORTCUTS: [[&str; 3]; 5] = [
    ["! run a shell command", "shift+tab permission mode", "ctrl+r search messages"],
    ["@ name a file", "alt+p model and agent", "ctrl+o show every step"],
    ["/ commands", "ctrl+t sub-agents", "pageup/pagedown scroll"],
    ["esc esc clear the prompt", "shift+enter new line", "ctrl+c twice exit"],
    ["ctrl+enter send now", "click any row or choice", "alt+v paste an image"],
];

#[derive(Clone, Copy, PartialEq)]
enum Lists {
    Commands,
    Files,
    Earlier,
}

struct Menu {
    lists: Lists,
    items: Vec<Item>,
    at: usize,
}

/// What a key in the prompt asks of the window.
#[derive(Debug, PartialEq)]
pub enum Act {
    Done,
    /// The key is none of the prompt's.
    Unused,
    Submit(String),
    SendNow(String),
    /// The project's files are needed, for `@`.
    Files,
    PasteImage,
}

#[derive(Default)]
pub struct Prompt {
    pub editor: Editor,
    pub vim: Option<Vim>,
    pub history: Vec<String>,
    pub commands: Vec<Item>,
    pub guess: String,
    returned: String, // the messages given back, which the text begins with
    pub shortcuts: bool,
    /// Counts the messages that left: what was asked for one is not for the next.
    pub message: usize,
    past: Option<(usize, String)>, // the earlier message shown, and what was typed before it
    search: Option<String>,        // what was typed before Ctrl+R
    menu: Option<Menu>,
    files: Option<Vec<String>>,
    pasting: Option<(usize, Instant)>, // where a paste began, and when its last piece came
}

impl Prompt {
    pub fn set(&mut self, text: &str) {
        self.replace(text);
        self.changed();
    }
    /// Other text in place of the prompt's, which vim's insertion under way was not about.
    fn replace(&mut self, text: &str) {
        self.editor.set(text);
        if let Some(vim) = &mut self.vim {
            vim.replaced();
        }
    }
    /// Puts a message that did not go before what was typed since.
    /// A message that did not go: ahead of what was typed since, behind those that came back before it.
    pub fn give_back(&mut self, text: &str) {
        let now = self.editor.text.clone();
        let rest = Some(self.returned.as_str()).filter(|r| !r.is_empty()).and_then(|r| now.strip_prefix(r));
        let since = match rest {
            Some("") => "",
            Some(rest) if rest.starts_with('\n') => &rest[1..],
            _ => {
                self.returned.clear(); // nothing came back before, or it was changed since
                &now
            }
        };
        let join = |a: &str, b: &str| [a, b].into_iter().filter(|t| !t.is_empty()).collect::<Vec<_>>().join("\n");
        let returned = join(&self.returned, text);
        self.set(&join(&returned, since));
        self.returned = returned;
    }
    pub fn remember(&mut self, text: String) {
        let key = |line| keys::after_private(line).is_some_and(|typed| !typed.is_empty());
        if self.history.last() != Some(&text) && !text.lines().any(key) {
            self.history.push(text);
        }
    }
    pub fn have_files(&mut self, files: Vec<String>) {
        self.files = Some(files);
        self.look();
    }
    pub fn searching(&self) -> bool {
        self.search.is_some()
    }

    fn take(&mut self) -> String {
        (self.past, self.menu, self.pasting) = (None, None, None);
        self.returned.clear();
        self.message += 1;
        if let Some(vim) = &mut self.vim {
            vim.start_typing();
        }
        self.editor.take()
    }

    /// Esc: true when it was for something of the prompt's.
    pub fn escape(&mut self) -> bool {
        if let Some(before) = self.search.take() {
            self.set(&before);
            self.menu = None;
        } else if self.shortcuts {
            self.shortcuts = false;
        } else if self.menu.take().is_none() {
            return self.vim.as_mut().is_some_and(|vim| vim.escape(&mut self.editor));
        }
        true
    }

    pub fn key(&mut self, key: KeyEvent) -> Act {
        let held = |m| key.modifiers.contains(m);
        let (ctrl, alt, shift) = (held(KeyModifiers::CONTROL), held(KeyModifiers::ALT), held(KeyModifiers::SHIFT));
        if self.menu.is_some()
            && !(ctrl || alt || shift)
            && let Some(act) = self.menu_key(key.code)
        {
            return act;
        }
        match key.code {
            KeyCode::Enter if self.search.is_some() => return Act::Done, // nothing found: no message is in the prompt
            KeyCode::Char('r') if ctrl && self.types() => return self.find_earlier(),
            KeyCode::Char('r') if ctrl => self.editor.redo(),
            KeyCode::Char('v') if ctrl || alt => return Act::PasteImage,
            KeyCode::Enter if ctrl => return Act::SendNow(self.take()),
            KeyCode::Enter if shift || alt => self.editor.insert("\n"),
            KeyCode::Char('j') if ctrl => self.editor.insert("\n"),
            KeyCode::Enter => return self.enter(),
            KeyCode::Right | KeyCode::Tab if self.editor.text.is_empty() && self.search.is_none() => {
                let guess = std::mem::take(&mut self.guess);
                self.editor.insert(if guess.is_empty() { EXAMPLE } else { &guess });
            }
            _ if self.vim.as_mut().is_some_and(|vim| vim.key(&mut self.editor, key)) => {}
            KeyCode::Char('?') if self.editor.text.is_empty() && self.types() => {
                self.shortcuts = !self.shortcuts;
                return Act::Done;
            }
            // vim's own modes leave these two on the first and the last line
            KeyCode::Char('k') if !ctrl && !alt && !self.types() => self.recall(-1),
            KeyCode::Char('j') if !ctrl && !alt && !self.types() => self.recall(1),
            KeyCode::Up if !shift && !self.editor.vertical(-1, false) => self.recall(-1),
            KeyCode::Down if !shift && !self.editor.vertical(1, false) => self.recall(1),
            KeyCode::Up | KeyCode::Down if !shift => {}
            _ => {
                if !edit(&mut self.editor, key) {
                    return Act::Unused;
                }
            }
        }
        self.changed()
    }

    /// Whether a letter now goes into the text, so that the menu may open on it.
    fn types(&self) -> bool {
        self.vim.as_ref().is_none_or(Vim::types)
    }

    fn enter(&mut self) -> Act {
        let e = &mut self.editor;
        if e.at == e.text.len() && e.text.ends_with('\\') {
            e.delete_to(e.left(e.at));
            e.insert("\n");
            return Act::Done;
        }
        if e.text.trim().is_empty() {
            return Act::Done;
        }
        Act::Submit(self.take())
    }

    /// `follows`: it goes on with the keys just before it, whose first came alone.
    pub fn paste(&mut self, text: &str, follows: bool) -> Act {
        let e = &mut self.editor;
        let from = self.pasting.map_or(if follows { e.left(e.at) } else { e.at }, |(from, _)| from);
        e.insert(text);
        self.pasting = Some((from, Instant::now()));
        self.changed()
    }
    /// When to look whether a paste is over.
    pub fn due(&self) -> Option<Instant> {
        self.pasting.map(|(_, last)| last + PASTE_OVER)
    }
    /// The paste that has just ended, when it may be an image's path.
    pub fn pasted(&mut self) -> Option<String> {
        self.due().filter(|due| *due <= Instant::now())?;
        let (from, _) = self.pasting.take()?;
        let text = self.editor.text.get(from..self.editor.at)?;
        let path = text.trim().trim_matches(['"', '\'']).to_lowercase();
        let image = [".png", ".jpg", ".jpeg", ".gif", ".webp"].iter().any(|end| path.ends_with(end));
        (image && !path.contains('\n')).then(|| text.to_string())
    }
    /// An image is attached: its mark stands in place of the pasted path, or at the cursor.
    pub fn attached(&mut self, mark: &str, path: &str) {
        match self.editor.text.rfind(path).filter(|_| !path.is_empty()) {
            Some(at) => {
                self.editor.go(at, false);
                self.editor.delete_to(at + path.len());
                self.editor.insert(mark);
            }
            None => self.editor.insert(&format!("{mark} ")),
        }
    }

    /// What is written and not sent: in the box, and what it held before the history was walked.
    pub fn drafts(&self) -> String {
        let kept = self.past.as_ref().map_or("", |(_, typed)| typed);
        format!("{}\n{kept}", self.editor.text)
    }

    fn recall(&mut self, way: i64) {
        let (now, typed) = self.past.take().unwrap_or_else(|| (self.history.len(), self.editor.text.clone()));
        let to = (now as i64 + way).clamp(0, self.history.len() as i64) as usize;
        if to == now {
            self.past = (to < self.history.len()).then_some((now, typed));
            return;
        }
        match self.history.get(to) {
            Some(text) => {
                let text = text.clone();
                self.replace(&text);
                if way < 0 {
                    self.editor.go(self.editor.line_end(0), false); // so that Up goes on to the one before
                }
                self.past = Some((to, typed));
            }
            None => self.replace(&typed),
        }
        self.menu = None;
    }

    // --- the menu ---

    /// The text changed: the menu and the shortcuts follow it.
    fn changed(&mut self) -> Act {
        self.shortcuts = false;
        let wanted = self.file_word().is_some() && self.types() && self.files.is_none() && self.search.is_none();
        self.look();
        if wanted { Act::Files } else { Act::Done }
    }

    fn look(&mut self) {
        let text = &self.editor.text;
        let list = |names: Vec<String>| names.iter().map(|name| Item::new(name, name, "")).collect();
        let found = if self.search.is_some() {
            Some((Lists::Earlier, list(earlier(&self.history, text))))
        } else if self.past.as_ref().is_some_and(|(n, _)| self.history.get(*n) == Some(text)) || !self.types() {
            None
        } else if let Some(typed) = self.file_word() {
            Some((Lists::Files, list(matching(self.files.as_deref().unwrap_or_default(), typed))))
        } else {
            self.files = None; // read again at the next @: the agent may have made some
            let typed = self.editor.text.strip_prefix('/').filter(|t| !t.contains(char::is_whitespace));
            typed.map(|typed| (Lists::Commands, commands(&self.commands, typed)))
        };
        self.menu = found.filter(|(_, items)| !items.is_empty()).map(|(lists, items)| {
            let same = self.menu.as_ref().filter(|m| m.items.iter().map(|i| &i.id).eq(items.iter().map(|i| &i.id)));
            Menu { lists, at: same.map_or(0, |m| m.at), items }
        });
    }

    /// What follows the @ the cursor is in.
    fn file_word(&self) -> Option<&str> {
        let e = &self.editor;
        let word = e.text[..e.at].rsplit(char::is_whitespace).next()?;
        word.strip_prefix('@')
    }

    fn find_earlier(&mut self) -> Act {
        if self.search.is_some() {
            return self.menu_key(KeyCode::Down).unwrap_or(Act::Done);
        }
        self.search = Some(self.editor.take());
        if let Some(vim) = &mut self.vim {
            vim.replaced(); // what is typed now is what to look for
        }
        self.changed()
    }

    fn menu_key(&mut self, code: KeyCode) -> Option<Act> {
        let menu = self.menu.as_mut()?;
        let all = menu.items.len();
        match code {
            KeyCode::Up => menu.at = (menu.at + all - 1) % all,
            KeyCode::Down => menu.at = (menu.at + 1) % all,
            KeyCode::Enter | KeyCode::Tab => return Some(self.pick(code == KeyCode::Tab)),
            _ => return None,
        }
        Some(Act::Done)
    }

    /// The item at the pointer is taken; `complete`: a command is only written out, for its words to follow.
    fn pick(&mut self, complete: bool) -> Act {
        let Some(menu) = self.menu.take() else { return Act::Done };
        let name = &menu.items[menu.at].id;
        match menu.lists {
            Lists::Commands if complete => self.set(&format!("/{name} ")),
            Lists::Commands => {
                self.take();
                return Act::Submit(format!("/{name}"));
            }
            Lists::Files => {
                let word = if name.contains(' ') { format!("@\"{name}\" ") } else { format!("@{name} ") };
                let e = &mut self.editor;
                let typed = e.text[..e.at].rsplit(char::is_whitespace).next().map_or(0, str::len);
                e.delete_to(e.at - typed);
                e.insert(&word);
            }
            Lists::Earlier => {
                self.search = None;
                self.replace(name);
            }
        }
        Act::Done
    }
    pub fn click_menu(&mut self, n: usize) -> Act {
        if let Some(menu) = &mut self.menu {
            menu.at = n;
        }
        self.pick(false)
    }

    /// The menu's lines, and the item of the first one.
    pub fn menu_lines(&self, width: usize, palette: &Palette) -> (Vec<Ln>, usize) {
        let Some(menu) = &self.menu else { return Default::default() };
        let view = in_view(menu.at, menu.items.len(), MENU_ROWS);
        let mark = if menu.lists == Lists::Commands { "/" } else { "" };
        let wide = menu.items.iter().map(|i| i.label.width()).max().unwrap_or(0).min(width / 2);
        let line = |n: usize| {
            let item = &menu.items[n];
            let colour = if n == menu.at { "ACCENT" } else { "DIM" };
            let label = item.label.replace('\n', " ");
            let gap = " ".repeat((wide + 3).saturating_sub(label.width()));
            let runs: [Run; 2] = [(format!("  {mark}{label}"), colour), (format!("{gap}{}", item.description), colour)];
            cut(&palette.runs(&runs), width)
        };
        (view.clone().map(line).collect(), view.start)
    }

    pub fn shortcut_lines(&self, palette: &Palette) -> Vec<Ln> {
        let wide = |n: usize| SHORTCUTS.iter().map(|line| line[n].width()).max().unwrap_or(0) + 3;
        let line = |line: &[&str; 3]| {
            let words: String = (0..3).map(|n| format!("{:w$}", line[n], w = wide(n))).collect();
            Ln::of(palette.fg("DIM"), format!("  {words}"))
        };
        if self.shortcuts { SHORTCUTS.iter().map(line).collect() } else { Vec::new() }
    }

    /// What stands dim in the empty prompt.
    pub fn hint(&self) -> String {
        match (&self.search, self.guess.as_str()) {
            (Some(_), _) => "Search your earlier messages".into(),
            (_, "") => format!("Try \"{EXAMPLE}\"  (→ or tab to use it)"),
            (_, guess) => format!("{guess}  (→ or tab to use it)"),
        }
    }
}

/// The keys of any text being edited; false for a key that is none.
pub fn edit(e: &mut Editor, key: KeyEvent) -> bool {
    let held = |m| key.modifiers.contains(m);
    let (ctrl, alt, shift) = (held(KeyModifiers::CONTROL), held(KeyModifiers::ALT), held(KeyModifiers::SHIFT));
    match key.code {
        // Ctrl and Alt together are AltGr when what they give is no plain letter
        KeyCode::Char(c) if ctrl == alt && !(ctrl && c.is_ascii_alphanumeric()) => {
            e.insert(c.encode_utf8(&mut [0; 4]));
        }
        KeyCode::Enter if shift || ctrl => e.insert("\n"),
        KeyCode::Char('j') if ctrl => e.insert("\n"),
        KeyCode::Backspace if ctrl || alt => e.delete_to(e.word_left(e.at)),
        KeyCode::Backspace => e.delete_to(image_mark(&e.text[..e.at]).unwrap_or(e.left(e.at))),
        KeyCode::Delete if ctrl => e.delete_to(e.word_right(e.at)),
        KeyCode::Delete => e.delete_to(mark_ahead(&e.text[e.at..]).map_or(e.right(e.at), |long| e.at + long)),
        KeyCode::Char('w') if ctrl => e.delete_to(e.word_left(e.at)),
        KeyCode::Char('u') if ctrl => e.delete_to(e.line_start(e.at)),
        KeyCode::Char('k') if ctrl => e.delete_to(e.line_end(e.at)),
        KeyCode::Char('z') if ctrl => e.undo(),
        KeyCode::Char('y') if ctrl => e.redo(),
        KeyCode::Left if ctrl || alt => e.go(e.word_left(e.at), shift),
        KeyCode::Right if ctrl || alt => e.go(e.word_right(e.at), shift),
        KeyCode::Left => e.go(e.left(e.at), shift),
        KeyCode::Right => e.go(e.right(e.at), shift),
        KeyCode::Home => e.go(e.line_start(e.at), shift),
        KeyCode::End if !ctrl => e.go(e.line_end(e.at), shift),
        KeyCode::Char('a') if ctrl => e.go(e.line_start(e.at), false),
        KeyCode::Char('e') if ctrl => e.go(e.line_end(e.at), false),
        KeyCode::Up => _ = e.vertical(-1, shift),
        KeyCode::Down => _ = e.vertical(1, shift),
        _ => return false,
    }
    true
}

/// Where the image's mark the text ends with starts: it is deleted whole, as half of one names no image.
fn image_mark(text: &str) -> Option<usize> {
    let at = text.rfind("[Image #")?;
    let number = text[at..].strip_prefix("[Image #")?.strip_suffix(']')?;
    number.chars().all(|c| c.is_ascii_digit()).then_some(at)
}

/// How long the image's mark is that the text starts with.
fn mark_ahead(text: &str) -> Option<usize> {
    let end = text.find(']')? + 1;
    (image_mark(&text[..end]) == Some(0)).then_some(end)
}

/// The command typed, those that start so, then those that hold it.
fn commands(all: &[Item], typed: &str) -> Vec<Item> {
    let typed = typed.to_lowercase();
    let rank = |item: &Item| {
        let name = item.id.to_lowercase();
        [name == typed, name.starts_with(&typed), name.contains(&typed)].iter().position(|fits| *fits)
    };
    let mut found: Vec<Item> = all.iter().filter(|item| rank(item).is_some()).cloned().collect();
    found.sort_by_key(rank);
    found
}

/// The files a word names: those whose name starts with it first, then whose name, then whose path holds it.
fn matching(files: &[String], typed: &str) -> Vec<String> {
    let typed = typed.to_lowercase();
    let mut found: Vec<(usize, usize, &String)> = Vec::new();
    for path in files {
        let low = path.to_lowercase();
        let name = low.rsplit('/').next().unwrap_or(&low);
        let holds = [name.starts_with(&typed), name.contains(&typed), low.contains(&typed)];
        if let Some(rank) = holds.iter().position(|h| *h) {
            found.push((rank, path.len(), path));
        }
    }
    found.sort();
    found.into_iter().take(MOST_FOUND).map(|(.., path)| path.clone()).collect()
}

/// The earlier messages that hold what is typed, newest first, each once.
fn earlier(history: &[String], typed: &str) -> Vec<String> {
    let typed = typed.to_lowercase();
    let mut found: Vec<String> = Vec::new();
    for text in history.iter().rev().filter(|text| text.to_lowercase().contains(&typed)) {
        if !found.contains(text) {
            found.push(text.clone());
        }
        if found.len() == MOST_FOUND {
            break;
        }
    }
    found
}

#[cfg(test)]
mod tests {
    use super::*;

    fn prompt() -> Prompt {
        let commands = ["model", "mode", "commit"].map(|c| Item::new(c, c, "")).to_vec();
        Prompt { history: vec!["first".into(), "second\nline".into()], commands, ..Default::default() }
    }
    fn press(p: &mut Prompt, code: KeyCode) -> Act {
        p.key(KeyEvent::new(code, KeyModifiers::NONE))
    }
    fn write(p: &mut Prompt, text: &str) -> Act {
        text.chars().fold(Act::Done, |_, c| press(p, KeyCode::Char(c)))
    }

    #[test]
    fn up_goes_through_earlier_messages_and_down_comes_back_to_what_was_typed() {
        let mut p = prompt();
        p.editor.layout(40, 9);
        write(&mut p, "draft");
        press(&mut p, KeyCode::Up);
        assert_eq!(p.editor.text, "second\nline");
        press(&mut p, KeyCode::Up);
        press(&mut p, KeyCode::Up);
        assert_eq!(p.editor.text, "first");
        press(&mut p, KeyCode::Down);
        press(&mut p, KeyCode::Down);
        assert_eq!(p.editor.text, "draft");
    }

    #[test]
    fn the_menu_runs_a_command_and_tab_only_writes_it() {
        let mut p = prompt();
        write(&mut p, "/mod");
        press(&mut p, KeyCode::Down);
        assert_eq!(press(&mut p, KeyCode::Enter), Act::Submit("/mode".into()));
        assert!(p.editor.text.is_empty() && p.menu.is_none());
        write(&mut p, "/comm");
        press(&mut p, KeyCode::Tab);
        assert_eq!(p.editor.text, "/commit ");
    }

    #[test]
    fn a_file_is_put_in_place_of_the_word_typed_after_the_at() {
        let mut p = prompt();
        assert_eq!(write(&mut p, "see @"), Act::Files);
        p.have_files(vec!["src/big plan.md".into(), "docs/plan.md".into(), "src/app.rs".into()]);
        write(&mut p, "plan");
        press(&mut p, KeyCode::Enter);
        assert_eq!(p.editor.text, "see @docs/plan.md ");
        write(&mut p, "@big");
        p.have_files(vec!["src/big plan.md".into()]);
        press(&mut p, KeyCode::Tab);
        assert_eq!(p.editor.text, "see @docs/plan.md @\"src/big plan.md\" ");
    }

    #[test]
    fn a_search_finds_earlier_messages_and_escape_gives_the_text_back() {
        let mut p = prompt();
        write(&mut p, "draft");
        p.key(KeyEvent::new(KeyCode::Char('r'), KeyModifiers::CONTROL));
        write(&mut p, "fir");
        assert!(p.escape());
        assert_eq!(p.editor.text, "draft");
        p.key(KeyEvent::new(KeyCode::Char('r'), KeyModifiers::CONTROL));
        write(&mut p, "fir");
        press(&mut p, KeyCode::Enter);
        assert_eq!(p.editor.text, "first");
    }

    #[test]
    fn delete_before_an_images_mark_takes_it_whole() {
        let mut e = Editor::default();
        e.set("[Image #12] look");
        e.go(0, false);
        edit(&mut e, KeyEvent::new(KeyCode::Delete, KeyModifiers::NONE));
        assert_eq!(e.text, " look");
    }

    #[test]
    fn an_image_mark_goes_whole_and_a_pasted_path_becomes_one() {
        let mut p = prompt();
        write(&mut p, "a C");
        p.paste(":\\pic.png", true);
        std::thread::sleep(PASTE_OVER);
        let path = p.pasted().unwrap();
        assert_eq!(path, "C:\\pic.png");
        p.attached("[Image #1]", &path);
        assert_eq!(p.editor.text, "a [Image #1]");
        press(&mut p, KeyCode::Backspace);
        assert_eq!(p.editor.text, "a ");
    }

    #[test]
    fn a_line_break_by_backslash_and_a_guess_by_tab() {
        let mut p = prompt();
        write(&mut p, "a\\");
        assert_eq!(press(&mut p, KeyCode::Enter), Act::Done);
        write(&mut p, "b");
        assert_eq!(press(&mut p, KeyCode::Enter), Act::Submit("a\nb".into()));
        p.guess = "run the tests".into();
        press(&mut p, KeyCode::Tab);
        assert_eq!(press(&mut p, KeyCode::Enter), Act::Submit("run the tests".into()));
        press(&mut p, KeyCode::Right);
        assert_eq!(press(&mut p, KeyCode::Enter), Act::Submit(EXAMPLE.into()), "what is offered is what is taken");
    }
    #[test]
    fn with_vim_on_j_and_k_reach_the_history_and_ctrl_r_does_again_what_was_undone() {
        let mut p = prompt();
        p.vim = Some(Vim::default());
        p.set("now");
        p.escape();
        p.key(KeyEvent::from(KeyCode::Char('k')));
        assert_eq!(p.editor.text, "second\nline");
        p.key(KeyEvent::from(KeyCode::Char('j')));
        p.key(KeyEvent::from(KeyCode::Char('j')));
        assert_eq!(p.editor.text, "now");
        for c in ['x', 'u'] {
            p.key(KeyEvent::from(KeyCode::Char(c)));
        }
        assert_eq!(p.editor.text, "now");
        p.key(KeyEvent::new(KeyCode::Char('r'), KeyModifiers::CONTROL));
        assert_eq!(p.editor.text.len(), 2);
    }

    #[test]
    fn with_vim_on_a_message_put_in_from_outside_ends_the_insertion_under_way() {
        let mut p = prompt();
        p.editor.layout(40, 9);
        p.vim = Some(Vim::default());
        p.escape();
        write(&mut p, "3iab");
        press(&mut p, KeyCode::Up);
        p.escape();
        assert_eq!(p.editor.text, "second\nline", "what was typed before is not put in again");
        write(&mut p, "i");
        p.set("given back");
        write(&mut p, "x");
        p.escape();
        write(&mut p, "0.");
        assert_eq!(p.editor.text, "xgiven backx", "`.` does again what was typed since");
        write(&mut p, "3i");
        p.key(KeyEvent::new(KeyCode::Char('r'), KeyModifiers::CONTROL));
        write(&mut p, "fir");
        press(&mut p, KeyCode::Enter);
        p.escape();
        assert_eq!(p.editor.text, "first", "a message found by its words");
    }
}
