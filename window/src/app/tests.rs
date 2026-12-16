//! The window as a whole: events and keys in, the screen and the calls out.

use super::*;
use ratatui::Terminal;
use ratatui::backend::TestBackend;
use std::sync::mpsc::{Receiver, channel};
use unicode_width::UnicodeWidthStr;

struct Window {
    app: App,
    calls: Receiver<String>,
    size: (u16, u16),
}

impl Window {
    fn new() -> Window {
        let (link, calls) = channel();
        let mut window = Window { app: App::new(link), calls, size: (80, 30) };
        window.say(
            "Hello",
            json!({"version": "1", "cwd": "C:\\work", "home": "C:\\", "settings": {"scene": "none"},
            "agents": [{"id": "codex", "label": "Codex"}], "history": []}),
        );
        window.say("SessionReady", json!({"backend": "codex", "session_id": "s", "cwd": "C:\\work", "mode": "ask",
            "model": "m", "effort": "low", "orchestrator": "codex",
            "capabilities": {"models": [{"id": "m", "label": "M", "efforts": ["low", "high"]}], "switch_mode": true, "switch_effort": true, "stop_task": true, "modes": [
                {"id": "ask", "label": "Ask", "kind": "default"}, {"id": "plan", "label": "Plan", "kind": "plan"}]}}));
        window
    }
    fn say(&mut self, method: &str, params: Value) {
        self.app.hear(contract::read(json!({"method": method, "params": params}).to_string().as_bytes()));
    }
    fn answer(&mut self, line: Value) {
        self.app.hear(contract::read(line.to_string().as_bytes()));
    }
    fn press(&mut self, code: KeyCode) {
        self.app.key(KeyEvent::new(code, KeyModifiers::NONE));
    }
    fn write(&mut self, text: &str) {
        text.chars().for_each(|c| self.press(KeyCode::Char(c)));
    }
    fn mouse(&mut self, kind: MouseEventKind, (column, row): (u16, u16)) -> bool {
        self.app.mouse(MouseEvent { kind, column, row, modifiers: KeyModifiers::NONE })
    }
    /// The calls made since it was last asked: the id, the method and its params.
    fn calls(&self) -> Vec<(u64, String, Value)> {
        let read = |line: String| {
            let call: Value = serde_json::from_str(&line).unwrap();
            (call["id"].as_u64().unwrap(), call["method"].as_str().unwrap().to_string(), call["params"].clone())
        };
        self.calls.try_iter().map(read).collect()
    }
    fn only_call(&self) -> (u64, String, Value) {
        let mut calls = self.calls();
        assert_eq!(calls.len(), 1, "{calls:?}");
        calls.remove(0)
    }
    fn screen(&mut self) -> Vec<String> {
        let mut terminal = Terminal::new(TestBackend::new(self.size.0, self.size.1)).unwrap();
        terminal.draw(|frame| self.app.draw(frame)).unwrap();
        let cells = terminal.backend().buffer().content();
        let line = |row: &[ratatui::buffer::Cell]| row.iter().map(|c| c.symbol()).collect::<String>();
        cells.chunks(self.size.0.max(1) as usize).map(|row| line(row).trim_end().to_string()).collect()
    }
    /// Where a text is on the screen.
    fn find(&mut self, text: &str) -> (u16, u16) {
        let screen = self.screen();
        let found = screen.iter().enumerate().find_map(|(y, l)| l.find(text).map(|x| (l[..x].width(), y)));
        let (x, y) = found.unwrap_or_else(|| panic!("no {text:?} in\n{}", screen.join("\n")));
        (x as u16, y as u16)
    }
    fn shows(&mut self, text: &str) -> bool {
        let screen = self.screen();
        println!("looking for {text:?} in\n{}\n", screen.join("\n")); // seen only when the test fails
        screen.iter().any(|line| line.contains(text))
    }
    /// The question in view has been there for a while.
    fn look(&mut self) {
        self.app.asks.front_mut().unwrap().look();
    }
    fn approval(&mut self, id: &str) {
        self.say(
            "ApprovalRequested",
            json!({"request_id": id, "kind": "command", "title": format!("Run {id}?"),
            "input": {"command": id}, "options": [
                {"id": "yes", "label": "Yes", "kind": "allow_once"}, {"id": "no", "label": "No", "kind": "deny"}]}),
        );
    }
}

