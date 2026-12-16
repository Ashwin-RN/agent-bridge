//! Code in its language's colours, worked out on a thread of its own: the first code of a language compiles its
//! patterns, which takes up to a second, and nothing the window does may wait for that. Code is drawn at once, plain as
//! far as the thread has not come.

use crate::style::clean;
use std::sync::mpsc::{Sender, channel};
use std::sync::{Arc, Mutex, OnceLock};
use std::thread;
use std::time::{Duration, Instant};
use syntect::parsing::{ParseState, Scope, ScopeStack, SyntaxReference, SyntaxSet};

/// Pieces of a line, each with the name of its colour; None is the colour code has by itself.
pub type Line = Vec<(Option<&'static str>, String)>;

/// A longer line is left plain: a grammar's patterns can take very long on it.
const LONGEST: usize = 2000;
/// While there is more to colour, the window hears of what is done this often.
const TELL: Duration = Duration::from_millis(50);

const COLOURS: [(&str, &str); 19] = [
    ("comment", "DIM"),
    ("string", "WARNING"),
    ("constant.numeric", "ACCEPT_EDITS"),
    ("constant.language", "SHELL"),
    ("constant.character.escape", "ACCEPT_EDITS"),
    ("keyword", "SHELL"),
    ("storage.modifier", "SHELL"),
    ("storage.type", "SHELL"),
    ("entity.name.function", "SUCCESS"),
    ("entity.name.class", "SUCCESS"),
    ("entity.name.type", "SUCCESS"),
    ("entity.name.tag", "SHELL"),
    ("entity.other.attribute-name", "SUCCESS"),
    ("support.function", "LIST_MARK"),
    ("support.type", "LIST_MARK"),
    ("variable.function", "SUCCESS"),
    ("markup.heading", "ACCENT"),
    ("markup.inserted", "SUCCESS"),
    ("markup.deleted", "ERROR"),
];

static JOBS: OnceLock<Sender<Job>> = OnceLock::new();

struct Job {
    lang: String,
    lines: Vec<String>,   // the next whole lines
    tail: Option<String>, // and the one after them that is still being written
    block: Arc<Mutex<Block>>,
}

/// What the two threads share of one piece of code.
#[derive(Default)]
struct Block {
    state: Option<(ParseState, ScopeStack)>, // after the whole lines
    lines: Vec<Line>,
    whole: usize, // how many of `lines` are whole ones
    jobs: usize,  // done so far
}

/// Starts the thread; `tell` says that something has got its colours.
pub fn start(tell: impl Fn() + Send + 'static) {
    let (jobs, todo) = channel::<Job>();
    if JOBS.set(jobs).is_err() {
        return;
    }
    thread::spawn(move || {
        let grammars = two_face::syntax::extra_newlines();
        let scope = |name| Scope::new(name).expect("a scope's name");
        let colours = COLOURS.map(|(name, colour)| (scope(name), colour));
        let mut told = Instant::now();
        let mut next = todo.recv().ok();
        while let Some(job) = next {
            job.run(&grammars, &colours);
            next = todo.try_recv().ok();
            if next.is_none() || told.elapsed() > TELL {
                tell();
                told = Instant::now();
            }
            next = next.or_else(|| todo.recv().ok());
        }
    });
}

impl Job {
    fn run(self, grammars: &SyntaxSet, colours: &[(Scope, &'static str)]) {
        // the lock is held only to take and to give: the window never waits for the work itself
        let share = || self.block.lock().expect("the other thread did not panic");
        let before = share().state.take();
        let fresh = || find(grammars, &self.lang).map(|s| (ParseState::new(s), ScopeStack::new()));
        let mut state = before.or_else(fresh);
        let lines: Vec<Line> = match &mut state {
            Some(state) => self.lines.iter().map(|l| coloured(state, l, grammars, colours)).collect(),
            None => Vec::new(),
        };
        let tail = state.clone().zip(self.tail).map(|(mut state, l)| coloured(&mut state, &l, grammars, colours));
        let mut block = share();
        let whole = block.whole;
        block.lines.truncate(whole);
        block.lines.extend(lines);
        block.whole = block.lines.len();
        block.lines.extend(tail);
        block.state = state;
        block.jobs += 1;
    }
}

fn find<'a>(grammars: &'a SyntaxSet, lang: &str) -> Option<&'a SyntaxReference> {
    grammars.find_syntax_by_token(lang.split([' ', ',', '{']).next()?.trim())
}

fn coloured(
    (parse, stack): &mut (ParseState, ScopeStack),
    line: &str,
    grammars: &SyntaxSet,
    colours: &[(Scope, &'static str)],
) -> Line {
    let plain = || vec![(None, line.to_string())];
    if line.len() > LONGEST {
        return plain();
    }
    let Ok(changes) = parse.parse_line(&format!("{line}\n"), grammars) else { return plain() };
    let mut out = Line::new();
    let mut put = |from: usize, to: usize, stack: &ScopeStack| {
        let Some(piece) = line.get(from..to.min(line.len())).filter(|p| !p.is_empty()) else { return };
        let named = |scope: &Scope| colours.iter().find(|(kind, _)| kind.is_prefix_of(*scope)).map(|(_, name)| *name);
        let colour = stack.as_slice().iter().rev().find_map(named);
        match out.last_mut() {
            Some((last, text)) if *last == colour => text.push_str(piece),
            _ => out.push((colour, piece.to_string())),
        }
    };
    let mut at = 0;
    for (to, change) in &changes {
        put(at, *to, stack);
        at = *to;
        if stack.apply(change).is_err() {
            return plain();
        }
    }
    put(at, line.len(), stack);
    out
}

/// The language of a file, by its name.
pub fn lang_of(path: &str) -> &str {
    let name = path.rsplit(['/', '\\']).next().unwrap_or(path);
    name.rsplit('.').next().unwrap_or(name)
}

/// Some code, which may still grow.
pub struct Coloured {
    lang: String,
    block: Arc<Mutex<Block>>,
    asked: (usize, usize), // how many whole lines the thread was given, and the length of the one after them
    jobs: usize,
}

impl Coloured {
    pub fn new(lang: &str) -> Coloured {
        Coloured { lang: lang.to_string(), block: Arc::default(), asked: (0, 0), jobs: 0 }
    }
    pub fn is_for(&self, lang: &str) -> bool {
        self.lang == lang
    }

    /// The lines of `text`, which starts with what was given before, and whether more of their colours are to come.
    pub fn lines(&mut self, text: &str) -> (Vec<Line>, bool) {
        let shown: Vec<String> = text.lines().map(clean).collect();
        let whole = shown.len() - usize::from(!text.is_empty() && !text.ends_with('\n'));
        let now = (whole, shown.get(whole).map_or(0, String::len));
        if self.asked != now
            && !self.lang.is_empty()
            && let Some(jobs) = JOBS.get()
        {
            let lines = shown[self.asked.0.min(whole)..whole].to_vec();
            let (lang, tail, block) = (self.lang.clone(), shown.get(whole).cloned(), self.block.clone());
            if jobs.send(Job { lang, lines, tail, block }).is_ok() {
                (self.asked, self.jobs) = (now, self.jobs + 1);
            }
        }
        let block = self.block.lock().expect("the other thread did not panic");
        let lines = shown.iter().enumerate().map(|(n, line)| {
            let mut out = Line::new();
            let mut rest = line.as_str();
            for (colour, piece) in block.lines.get(n).into_iter().flatten() {
                let Some(after) = rest.strip_prefix(piece.as_str()) else { break };
                out.push((*colour, piece.clone()));
                rest = after;
            }
            if !rest.is_empty() {
                out.push((None, rest.to_string()));
            }
            out
        });
        (lines.collect(), block.jobs < self.jobs)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn code_is_there_at_once_and_its_colours_follow_also_for_a_line_being_written() {
        let (tell, told) = channel();
        start(move || tell.send(()).unwrap());
        let mut code = Coloured::new("python");
        let said = |lines: &[Line]| -> Vec<String> {
            lines.iter().map(|l| l.iter().map(|(_, t)| t.as_str()).collect()).collect()
        };
        for text in ["def f(x):\n    ret", "def f(x):\n    return 12\n\nx = 'a'"] {
            let (mut lines, mut waits) = code.lines(text);
            assert_eq!(said(&lines), text.lines().collect::<Vec<_>>());
            while waits {
                told.recv_timeout(Duration::from_secs(20)).expect("the colours");
                (lines, waits) = code.lines(text);
            }
            assert_eq!(said(&lines), text.lines().collect::<Vec<_>>());
            assert!(lines[0].contains(&(Some("SUCCESS"), "f".into())), "{:?}", lines[0]);
        }
        let (lines, _) = code.lines("def f(x):\n    return 12\n\nx = 'a'");
        assert!(lines[1].contains(&(Some("ACCEPT_EDITS"), "12".into())), "{:?}", lines[1]);
    }
}
