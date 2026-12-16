//! The terminal: taken over as the window opens, given back as it found it, and written to in whole frames.

use crossterm::clipboard::CopyToClipboard;
use crossterm::event::{self, DisableMouseCapture, EnableMouseCapture, Event, KeyCode, KeyEvent, KeyEventKind};
use crossterm::event::{KeyModifiers, MouseEvent};
use crossterm::{execute, queue, terminal as term};
use ratatui::backend::CrosstermBackend;
use ratatui::{Frame, Terminal};
use std::cell::RefCell;
use std::fs::{File, OpenOptions};
use std::io::{self, Write};
use std::rc::Rc;
use std::time::{Duration, Instant};

// The alternate screen, with no cursor of the terminal's: the prompt draws its own.
const ENTER: &[u8] = b"\x1b[?1049h\x1b[?25l\x1b[2J";
const LEAVE: &[u8] = b"\x1b[0m\x1b[?25h\x1b[?1049l";
// What is between these the terminal shows at once, so no half of a frame is ever seen.
const FRAME_START: &[u8] = b"\x1b[?2026h";
const FRAME_END: &[u8] = b"\x1b[?2026l";

/// Stdin and stdout are the link to abc, so the terminal is opened by its own name.
pub fn tty() -> io::Result<File> {
    let name = if cfg!(windows) { "CONOUT$" } else { "/dev/tty" };
    OpenOptions::new().read(true).write(true).open(name)
}

#[cfg(windows)]
mod codepage {
    use std::sync::atomic::{AtomicU32, Ordering};
    #[link(name = "kernel32")]
    unsafe extern "system" {
        fn GetConsoleOutputCP() -> u32;
        fn SetConsoleOutputCP(page: u32) -> i32;
    }
    const UTF8: u32 = 65001;
    static BEFORE: AtomicU32 = AtomicU32::new(UTF8);

    pub fn utf8() {
        // SAFETY: both calls take and give plain numbers.
        unsafe {
            BEFORE.store(GetConsoleOutputCP(), Ordering::Relaxed);
            SetConsoleOutputCP(UTF8);
        }
    }
    pub fn restore() {
        // SAFETY: as above.
        unsafe { SetConsoleOutputCP(BEFORE.load(Ordering::Relaxed)) };
    }
}

pub struct Screen {
    terminal: Terminal<CrosstermBackend<Page>>,
    page: Page,
}

/// Where a frame is gathered before it is written.
#[derive(Clone, Default)]
struct Page(Rc<RefCell<Vec<u8>>>);

impl Write for Page {
    fn write(&mut self, bytes: &[u8]) -> io::Result<usize> {
        self.0.borrow_mut().extend_from_slice(bytes);
        Ok(bytes.len())
    }
    fn flush(&mut self) -> io::Result<()> {
        Ok(())
    }
}

/// Takes the terminal over, or gives it back when something in that fails.
pub fn open() -> io::Result<Screen> {
    take_over().inspect_err(|_| close())
}

fn take_over() -> io::Result<Screen> {
    let mut out = tty()?;
    #[cfg(windows)]
    {
        codepage::utf8();
        crossterm::ansi_support::supports_ansi(); // turns escape sequences on for this console
    }
    term::enable_raw_mode()?;
    let usual = std::panic::take_hook();
    std::panic::set_hook(Box::new(move |info| {
        close();
        usual(info);
    }));
    out.write_all(ENTER)?;
    execute!(out, EnableMouseCapture)?;
    let page = Page::default();
    Ok(Screen { terminal: Terminal::new(CrosstermBackend::new(page.clone()))?, page })
}

/// Gives the terminal back. Nothing more can be done about a step that fails here.
pub fn close() {
    if let Ok(mut out) = tty() {
        let _ = execute!(out, DisableMouseCapture);
        let _ = out.write_all(LEAVE);
    }
    let _ = term::disable_raw_mode();
    #[cfg(windows)]
    codepage::restore();
}

/// What tells the terminal to put `text` in the clipboard.
pub fn copy(text: &str) -> Vec<u8> {
    let mut bytes = Vec::new();
    queue!(bytes, CopyToClipboard::to_clipboard_from(text)).expect("writing to memory");
    bytes
}

// --- what comes from the terminal ---