#[test]
fn a_message_goes_to_abc_and_comes_back_when_it_is_refused() {
    let mut w = Window::new();
    w.write("hello");
    w.press(KeyCode::Enter);
    let (id, method, params) = w.only_call();
    assert_eq!((method.as_str(), params), ("submit", json!({"text": "hello"})));
    assert_eq!(w.app.prompt.editor.text, "");
    w.write("next");
    w.answer(json!({"id": id, "error": {"code": 1, "message": "not now"}}));
    assert!(w.shows("not now"));
    assert!(w.app.prompt.editor.text.starts_with("hello") && w.app.prompt.editor.text.ends_with("next"));
}

#[test]
fn a_command_of_the_windows_own_opens_its_list_and_the_choice_goes_to_abc() {
    let mut w = Window::new();
    w.write("/mode");
    w.press(KeyCode::Enter);
    assert!(w.calls().is_empty() && w.shows("Select permission mode"));
    w.press(KeyCode::Down);
    w.press(KeyCode::Enter);
    let (_, method, params) = w.only_call();
    assert_eq!((method.as_str(), params), ("set_mode", json!({"mode": "plan"})));
    w.write("/clear");
    w.press(KeyCode::Enter);
    assert_eq!(w.only_call().1, "submit", "abc's own commands go to it");
}

#[test]
fn approvals_are_asked_in_turn_over_what_is_open_and_nothing_typed_is_lost() {
    let mut w = Window::new();
    w.write("draft");
    w.app.command("help");
    w.approval("one");
    w.approval("two");
    assert!(w.shows("Run one?") && !w.shows("Run two?"));
    w.look();
    w.press(KeyCode::Enter);
    let (_, method, params) = w.only_call();
    assert_eq!(
        (method.as_str(), &params["request_id"], &params["option_id"]),
        ("answer", &json!("one"), &json!("yes"))
    );
    assert!(w.shows("Run two?"));
    w.press(KeyCode::Esc);
    assert_eq!(w.only_call().2["option_id"], "no");
    assert!(w.shows("Esc to close"), "the help that was open is back");
    w.press(KeyCode::Esc);
    assert!(w.shows("draft") && w.calls().is_empty());
}

#[test]
fn an_approval_closed_by_abc_goes_from_the_screen() {
    let mut w = Window::new();
    w.approval("one");
    w.approval("two");
    w.say("ApprovalClosed", json!({"request_id": "one", "reason": "cancelled"}));
    assert!(w.shows("Run two?") && !w.shows("Run one?"));
}

#[test]
fn escape_stops_the_turn_and_twice_clears_the_prompt() {
    let mut w = Window::new();
    w.say("Working", json!({"on": true}));
    w.press(KeyCode::Esc);
    assert_eq!(w.only_call().1, "interrupt");
    w.say("Working", json!({"on": false}));
    w.app.last_esc = None;
    w.write("draft");
    w.press(KeyCode::Esc);
    assert_eq!(w.app.prompt.editor.text, "draft");
    w.press(KeyCode::Esc);
    assert!(w.app.prompt.editor.text.is_empty() && w.calls().is_empty());
    w.press(KeyCode::Up);
    assert_eq!(w.app.prompt.editor.text, "draft");
}

#[test]
fn what_waits_is_shown_until_it_goes() {
    let mut w = Window::new();
    w.say("Waiting", json!({"queued": ["after this"], "steering": ["into it"]}));
    assert!(w.shows("after this") && w.shows("into it · going into this turn"));
    w.say("Waiting", json!({}));
    assert!(!w.shows("after this"));
}

#[test]
fn a_sub_agent_opens_in_place_of_the_conversation_and_escape_comes_back() {
    let mut w = Window::new();
    w.say("UserMessage", json!({"text": "the main talk"}));
    w.say(
        "TaskUpdated",
        json!({"task_id": "a1", "state": "started", "kind": "agent", "name": "Checks tests",
        "activity": true}),
    );
    w.say("TaskActivity", json!({"task_id": "a1", "event": {"kind": "message", "text": "its own words"}}));
    assert!(w.shows("the main talk") && !w.shows("its own words"));
    let at = w.find("Checks tests");
    w.mouse(MouseEventKind::Down(MouseButton::Left), at);
    assert!(w.shows("its own words") && !w.shows("the main talk"));
    assert!(w.calls().is_empty(), "abc sends this task's work all along");
    w.press(KeyCode::Esc);
    assert!(w.shows("the main talk"));
}

