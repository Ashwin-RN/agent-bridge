//! abc's window. abc (Python) starts it in its own terminal, runs the agents and talks to it over the window's stdin
//! and stdout (`contract.rs`); the window takes the keys and draws, on the terminal itself.
//!
//! Each thread waits for one thing, so a key waits for nothing but the drawing: one reads the terminal, one writes to
//! it, one reads abc, one writes to it, and this one owns the window. A key is drawn the moment it comes; what the
//! agent sends, at most once a `FRAME`. While a frame is still being written none is made: the next one has all that
//! came meanwhile.

mod app;
mod code;
mod contract;
mod dialog;
mod diff;
mod editor;
mod facts;
mod keys;
mod md;
mod private;
mod prompt;
mod rows;
mod scene;
mod settings;
mod style;
mod tasks;
mod terminal;
mod theme;
mod transcript;
mod vim;

use std::io::{self, BufRead, Write};
use std::sync::mpsc::{Receiver, RecvTimeoutError, Sender, channel};
use std::thread;
use std::time::{Duration, Instant};

const FRAME: Duration = Duration::from_millis(16);

enum In {
    Terminal(terminal::Input),
    Abc(contract::Incoming),
    AbcGone,
    Written,
    Coloured,
}

fn main() -> io::Result<()> {
    let (inform, inbox) = channel();
    let (link, calls) = channel::<String>();
    let (frames, to_write) = channel::<Vec<u8>>();
    let screen = terminal::open()?;

    // a thread that finds the window gone has nothing left to do: its send fails and it ends
    let tell = inform.clone();
    thread::spawn(move || {
        let mut stdin = io::stdin().lock();
        let mut line = Vec::new();
        while stdin.read_until(b'\n', &mut line).is_ok_and(|n| n > 0) {
            tell.send(In::Abc(contract::read(&line))).ok()?;
            line.clear();
        }
        tell.send(In::AbcGone).ok()
    });
    let caller = thread::spawn(move || {
        let mut stdout = io::stdout().lock();
        calls.iter().try_for_each(|call| stdout.write_all(call.as_bytes()).and_then(|()| stdout.flush()))
    });
    let tell = inform.clone();
    code::start(move || _ = tell.send(In::Coloured));
    let tell = inform.clone();
    thread::spawn(move || terminal::listen(|input| tell.send(In::Terminal(input)).is_ok()));
    let mut tty = terminal::tty()?;
    let writer = thread::spawn(move || {
        to_write.iter().try_for_each(|frame| {
            tty.write_all(&frame)?;
            let _ = inform.send(In::Written); // the window may be gone: what it drew is still written
            io::Result::Ok(())
        })
    });

    let done = run(app::App::new(link), &inbox, screen, frames);
    let _ = writer.join(); // so that no frame comes after the terminal is given back
    terminal::close();
    let _ = caller.join(); // what was said last reaches abc before the window goes
    done
}

fn run(
    mut app: app::App,
    inbox: &Receiver<In>,
    mut screen: terminal::Screen,
    frames: Sender<Vec<u8>>,
) -> io::Result<()> {
    let mut writing = false; // a frame is on its way to the terminal
    let mut changed = true; // something is not on the screen yet
    let mut urgent = true; // and cannot wait for the next frame: the user did it
    let mut drawn = Instant::now();
    loop {
        let draw_at = (changed && !writing).then_some(if urgent { drawn } else { drawn + FRAME });
        let mut next = match draw_at.into_iter().chain(app.next_frame()).min() {
            Some(at) => inbox.recv_timeout(at.saturating_duration_since(Instant::now())),
            None => inbox.recv().map_err(|_| RecvTimeoutError::Disconnected),
        };
        while let Ok(message) = next {
            match message {
                In::Terminal(input) => {
                    let new = match input {
                        terminal::Input::Mouse(mouse) => app.mouse(mouse),
                        terminal::Input::Key(key) => {
                            app.key(key);
                            true
                        }
                        terminal::Input::Pasted { text, follows } => {
                            app.paste(&text, follows);
                            true
                        }
                        terminal::Input::Resized => true,
                    };
                    (changed, urgent) = (changed || new, urgent || new);
                }
                In::Abc(said) => {
                    app.hear(said);
                    changed = true;
                }
                In::Coloured => {
                    app.coloured();
                    changed = true;
                }
                In::Written => writing = false,
                In::AbcGone => return Ok(()),
            }
            next = inbox.try_recv().map_err(|_| RecvTimeoutError::Timeout);
        }
        if app.quit {
            return Ok(());
        }
        let now = Instant::now();
        if app.next_frame().is_some_and(|due| due <= now) {
            app.advance(now);
            changed = true;
        }
        if changed && !writing && (urgent || now >= drawn + FRAME) {
            let mut bytes = app.copied.take().map(|text| terminal::copy(&text)).unwrap_or_default();
            bytes.extend(screen.frame(|frame| app.draw(frame))?);
            writing = frames.send(bytes).is_ok();
            (changed, urgent, drawn) = (false, false, now);
        }
    }
}