pub enum Input {
    Key(KeyEvent),
    /// Letters that came faster than a hand types. `follows`: close on a key sent just before, the paste's first.
    Pasted {
        text: String,
        follows: bool,
    },
    Mouse(MouseEvent),
    Resized,
}

/// Keys this close together are a paste.
const PASTE: Duration = Duration::from_millis(5);
/// A terminal gives a long paste in pieces: once this many letters came so, the gap between two may be longer.
const LONG: usize = 8;
const PASTE_GAP: Duration = Duration::from_millis(60);
/// Windows gives some 10,000 letters a second: a long paste is shown in pieces this long, as it comes.
const PIECE: Duration = Duration::from_millis(30);

/// Windows gives a paste as single keys, so it is told from typing by its speed, taken here as the keys arrive: what
/// the window is busy with does not change it.
#[derive(Default)]
struct Pace {
    last: Option<Instant>,
    run: usize,
}

impl Pace {
    /// Whether letters that came at `now` follow on those before as a paste does.
    fn follows(&mut self, now: Instant, letters: usize) -> bool {
        let gap = if self.run >= LONG { PASTE_GAP } else { PASTE };
        let follows = self.last.is_some_and(|last| now - last < gap);
        self.run = if follows { self.run + letters } else { letters };
        self.last = Some(now);
        follows
    }
}

/// What the key writes, when it is plain text.
fn letter(event: &Event) -> Option<char> {
    let Event::Key(key) = event else { return None };
    let (ctrl, alt) = (KeyModifiers::CONTROL, KeyModifiers::ALT);
    match key.code {
        KeyCode::Char(c) if !key.modifiers.intersects(ctrl | alt) => Some(c),
        KeyCode::Enter if key.modifiers.is_empty() => Some('\n'),
        KeyCode::Tab if key.modifiers.is_empty() => Some('\t'),
        _ => None,
    }
}

/// Reads the terminal until it or the window (`tell` says false) is gone.
pub fn listen(tell: impl Fn(Input) -> bool) {
    let released = |event: &Event| matches!(event, Event::Key(key) if key.kind == KeyEventKind::Release);
    let mut pace = Pace::default();
    let mut waiting = None;
    while let Some(event) = waiting.take().or_else(|| event::read().ok()) {
        let now = Instant::now();
        let input = match event {
            _ if released(&event) => continue,
            Event::Key(key) => {
                let mut text: String = letter(&event).into_iter().collect();
                let more = || now.elapsed() < PIECE && event::poll(Duration::ZERO).unwrap_or(false);
                while !text.is_empty() && waiting.is_none() && more() {
                    waiting = event::read().ok().filter(|next| !released(next));
                    if let Some(c) = waiting.as_ref().and_then(letter) {
                        text.push(c);
                        waiting = None;
                    }
                }
                if text.is_empty() {
                    pace = Pace::default();
                    Input::Key(key)
                } else {
                    let letters = text.chars().count();
                    let follows = pace.follows(now, letters);
                    pace.last = Some(Instant::now());
                    if follows || letters > 1 { Input::Pasted { text, follows } } else { Input::Key(key) }
                }
            }
            Event::Mouse(mouse) => Input::Mouse(mouse),
            Event::Resize(..) => Input::Resized,
            _ => continue,
        };
        if !tell(input) {
            return;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_paste_is_told_from_typing_by_its_speed() {
        let start = Instant::now();
        let after = |ms| start + Duration::from_millis(ms);
        let mut pace = Pace::default();
        assert!(!pace.follows(after(0), 1), "the first key");
        assert!(!pace.follows(after(40), 1), "a fast hand");
        assert!(pace.follows(after(42), 30), "letters on its heels");
        assert!(pace.follows(after(80), 1), "a line break after a pause in a long paste");
        assert!(!pace.follows(after(400), 1), "Enter after it");
    }
}

impl Screen {
    /// Draws, and gives back what the terminal must be sent for it: what changed since the last frame.
    pub fn frame(&mut self, draw: impl FnOnce(&mut Frame)) -> io::Result<Vec<u8>> {
        self.page.0.borrow_mut().extend_from_slice(FRAME_START);
        self.terminal.draw(draw)?;
        let mut frame = self.page.0.take();
        frame.extend_from_slice(FRAME_END);
        Ok(frame)
    }
}