#[test]
fn a_row_the_mouse_is_on_is_lit_and_nothing_else_is_drawn_for_a_move() {
    let mut w = Window::new();
    w.say("TaskUpdated", json!({"task_id": "a", "state": "started", "kind": "agent", "name": "Reads"}));
    w.say("UserMessage", json!({"text": "a message"}));
    let (row, talk) = (w.find("Reads"), w.find("a message"));
    let lit = |w: &mut Window, (x, y): (u16, u16)| {
        let mut terminal = Terminal::new(TestBackend::new(w.size.0, w.size.1)).unwrap();
        terminal.draw(|frame| w.app.draw(frame)).unwrap();
        terminal.backend().buffer()[(x, y)].bg == w.app.skin.palette.get("USER_BG")
    };
    assert!(!lit(&mut w, row));
    assert!(w.mouse(MouseEventKind::Moved, row), "it came on the row");
    assert!(lit(&mut w, row));
    assert!(!w.mouse(MouseEventKind::Moved, (row.0 + 1, row.1)), "it is on the same row still");
    assert!(w.mouse(MouseEventKind::Moved, talk), "it left the row");
    assert!(!lit(&mut w, row));
    assert!(!w.mouse(MouseEventKind::Moved, (talk.0 + 1, talk.1)));
}

#[test]
fn what_is_written_under_an_open_sub_agent_goes_to_it() {
    let mut w = Window::new();
    let task = |id: &str, takes: bool| json!({"task_id": id, "state": "started", "kind": "agent", "name": id, "activity": true, "messages": takes});
    w.say("TaskUpdated", task("listens", true));
    w.say("TaskUpdated", task("deaf", false));
    let at = w.find("listens");
    w.mouse(MouseEventKind::Down(MouseButton::Left), at);
    w.write("look at the tests too");
    w.press(KeyCode::Enter);
    let (id, method, params) = w.only_call();
    assert_eq!(
        (method.as_str(), &params),
        ("tell_task", &json!({"task_id": "listens", "text": "look at the tests too"}))
    );
    assert!(w.shows("look at the tests too · on its way"));
    w.answer(json!({"id": id, "result": null}));
    assert!(w.shows("look at the tests too · on its way"), "until its conversation has it: it may wait for the turn");
    w.say("TaskActivity", json!({"task_id": "listens", "event": {"text": "look at the tests too"}}));
    assert!(!w.shows("on its way"));
    assert!(w.shows("❯ look at the tests too"), "said in the sub-agent's own conversation");
    w.press(KeyCode::Esc);
    assert!(!w.shows("look at the tests too"));
    // one that takes no messages gives way to the main conversation
    let at = w.find("deaf");
    w.mouse(MouseEventKind::Down(MouseButton::Left), at);
    w.write("to the agent");
    w.press(KeyCode::Enter);
    assert_eq!(w.only_call().1, "submit");
}

#[test]
fn a_bridge_jobs_work_is_asked_for_while_it_is_open() {
    let mut w = Window::new();
    w.say("TaskUpdated", json!({"task_id": "j", "state": "started", "kind": "agent", "name": "Reads", "job_id": "j"}));
    w.app.command("tasks");
    w.press(KeyCode::Enter);
    assert_eq!(w.only_call().1, "open_task");
    w.press(KeyCode::Esc);
    assert_eq!(w.only_call().1, "close_task");
}

#[test]
fn text_dragged_over_is_copied_and_a_click_opens_a_row() {
    let mut w = Window::new();
    w.say("UserMessage", json!({"text": "copy these words"}));
    let (x, y) = w.find("these");
    w.mouse(MouseEventKind::Down(MouseButton::Left), (x, y));
    w.mouse(MouseEventKind::Drag(MouseButton::Left), (x + 4, y));
    w.mouse(MouseEventKind::Up(MouseButton::Left), (x + 4, y));
    w.app.key(KeyEvent::new(KeyCode::Char('C'), KeyModifiers::CONTROL));
    assert_eq!(w.app.copied.take().as_deref(), Some("these"));
    assert!(!w.app.quit);

    let long = (1..40).map(|n| format!("line {n}\n")).collect::<String>();
    w.say("Activity", json!({"event": {"kind": "command", "tool": "Bash", "item_id": "1", "text": "list"}}));
    w.say("Activity", json!({"event": {"kind": "command_result", "item_id": "1", "output": long, "status": "ok"}}));
    assert!(!w.shows("line 30"));
    let at = w.find("list");
    w.mouse(MouseEventKind::Down(MouseButton::Left), at);
    w.mouse(MouseEventKind::Up(MouseButton::Left), at);
    assert!(w.shows("line 30"));
}

