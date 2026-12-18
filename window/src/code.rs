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
/// The grammars, read by the thread when the first code comes: most answers have none.
static GRAMMARS: OnceLock<SyntaxSet> = OnceLock::new();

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
        let Ok(first) = todo.recv() else { return };
        let grammars = GRAMMARS.get_or_init(two_face::syntax::extra_newlines);
        let colours = colours();
        let (mut told, mut news) = (Instant::now(), false);
        let mut next = Some(first);
        while let Some(job) = next {
            news |= job.run(grammars, &colours);
            next = todo.try_recv().ok();
            if news && (next.is_none() || told.elapsed() > TELL) {
                tell();
                (told, news) = (Instant::now(), false);
            }
            next = next.or_else(|| todo.recv().ok());
        }
    });
}

fn colours() -> [(Scope, &'static str); COLOURS.len()] {
    COLOURS.map(|(name, colour)| (Scope::new(name).expect("a scope's name"), colour))
}

/// Hands a job to the thread; false when there is none.
fn send(job: Job) -> bool {
    #[cfg(test)]
    let Some(job) = held::keep(job) else { return true };
    JOBS.get().is_some_and(|jobs| jobs.send(job).is_ok())
}

impl Job {
    /// Colours the lines; false when the language has no grammar, so that nothing got colours.
    fn run(self, grammars: &SyntaxSet, colours: &[(Scope, &'static str)]) -> bool {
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
        let found = state.is_some();
        let mut block = share();
        let whole = block.whole;
        block.lines.truncate(whole);
        block.lines.extend(lines);
        block.whole = block.lines.len();
        block.lines.extend(tail);
        block.state = state;
        block.jobs += 1;
        found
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
    grammar: Option<bool>, // whether its language has one; None until the grammars are read
}

impl Coloured {
    pub fn new(lang: &str) -> Coloured {
        let grammar = lang.is_empty().then_some(false);
        Coloured { lang: lang.to_string(), block: Arc::default(), asked: (0, 0), jobs: 0, grammar }
    }
    pub fn is_for(&self, lang: &str) -> bool {
        self.lang == lang
    }

    /// The lines of `text`, which starts with what was given before, and whether more of their colours are to come.
    pub fn lines(&mut self, text: &str) -> (Vec<Line>, bool) {
        let shown: Vec<String> = text.lines().map(clean).collect();
        let whole = shown.len() - usize::from(!text.is_empty() && !text.ends_with('\n'));
        let now = (whole, shown.get(whole).map_or(0, String::len));
        // a language with no grammar gets no job, once the grammars are there to say so
        if self.grammar.is_none() {
            self.grammar = GRAMMARS.get().map(|grammars| find(grammars, &self.lang).is_some());
        }
        if self.asked != now && self.grammar != Some(false) {
            let lines = shown[self.asked.0.min(whole)..whole].to_vec();
            let (lang, tail, block) = (self.lang.clone(), shown.get(whole).cloned(), self.block.clone());
            if send(Job { lang, lines, tail, block }) {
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

/// The thread and its `tell` are the whole test run's: a test that holds its jobs colours them on its own thread when
/// it likes, so that what it sees does not hang on the thread or on the other tests.
#[cfg(test)]
pub mod held {
    use super::*;
    use std::cell::RefCell;

    thread_local! {
        static HELD: RefCell<Option<Vec<Job>>> = const { RefCell::new(None) };
    }

    /// From now on this thread's jobs are held.
    pub fn hold() {
        HELD.with_borrow_mut(|held| *held = Some(Vec::new()));
    }
    /// Keeps the job when this thread holds them, else gives it back.
    pub(super) fn keep(job: Job) -> Option<Job> {
        HELD.with_borrow_mut(|held| match held {
            Some(held) => {
                held.push(job);
                None
            }
            None => Some(job),
        })
    }
    pub fn count() -> usize {
        HELD.with_borrow(|held| held.as_ref().map_or(0, Vec::len))
    }
    /// Does the jobs held so far, as the thread would.
    pub fn colour() {
        let grammars = GRAMMARS.get_or_init(two_face::syntax::extra_newlines);
        let colours = colours();
        let jobs = HELD.with_borrow_mut(|held| held.as_mut().map(std::mem::take).unwrap_or_default());
        jobs.into_iter().for_each(|job| _ = job.run(grammars, &colours));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_language_with_no_grammar_gets_no_job_once_the_grammars_are_read() {
        held::hold();
        Coloured::new("python").lines("x = 1\n");
        held::colour(); // the first code's job reads them
        let (lines, waits) = Coloured::new("no-such-language").lines("a\nb");
        assert_eq!((lines.len(), waits, held::count()), (2, false, 0));
    }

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
