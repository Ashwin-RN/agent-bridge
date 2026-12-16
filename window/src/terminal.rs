//! The terminal: taken over as the window opens, given back as it found it, and written to in whole frames.

use crossterm::event::{DisableMouseCapture, EnableMouseCapture};
use crossterm::{execute, terminal as term};
use ratatui::backend::CrosstermBackend;
use ratatui::{Frame, Terminal};
use std::cell::RefCell;
use std::fs::{File, OpenOptions};
use std::io::{self, Write};
use std::rc::Rc;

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

pub fn open() -> io::Result<Screen> {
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