#[test]
fn a_paste_never_sends_and_a_typed_enter_after_it_does() {
    let mut w = Window::new();
    w.press(KeyCode::Char('a'));
    w.app.paste("b\nc\n", true);
    assert!(w.calls().is_empty());
    assert_eq!(w.app.prompt.editor.text, "ab\nc\n");
    w.press(KeyCode::Enter);
    assert_eq!(w.only_call().1, "submit");
}

#[test]
fn an_ended_sub_agent_that_takes_no_more_messages_is_not_written_to() {
    let mut w = Window::new();
    let task = |state: &str, takes: bool| json!({"task_id": "a1", "state": state, "kind": "agent", "name": "job", "activity": true, "messages": takes});
    w.say("TaskUpdated", task("started", true));
    let at = w.find("job");
    w.mouse(MouseEventKind::Down(MouseButton::Left), at);
    w.say("TaskUpdated", task("failed", false));
    w.write("go on");
    w.press(KeyCode::Enter);
    assert_eq!(w.only_call().1, "submit");
}

#[test]
fn what_a_job_asks_stays_when_the_session_of_the_windows_agent_ends() {
    let mut w = Window::new();
    w.approval("own");
    w.say(
        "ApprovalRequested",
        json!({"request_id": "a1:q", "kind": "command", "title": "Run the job's?", "task_id": "a1", "options": []}),
    );
    w.say("SessionEnded", json!({"reason": "crashed"}));
    assert!(w.shows("Run the job's?") && !w.shows("Run own?"));
}

#[test]
fn a_session_that_did_not_start_offers_another_agent() {
    let mut w = Window::new();
    w.say("SessionEnded", json!({"reason": "failed_to_start", "error": "no login"}));
    let (id, method, _) = w.only_call();
    assert_eq!(method, "agents");
    w.answer(json!({"id": id, "result": [
        {"agent": "codex", "title": "Codex", "models": [{"id": "m", "label": "M"}], "here": true},
        {"agent": "claude", "title": "Claude Code", "models": [{"id": "o", "label": "Opus"}]}]}));
    assert!(w.shows("no login") && w.shows("Select another agent and model") && w.shows("Claude Code"));
}

/// Every state there is, on every small terminal: nothing is drawn outside it.
#[test]
fn no_size_of_the_terminal_is_too_small() {
    let states: [fn(&mut Window); 7] = [
        |w| w.app.open_task(Some(0)),
        |w| w.say("Working", json!({"on": true})),
        |w| w.write("a long line that is wrapped\tin the prompt 漢字漢字漢字漢字"),
        |w| w.approval("one"),
        |w| w.app.command("help"),
        |w| w.app.command("config"),
        |w| w.app.command("mode"),
    ];
    let mut w = Window::new();
    w.say("UserMessage", json!({"text": "words 漢字 words"}));
    w.say("TaskUpdated", json!({"task_id": "a", "state": "started", "kind": "agent", "name": "N", "activity": true}));
    for state in states {
        w.app.asks.clear();
        state(&mut w);
        for width in 0..24 {
            for height in 0..16 {
                w.size = (width, height);
                w.screen();
                w.mouse(MouseEventKind::Drag(MouseButton::Left), (3, 3));
            }
        }
    }
}

#[test]
fn an_answer_is_only_given_to_a_question_that_has_been_seen() {
    let mut w = Window::new();
    w.write("my own words");
    w.approval("one");
    w.approval("two");
    let yes = w.find("1. Yes");
    w.mouse(MouseEventKind::Down(MouseButton::Left), yes);
    w.press(KeyCode::Char('1'));
    w.press(KeyCode::Enter);
    let (_, method, params) = w.only_call();
    assert_eq!((method.as_str(), &params["text"]), ("submit", &json!("my own words1")), "the keys were for the prompt");
    w.look();
    w.press(KeyCode::Enter);
    assert_eq!(w.only_call().2["request_id"], "one");
    assert!(w.shows("Run two?"));
    w.press(KeyCode::Char('1')); // typed twice for the first one
    w.press(KeyCode::Enter);
    assert!(w.calls().is_empty() && w.app.prompt.editor.text.is_empty());
    w.look();
    let yes = w.find("1. Yes");
    w.mouse(MouseEventKind::Down(MouseButton::Left), yes);
    assert_eq!(w.only_call().2["request_id"], "two");
}

#[test]
fn a_second_click_before_the_next_frame_takes_nothing_from_the_list_that_comes() {
    let mut w = Window::new();
    w.app.command("config");
    let at = w.find("Vim");
    w.mouse(MouseEventKind::Down(MouseButton::Left), at);
    w.mouse(MouseEventKind::Down(MouseButton::Left), at);
    assert!(w.calls().is_empty(), "the first opened the setting's choices; the second was not for them");
}

#[test]
fn an_image_that_comes_after_its_message_went_is_not_put_in_the_next() {
    let mut w = Window::new();
    w.app.key(KeyEvent::new(KeyCode::Char('v'), KeyModifiers::CONTROL));
    let (id, method, _) = w.only_call();
    assert_eq!(method, "paste_image");
    w.write("look");
    w.press(KeyCode::Enter);
    w.write("next");
    w.answer(json!({"id": id, "result": "[Image #1]"}));
    assert!(w.shows("next") && !w.shows("[Image #1]"));
}

#[test]
fn a_search_that_finds_nothing_is_not_sent() {
    let mut w = Window::new();
    w.app.key(KeyEvent::new(KeyCode::Char('r'), KeyModifiers::CONTROL));
    w.write("!nothing like it");
    w.press(KeyCode::Enter);
    assert!(w.calls().is_empty());
}

#[test]
fn a_setting_is_shown_as_abc_saved_it() {
    let mut w = Window::new();
    w.app.command("config");
    w.press(KeyCode::Down); // the agent's model
    w.press(KeyCode::Enter);
    w.press(KeyCode::Down);
    w.press(KeyCode::Enter);
    let (id, method, params) = w.only_call();
    assert_eq!((method.as_str(), params), ("save", json!({"key": ["agents", "codex", "model"], "value": "m"})));
    assert!(w.shows("Nothing saved"), "its values stay until it is saved");
    w.answer(json!({"id": id, "result": {"theme": "light", "agents": {"codex": {"model": "m", "effort": "high"}}}}));
    assert!(w.screen().iter().any(|line| line.contains("Effort") && line.contains("high")), "what abc changed with it");
}

#[test]
fn ctrl_c_copies_what_is_picked_where_the_keys_go_and_then_leaves() {
    let mut w = Window::new();
    let ctrl_c = KeyEvent::new(KeyCode::Char('c'), KeyModifiers::CONTROL);
    w.write("words");
    w.app.key(KeyEvent::new(KeyCode::Home, KeyModifiers::SHIFT));
    w.app.key(ctrl_c);
    assert_eq!(w.app.copied.take().as_deref(), Some("words"));
    w.app.key(ctrl_c);
    assert!(w.app.copied.is_none(), "nothing is picked any more");
    w.app.key(ctrl_c);
    assert!(w.app.quit);
}

#[test]
fn a_last_page_of_sessions_with_none_on_it_leaves_the_list_as_it_was() {
    let mut w = Window::new();
    let one = json!({"session_id": "a", "preview": "the first"});
    w.say("SessionList", json!({"sessions": [one], "next_cursor": "2"}));
    w.say("SessionList", json!({"sessions": [], "cursor": "2"}));
    w.press(KeyCode::Enter);
    assert_eq!(w.only_call().2, json!({"session_id": "a"}));
}

#[test]
fn a_question_with_no_answers_to_pick_is_answered_in_words() {
    let mut w = Window::new();
    let question = json!({"id": "q", "text": "Which port?", "options": [], "allow_text": false});
    w.say(
        "ApprovalRequested",
        json!({"request_id": "r", "kind": "question", "title": "Which port?", "questions": [question],
        "options": [{"id": "yes", "label": "Yes", "kind": "allow_once"}]}),
    );
    w.screen();
    w.look();
    w.press(KeyCode::Down);
    w.press(KeyCode::Enter);
    w.write("8080");
    w.press(KeyCode::Enter);
    assert_eq!(w.only_call().2["answers"], json!({"q": ["8080"]}));
}
