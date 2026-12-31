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
            json!({"version": "1", "cwd": "C:\\work", "home": "C:\\", "settings": {"scene": "off"},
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
    let at = w.find("Theme");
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

fn chord(code: KeyCode, held: KeyModifiers) -> KeyEvent {
    KeyEvent::new(code, held)
}

#[test]
fn escape_stops_the_turn_when_its_question_has_no_refusal_and_not_for_a_jobs() {
    let mut w = Window::new();
    w.say("Working", json!({"on": true}));
    let only_yes = json!([{"id": "yes", "label": "Yes", "kind": "allow_once"}]);
    w.say(
        "ApprovalRequested",
        json!({"request_id": "j", "kind": "command", "title": "Job?", "task_id": "a", "options": only_yes}),
    );
    w.press(KeyCode::Esc);
    assert!(w.calls().is_empty());
    w.say("ApprovalClosed", json!({"request_id": "j", "reason": "answered"}));
    w.say("ApprovalRequested", json!({"request_id": "r", "kind": "command", "title": "Run?", "options": only_yes}));
    w.press(KeyCode::Esc);
    assert_eq!(w.only_call().1, "interrupt");
}

#[test]
fn escape_closes_the_menu_before_it_stops_the_turn() {
    let mut w = Window::new();
    w.say("Working", json!({"on": true}));
    w.write("/mo");
    assert!(w.shows("model"));
    w.press(KeyCode::Esc);
    assert!(w.calls().is_empty(), "the menu closed, the turn goes on");
    w.press(KeyCode::Esc);
    assert_eq!(w.only_call().1, "interrupt");
}

#[test]
fn a_line_break_by_the_keys_of_a_terminal_sends_nothing() {
    let mut w = Window::new();
    w.write("a");
    w.app.key(chord(KeyCode::Enter, KeyModifiers::SHIFT));
    w.write("b");
    w.app.key(chord(KeyCode::Char('j'), KeyModifiers::CONTROL));
    w.write("c");
    assert_eq!(w.app.prompt.editor.text, "a\nb\nc");
    assert!(w.calls().is_empty());
    let (top, bottom) = (w.find("❯ a"), w.find("  c"));
    assert_eq!(bottom.1 - top.1, 2, "the box has grown");
}

#[test]
fn the_mode_goes_round_by_shift_tab_and_alt_m() {
    let mut w = Window::new();
    w.press(KeyCode::BackTab);
    assert_eq!(w.only_call().2, json!({"mode": "plan"}));
    w.say("StateChanged", json!({"mode": "plan"}));
    w.app.key(chord(KeyCode::Char('m'), KeyModifiers::ALT));
    assert_eq!(w.only_call().2, json!({"mode": "ask"}));
}

#[test]
fn work_shows_its_time_and_the_key_that_stops_it_until_it_ends() {
    let mut w = Window::new();
    w.say("Working", json!({"on": true}));
    w.app.working = Instant::now().checked_sub(Duration::from_secs(5));
    let line = w.screen().into_iter().find(|l| l.contains("esc")).unwrap();
    assert!(line.contains("5s"), "{line}");
    w.say("Working", json!({"on": false}));
    assert!(!w.shows("5s") && w.app.next_frame().is_none(), "nothing moves any more");
}

#[test]
fn a_turn_the_agent_starts_says_so_and_one_of_the_users_does_not() {
    let mut w = Window::new();
    w.say("TurnStarted", json!({"turn_id": "1", "origin": "user"}));
    assert!(!w.shows("on its own"));
    w.say("TurnStarted", json!({"turn_id": "2", "origin": "agent"}));
    assert!(w.shows("The agent started this turn on its own"));
}

#[test]
fn the_footer_tells_the_mode_the_model_and_the_context_left() {
    let mut w = Window::new();
    w.say("UsageUpdated", json!({"context_used": 60, "context_size": 100}));
    let foot = w.screen().pop().unwrap();
    assert!(["M", "low", "40%"].iter().all(|word| foot.contains(word)), "{foot}");
}

#[test]
fn a_saved_look_abc_does_not_have_is_said_once() {
    let mut w = Window::new();
    w.say("Hello", json!({"version": "1", "cwd": "C:\\work", "settings": {"scene": "moon base", "theme": "dark"}, "agents": [], "history": []}));
    let said = |w: &mut Window| w.screen().iter().filter(|l| l.contains("is not one abc has")).count();
    w.size = (80, 60);
    assert!(w.shows("The saved scene moon base") && said(&mut w) == 1);
}

#[test]
fn the_keyboard_goes_to_the_tasks_and_escape_gives_it_back() {
    let mut w = Window::new();
    for id in ["a", "b"] {
        w.say("TaskUpdated", json!({"task_id": id, "state": "started", "kind": "agent", "name": id, "activity": true}));
    }
    w.app.key(chord(KeyCode::Char('t'), KeyModifiers::CONTROL));
    assert!(w.shows("❯ a"));
    w.press(KeyCode::Down);
    assert!(w.shows("❯ b"));
    w.press(KeyCode::Esc);
    w.write("x");
    assert_eq!(w.app.prompt.editor.text, "x");
    assert!(!w.shows("❯ b") && w.calls().is_empty());
}

#[test]
fn x_stops_a_task_and_one_that_ended_says_so_and_is_no_error() {
    let mut w = Window::new();
    let task = |state: &str| json!({"task_id": "a", "state": state, "kind": "agent", "name": "Ada", "activity": true});
    w.say("TaskUpdated", task("started"));
    w.say("SessionReady", json!({"backend": "agy", "capabilities": {}})); // its route stops no task; abc stops its own
    w.app.command("tasks");
    w.press(KeyCode::Char('x'));
    let (id, method, _) = w.only_call();
    assert_eq!(method, "stop_task");
    w.say("TaskUpdated", task("finished"));
    w.answer(json!({"id": id, "error": {"code": 1, "message": "no such task"}}));
    assert!(w.shows("Ada has already ended") && !w.shows("no such task"));
}

#[test]
fn a_question_over_an_open_sub_agent_is_answered_and_leaves_it_open() {
    let mut w = Window::new();
    w.say("TaskUpdated", json!({"task_id": "a", "state": "started", "kind": "agent", "name": "Ada", "activity": true}));
    w.say("TaskActivity", json!({"task_id": "a", "event": {"kind": "message", "text": "its own words"}}));
    w.app.open_task(Some(0));
    w.say("UserMessage", json!({"text": "sent from the queue"}));
    w.approval("one");
    assert!(w.shows("Run one?") && w.shows("its own words"));
    w.look();
    w.press(KeyCode::Enter);
    assert_eq!(w.only_call().2["request_id"], "one");
    assert!(w.shows("its own words") && !w.shows("sent from the queue"));
    w.press(KeyCode::Esc);
    assert!(w.shows("sent from the queue"));
}

#[test]
fn a_change_of_mcp_servers_starts_on_no_and_fits_a_small_window() {
    let mut w = Window::new();
    w.size = (60, 16);
    let lines: Vec<String> = (0..30).map(|n| format!("a line of the change {n}")).collect();
    w.say("McpChangeReady", json!({"change_id": "c", "lines": lines, "loads": ""}));
    assert!(w.shows("❯ 1. No") && w.shows("2. Yes, do it") && w.shows("a taller window shows the rest"));
    w.press(KeyCode::Esc);
    assert_eq!(w.only_call().1, "drop_mcp_change");
}

#[test]
fn the_limits_that_cannot_be_read_are_not_waited_for() {
    let mut w = Window::new();
    w.app.command("usage");
    assert!(w.shows("reading…"));
    w.say("CallFailed", json!({"call": "read_limits", "message": "the plan did not answer"}));
    assert!(!w.shows("reading…") && w.shows("the plan did not answer"));
}

#[test]
fn the_agents_own_commands_are_in_the_menu_and_the_help_and_the_windows_come_first() {
    let mut w = Window::new();
    w.size = (80, 80);
    w.say("CommandsChanged", json!({"slash_commands": [{"name": "review", "description": "Reviews the change"}, {"name": "usage", "description": "theirs"}]}));
    w.app.command("help");
    assert!(w.shows("/review  Reviews the change"));
    w.press(KeyCode::Esc);
    w.write("/review");
    assert!(w.shows("Reviews the change"));
    let all = &w.app.prompt.commands;
    let usage: Vec<_> = all.iter().filter(|c| c.id == "usage").collect();
    assert!(usage.len() == 1 && usage[0].description != "theirs");
}

#[test]
fn the_draft_behind_the_history_is_told_when_an_image_comes() {
    let mut w = Window::new();
    w.app.prompt.history = vec!["earlier".into()];
    w.write("see [Image #1]");
    w.screen();
    w.press(KeyCode::Up);
    assert_eq!(w.app.prompt.editor.text, "earlier");
    w.app.key(chord(KeyCode::Char('v'), KeyModifiers::CONTROL));
    assert!(w.only_call().2["draft"].as_str().unwrap().contains("[Image #1]"), "abc keeps the image it names");
}

#[test]
fn a_history_ends_at_rest_and_opens_nothing() {
    let mut w = Window::new();
    w.say(
        "SessionHistory",
        json!({"older": true, "turns": [
        {"status": "completed", "entries": [{"text": "what I asked"}, {"kind": "message", "text": "what it said"}]},
        {"status": "interrupted", "entries": [{"text": "then this"}]}]}),
    );
    let (older, asked, said, then) =
        (w.find("Older turns"), w.find("what I asked"), w.find("what it said"), w.find("then this"));
    assert!(older.1 < asked.1 && asked.1 < said.1 && said.1 < then.1);
    assert!(w.shows("Interrupted") && w.app.working.is_none() && w.app.dialog.is_none());
}

#[test]
fn abcs_guess_shows_only_at_rest_and_is_never_sent_by_itself() {
    let mut w = Window::new();
    w.say("Working", json!({"on": true}));
    w.say("MessageGuess", json!({"text": "run the tests"}));
    assert!(!w.shows("run the tests"));
    w.say("Working", json!({"on": false}));
    w.say("MessageGuess", json!({"text": "run the tests"}));
    assert!(w.shows("run the tests"));
    w.press(KeyCode::Enter);
    assert!(w.calls().is_empty());
    w.press(KeyCode::Right);
    w.press(KeyCode::Enter);
    assert_eq!(w.only_call().2, json!({"text": "run the tests"}));
}

#[test]
fn a_note_goes_after_a_yes_and_none_is_offered_for_a_sub_agent() {
    let mut w = Window::new();
    let ask = |id: &str, task: Value| {
        json!({"request_id": id, "kind": "command", "title": "Run?", "task_id": task, "can_add_message": true,
        "options": [{"id": "yes", "label": "Yes", "kind": "allow_once"}]})
    };
    w.say("ApprovalRequested", ask("job", json!("a")));
    w.look();
    w.press(KeyCode::Tab);
    assert!(!w.app.asks[0].typing(), "it would reach the wrong agent");
    w.say("ApprovalClosed", json!({"request_id": "job", "reason": "answered"}));
    w.say("ApprovalRequested", ask("own", Value::Null));
    w.look();
    w.press(KeyCode::Tab);
    w.write("and the docs");
    w.press(KeyCode::Enter);
    let (id, method, _) = w.only_call();
    assert_eq!(method, "answer");
    w.answer(json!({"id": id, "result": null}));
    assert_eq!(w.only_call().2, json!({"text": "and the docs"}));
}

#[test]
fn a_model_and_its_level_go_in_one_call() {
    let mut w = Window::new();
    w.app.command("model");
    let (id, ..) = w.only_call();
    w.answer(json!({"id": id, "result": [{"agent": "codex", "title": "Codex", "here": true, "model": "m",
        "models": [{"id": "m", "label": "M", "efforts": ["low", "high"]}, {"id": "n", "label": "N", "efforts": ["low", "high"]}]}]}));
    w.press(KeyCode::Down);
    w.press(KeyCode::Right);
    w.press(KeyCode::Right);
    w.press(KeyCode::Enter);
    let (_, method, params) = w.only_call();
    assert!(method == "set_model" && params["model"] == "n" && params["effort"] == "high", "{method} {params}");
}

#[test]
fn the_first_key_stops_the_scene() {
    let mut w = Window::new();
    w.size = (120, 50);
    w.say(
        "Hello",
        json!({"version": "1", "cwd": "C:\\work", "settings": {"scene": "aurora"}, "agents": [], "history": []}),
    );
    w.screen();
    assert!(w.app.scene_plays());
    w.write("h");
    assert!(!w.app.scene_plays() && w.app.scene.is_some(), "it stays as a still picture");
}

#[test]
fn a_look_is_put_on_as_soon_as_it_is_saved() {
    let mut w = Window::new();
    let before = w.app.skin.palette.get("TEXT");
    w.app.ask("save", json!({}), Asked::Saved("theme".into()));
    let (id, ..) = w.only_call();
    w.answer(json!({"id": id, "result": {"theme": "light", "scene": "off"}}));
    assert_ne!(w.app.skin.palette.get("TEXT"), before);
}

#[test]
fn messages_given_back_stand_in_the_order_they_were_sent_ahead_of_the_draft() {
    let mut w = Window::new();
    w.write("typed since");
    for text in ["first", "second", "third"] {
        w.say("GivenBack", json!({"text": text}));
    }
    assert_eq!(w.app.prompt.editor.text, "first\nsecond\nthird\ntyped since");
    w.write("!");
    w.press(KeyCode::Enter);
    w.say("GivenBack", json!({"text": "fourth"}));
    assert_eq!(w.app.prompt.editor.text, "fourth");
    for draft in ["\n\nindented", "\nx"] {
        w.app.prompt.set(draft);
        w.say("GivenBack", json!({"text": "a"}));
        w.say("GivenBack", json!({"text": "b"}));
        assert_eq!(w.app.prompt.editor.text, format!("a\nb\n{draft}"), "the draft stays as it was typed");
        w.press(KeyCode::Enter);
    }
}

#[test]
fn the_last_turns_tokens_are_shown_whenever_they_come_and_a_turn_with_none_keeps_them() {
    let mut w = Window::new();
    let shows = |w: &mut Window, text: &str| {
        w.app.open(Dialog::Panel(Panel::Usage, 0));
        assert!(w.shows(text));
        w.press(KeyCode::Esc);
    };
    let end = |w: &mut Window, n: i64| {
        w.say("TurnStarted", json!({"turn_id": "t", "origin": "user"}));
        w.say("TurnEnded", json!({"turn_id": "t", "status": "completed", "usage": {"output_tokens": n}}));
    };
    end(&mut w, 11);
    shows(&mut w, "output 11");
    end(&mut w, 22); // the next turn's, from an agent that counts only at the end
    shows(&mut w, "output 22");
    end(&mut w, 0); // a command that ran no model
    w.say("UsageUpdated", json!({"tokens": {"output_tokens": 0}}));
    shows(&mut w, "output 22");
    w.say("UsageUpdated", json!({"tokens": {"output_tokens": 33}}));
    shows(&mut w, "output 33"); // told after the turn's end: that turn's, not the next one's
    end(&mut w, 44);
    shows(&mut w, "output 44");
    w.say("TurnStarted", json!({"turn_id": "t", "origin": "user"}));
    w.say("UsageUpdated", json!({"tokens": {"output_tokens": 55}}));
    w.say("TurnEnded", json!({"turn_id": "t", "status": "completed", "usage": {"output_tokens": 66}}));
    shows(&mut w, "output 55"); // its own count came first
}

#[test]
fn saved_sessions_that_come_late_do_not_cover_what_was_opened_since() {
    let mut w = Window::new();
    let one = json!({"sessions": [{"session_id": "a", "preview": "an old talk"}]});
    w.app.command("config");
    w.say("SessionList", one.clone());
    assert!(w.shows("Settings") && !w.shows("an old talk"));
    w.press(KeyCode::Esc);
    w.say("SessionList", one);
    assert!(w.shows("an old talk"));
}

#[test]
fn a_reopened_conversation_is_drawn_whole_and_its_steps_open() {
    let mut w = Window::new();
    let step = |id: &str, out: &str| {
        [
            json!({"kind": "command", "item_id": id, "command": "make"}),
            json!({"kind": "command_result", "item_id": id, "output": out, "status": "ok"}),
        ]
    };
    let [run, ran] = step("c1", "all\nof\nits\nmany\nlines\nto\nthe\nlast");
    w.say("SessionHistory", json!({"turns": [
        {"status": "completed", "entries": [{"text": "build it"}, run, ran, {"kind": "message", "item_id": "m", "text": "It is built."}]},
        {"status": "completed", "entries": [{"text": "again"}, {"kind": "message", "item_id": "m", "text": "Built twice."}]}]}));
    // two turns may name their messages the same: each has its own row
    let (first, second) = (w.find("It is built."), w.find("Built twice."));
    assert!(w.find("build it").1 < first.1 && first.1 < w.find("again").1 && w.find("again").1 < second.1);
    assert!(!w.shows("last"));
    w.app.key(chord(KeyCode::Char('o'), KeyModifiers::CONTROL));
    assert!(w.shows("last"));
    // and so has a new one
    w.say("Activity", json!({"event": {"kind": "message_delta", "item_id": "m", "text": "A third."}}));
    assert!(w.shows("It is built.") && w.shows("Built twice.") && w.shows("A third."));
}

#[test]
fn a_window_starts_in_the_saved_look_and_in_the_dark_one_without() {
    let dark = Window::new().app.skin.palette.get("TEXT");
    let mut w = Window::new();
    let hello = |settings: Value| json!({"version": "1", "cwd": "C:\\work", "home": "C:\\", "settings": settings, "agents": [], "history": []});
    w.say("Hello", hello(json!({"scene": "off", "theme": "light"})));
    assert_ne!(w.app.skin.palette.get("TEXT"), dark);
    w.say("Hello", hello(json!({"scene": "off"})));
    assert_eq!(w.app.skin.palette.get("TEXT"), dark);
}

#[test]
fn the_faster_tier_is_told_in_the_agents_own_words() {
    let mut w = Window::new();
    let fast = |about: &str| {
        json!({"backend": "codex", "session_id": "s", "cwd": "C:\\work", "fast": false,
        "capabilities": {"fast": {"id": "f", "label": "Fast", "description": about}}})
    };
    w.say("SessionReady", fast("twice the speed"));
    w.say("StateChanged", json!({"fast": true}));
    assert!(w.shows("Fast is on: twice the speed"));
    w.app.open(Dialog::Panel(Panel::Status, 0));
    assert!(w.shows("on (twice the speed)"));
    w.press(KeyCode::Esc);
    w.say("StateChanged", json!({"fast": false}));
    assert!(w.shows("Fast is off"));
    w.say("SessionReady", fast(""));
    w.say("StateChanged", json!({"fast": true}));
    w.app.open(Dialog::Panel(Panel::Status, 0));
    assert!(!w.shows("on ("), "no brackets with nothing in them");
}

#[test]
fn an_ended_tasks_row_goes_on_time_with_nothing_else_to_wake_the_window() {
    let mut w = Window::new();
    let task = |state: &str| json!({"task_id": "a", "state": state, "kind": "agent", "name": "Ada", "activity": true});
    w.say("TaskUpdated", task("started"));
    w.say("TaskUpdated", task("finished"));
    assert!(w.shows("✓ done"));
    w.app.tasks.list[0].age();
    // as the frame loop does when it wakes: what is due by now moves on, and is drawn
    let now = Instant::now();
    assert!(w.app.next_frame().is_some_and(|due| due <= now), "the window wakes for it");
    w.app.advance(now);
    assert!(!w.shows("✓ done"));
    assert!(w.app.next_frame().is_none_or(|due| due > Instant::now()), "and then sleeps");
}

#[test]
fn an_approval_that_offers_no_answer_takes_any_key_and_esc_puts_it_away() {
    let mut w = Window::new();
    let ask = |w: &mut Window, more: Value| {
        let mut request = json!({"request_id": "r", "kind": "command", "title": "Run it?", "options": []});
        request.as_object_mut().unwrap().extend(more.as_object().unwrap().clone());
        w.say("ApprovalRequested", request);
        w.look();
    };
    w.say("Working", json!({"on": true}));
    ask(&mut w, json!({}));
    for code in [KeyCode::Down, KeyCode::Up, KeyCode::Enter, KeyCode::Char('1'), KeyCode::Tab] {
        w.press(code);
    }
    assert!(w.calls().is_empty() && w.shows("Run it?"));
    w.press(KeyCode::Esc);
    assert_eq!(w.only_call().1, "interrupt", "the turn that asks is stopped");
    assert!(!w.shows("Run it?"));
    ask(&mut w, json!({"task_id": "a"}));
    w.press(KeyCode::Esc);
    assert!(w.calls().is_empty() && !w.shows("Run it?"), "a sub-agent's: only put away");
    let questions = json!([{"id": "q1", "text": "Which one?", "options": [{"label": "a"}]}]);
    ask(&mut w, json!({"kind": "question", "questions": questions}));
    w.press(KeyCode::Enter);
    assert!(w.calls().is_empty() && w.shows("Which one?"));
    w.press(KeyCode::Esc);
    assert!(!w.shows("Which one?"));
}

#[test]
fn the_pick_a_start_waits_for_is_shown_whatever_is_open() {
    let mut w = Window::new();
    w.app.facts.started = false;
    w.app.facts.hello.pick_session = true;
    w.app.command("config");
    w.say("SessionList", json!({"sessions": [{"session_id": "a", "preview": "an old talk"}]}));
    assert!(w.shows("an old talk"));
}

#[test]
fn a_wait_for_the_plans_reset_says_when_abc_goes_on_and_escape_cancels_it() {
    let mut window = Window::new();
    let at = Local::now().with_timezone(&chrono::Utc).to_rfc3339();
    window.say("Resuming", json!({"at": at}));
    let line = format!("Resuming at {} · esc to cancel", clock(&at, Local::now()).unwrap());
    assert!(window.screen().iter().any(|row| row.contains(&line)), "{:?}", window.screen());
    window.press(KeyCode::Esc);
    assert_eq!(window.only_call().1, "interrupt");
    window.say("Resuming", json!({}));
    assert!(!window.screen().iter().any(|row| row.contains("Resuming")));
    window.press(KeyCode::Esc);
    assert!(window.calls().is_empty());
}

#[test]
fn usage_asks_for_every_plan_and_each_line_fills_in_as_it_comes() {
    let mut window = Window::new();
    window.write("/usage");
    window.press(KeyCode::Enter);
    let asked: Vec<String> = window.calls().into_iter().map(|call| call.1).collect();
    assert!(asked.contains(&"read_limits".into()) && asked.contains(&"read_plans".into()), "{asked:?}");
    let old = (Local::now() - TimeDelta::minutes(200)).to_rfc3339();
    let week = |used: f64| json!([{"name": "weekly", "label": "Week", "used_percent": used}]);
    window.say(
        "PlanLimits",
        json!({"plan": "claude", "title": "Claude plan", "limits": week(40.0), "read_at": old,
        "reading": true}),
    );
    window.say("PlanLimits", json!({"plan": "nvidia", "title": "NVIDIA free tier", "note": "reports no limits"}));
    window.say("PlanLimits", json!({"plan": "agy_claude_gpt", "title": "Told of in another line"}));
    let rows = |window: &mut Window| window.screen().join("\n");
    let shown = rows(&mut window);
    assert!(shown.contains("Claude plan · read 3h 20m ago · reading…") && shown.contains("40% used"), "{shown}");
    assert!(shown.contains("NVIDIA free tier · reports no limits") && !shown.contains("Told of"), "{shown}");
    let now = Local::now().to_rfc3339();
    window.say("PlanLimits", json!({"plan": "claude", "title": "Claude plan", "limits": week(43.0), "read_at": now}));
    let shown = rows(&mut window);
    assert!(shown.contains("43% used") && !shown.contains("40% used") && !shown.contains("reading… "), "{shown}");
}

/// Whatever the terminal's own colours: nothing on the screen is left to them, in either theme, with a scene and
/// the command menu open, and after a change of theme.
#[test]
fn every_cell_has_the_themes_own_colours_and_the_empty_ones_its_page() {
    use ratatui::style::Color;
    let mut w = Window::new();
    let cells = |w: &mut Window| {
        let mut terminal = Terminal::new(TestBackend::new(w.size.0, w.size.1)).unwrap();
        terminal.draw(|frame| w.app.draw(frame)).unwrap();
        terminal.backend().buffer().content().to_vec()
    };
    let mut pages = Vec::new();
    for (theme, scene) in [("dark", "off"), ("light", "off"), ("light", "cabin-day"), ("dark", "cabin-day")] {
        w.say(
            "Hello",
            json!({"version": "1", "cwd": "C:\\work", "home": "C:\\", "agents": [], "history": [],
            "settings": {"scene": scene, "theme": theme}}),
        );
        w.write("/");
        for _ in 0..2 {
            let cells = cells(&mut w);
            let bare: Vec<_> = cells.iter().filter(|c| c.bg == Color::Reset || c.fg == Color::Reset).collect();
            assert!(bare.is_empty(), "{theme}, {scene}: {} cells in the terminal's own colours", bare.len());
            pages.push((
                theme,
                w.app.skin.palette.get("PAGE"),
                cells.iter().filter(|c| c.symbol() == " ").last().unwrap().bg,
            ));
            w.press(KeyCode::Esc);
        }
    }
    assert!(pages.iter().all(|(_, page, drawn)| page == drawn), "{pages:?}");
    assert!(pages.iter().any(|p| p.1 != pages[0].1));
}

// --- `/private` ---

/// The screen, open and with these keys kept.
fn private(names: &[&str]) -> Window {
    let mut w = Window::new();
    w.write("/private");
    w.press(KeyCode::Enter);
    let (id, method, _) = w.only_call();
    assert_eq!(method, "keys");
    w.answer(json!({"id": id, "result": {"names": names}}));
    w
}

#[test]
fn a_pasted_key_shows_as_dots_and_goes_to_abc_by_a_call_of_its_own() {
    let mut w = private(&["OLD_ONE"]);
    assert!(w.shows("OLD_ONE"));
    w.app.paste("# mine\nGH_TOKEN=sk-made-up\nexport B = two==\n", false);
    assert!(w.shows("GH_TOKEN=•••••") && w.shows("export B =•••••") && !w.shows("made") && !w.shows("mine"));
    assert!(!w.shows("two"));
    w.press(KeyCode::Enter);
    let (id, method, params) = w.only_call();
    let text = "# mine\nGH_TOKEN=sk-made-up\nexport B = two==\n";
    assert_eq!((method.as_str(), params), ("keep_keys", json!({"text": text, "name": ""})));
    w.answer(json!({"id": id, "result": {"names": ["B", "GH_TOKEN"], "note": "Kept GH_TOKEN, B."}}));
    assert!(w.shows("Kept GH_TOKEN, B.") && !w.shows("•"));
    w.press(KeyCode::Esc);
    assert!(!w.shows("Private:") && w.app.prompt.editor.text.is_empty());
    w.press(KeyCode::Up); // the history has the command and nothing of the key
    assert_eq!(w.app.prompt.editor.text, "/private");
}

#[test]
fn a_key_pasted_alone_is_asked_its_name_and_comes_back_when_it_is_refused() {
    let mut w = private(&[]);
    w.app.paste("c2stbWFkZQ==", false); // ends as `NAME=` does, and is none
    assert!(w.shows("••••••••••••") && !w.shows("c2st"));
    w.press(KeyCode::Enter);
    assert!(w.calls().is_empty() && w.shows("What is this key called?"));
    w.write("MY KEY");
    assert!(w.shows("MY KEY"));
    w.press(KeyCode::Enter);
    let (id, _, params) = w.only_call();
    assert_eq!(params, json!({"text": "c2stbWFkZQ==", "name": "MY KEY"}));
    w.answer(json!({"id": id, "error": {"code": 1, "message": "Letters only."}}));
    assert!(w.shows("Letters only.") && w.shows("MY KEY"));
    w.press(KeyCode::Esc);
    assert!(w.shows("••••••••••••"));
}

#[test]
fn a_key_is_taken_out_with_delete_pressed_twice() {
    let mut w = private(&["A", "B"]);
    w.press(KeyCode::Delete); // on none
    w.press(KeyCode::Down);
    w.press(KeyCode::Down);
    w.press(KeyCode::Delete);
    assert!(w.calls().is_empty() && w.shows("❯ B  Delete again"));
    w.press(KeyCode::Up);
    w.press(KeyCode::Delete);
    assert!(w.calls().is_empty());
    w.press(KeyCode::Delete);
    let (_, method, params) = w.only_call();
    assert_eq!((method.as_str(), params), ("remove_key", json!({"name": "A"})));
}

#[test]
fn a_question_waits_while_a_key_is_typed_and_none_of_it_is_taken_for_an_answer() {
    let mut w = private(&[]);
    w.approval("rm");
    assert!(w.shows("Your agent asks something") && !w.shows("Run rm?"));
    w.look();
    w.write("1");
    w.app.paste("1\n", false);
    assert!(w.calls().is_empty());
    w.press(KeyCode::Esc);
    assert!(w.shows("Run rm?"));
}

#[test]
fn a_key_typed_after_the_command_opens_the_screen_with_it_and_is_sent_to_nobody() {
    let mut w = Window::new();
    w.write("/private A=made-up");
    w.press(KeyCode::Enter);
    assert_eq!(w.only_call().1, "keys");
    assert!(w.shows("A=•••••••") && !w.shows("made-up"));
    w.press(KeyCode::Esc);
    w.press(KeyCode::Up);
    assert!(!w.app.prompt.editor.text.contains("made-up"));
}

#[test]
fn a_key_after_the_command_is_sent_to_nobody_however_it_is_written_and_whatever_is_open() {
    for open in [false, true] {
        let mut w = Window::new();
        if open {
            w.say("TaskUpdated", json!({"task_id": "t1", "state": "started", "kind": "agent", "name": "a", "activity": true, "messages": true}));
            w.app.open_task(Some(0));
            w.calls();
        }
        w.app.act(Act::SendNow(" /private A=made-up".into()));
        assert_eq!(w.only_call().1, "keys");
        w.press(KeyCode::Esc);
        w.app.act(Act::Submit("  /Private\nA=made-up".into()));
        assert_eq!(w.only_call().1, "keys");
        assert!(w.shows("A=•••••••") && !w.shows("made-up"));
    }
}

#[test]
fn what_opens_while_a_key_is_typed_waits_until_the_screen_is_closed() {
    let mut w = private(&[]);
    w.app.paste("made-up", false);
    w.say("McpChangeReady", json!({"change_id": "m1", "lines": ["add probe"], "loads": ""}));
    assert!(w.shows("•••••••") && !w.shows("add probe"));
    w.write("1");
    w.press(KeyCode::Enter);
    assert!(w.calls().is_empty() && w.shows("What is this key called?"));
    w.press(KeyCode::Esc); // to the key
    w.press(KeyCode::Esc);
    assert!(w.shows("add probe") && !w.shows("•"));
}

#[test]
fn only_names_of_an_env_file_show_and_a_key_of_several_lines_is_one_key() {
    let mut w = private(&[]);
    w.app.paste("D=\"-----BEGIN\nab=cd\\\"\nef=gh\" # x\nMY_KEY==abc\nE='it' \nF=1", false);
    for name in ["D=•", "MY_KEY=•", "E=•", "F=•"] {
        assert!(w.shows(name), "{name}");
    }
    assert!(!w.shows("ab=") && !w.shows("ef="));
    w.press(KeyCode::Enter);
    assert_eq!(w.only_call().2["name"], "");
    let mut w = private(&[]);
    w.app.paste("-----BEGIN\nab=cd\nEND", false);
    assert!(!w.shows("ab="));
    w.press(KeyCode::Enter);
    assert!(w.calls().is_empty() && w.shows("What is this key called?"));
}

#[test]
fn a_late_list_of_names_takes_neither_a_key_that_was_sent_nor_what_was_said_of_it() {
    let mut w = Window::new();
    w.write("/private BAD");
    w.press(KeyCode::Enter);
    let list = w.only_call().0;
    w.press(KeyCode::Enter);
    w.write("NO NAME");
    w.press(KeyCode::Enter);
    let kept = w.only_call().0;
    w.answer(json!({"id": list, "result": {"names": ["OLD"], "note": ""}}));
    w.answer(json!({"id": kept, "error": {"code": 1, "message": "Letters only."}}));
    assert!(w.shows("Letters only.") && w.shows("NO NAME") && w.shows("OLD"));
}

#[test]
fn more_of_a_key_pasted_where_its_name_goes_is_hidden_and_joins_the_key() {
    let mut w = private(&[]);
    w.app.paste("made-up-one", false);
    w.press(KeyCode::Enter); // as Windows may give the first line's end of a paste
    w.app.paste("made-up-two", false);
    assert!(!w.shows("made") && w.shows("•••••••••••"));
    w.press(KeyCode::Enter);
    w.app.paste("MY_KEY", false);
    assert!(w.shows("MY_KEY"));
    w.press(KeyCode::Enter);
    assert_eq!(w.only_call().2, json!({"text": "made-up-one\nmade-up-two", "name": "MY_KEY"}));
}

#[test]
fn a_connection_string_is_a_key_and_not_a_name_with_one() {
    let mut w = private(&[]);
    w.app.paste("DefaultEndpoints=https;AccountKey=made", false);
    assert!(!w.shows("Default"));
    w.press(KeyCode::Enter);
    assert!(w.calls().is_empty() && w.shows("What is this key called?") && w.shows("what stands before the ="));
    let mut w = private(&[]);
    w.app.paste("api_key=made", false);
    assert!(w.shows("api_key=••••"));
}

#[test]
fn a_line_with_a_key_is_not_brought_back_and_a_quick_esc_answers_no_question() {
    let mut w = Window::new();
    w.write(" /private made-up");
    w.press(KeyCode::Esc);
    w.press(KeyCode::Esc);
    w.press(KeyCode::Up);
    assert!(w.app.prompt.editor.text.is_empty());
    let mut w = private(&[]);
    w.approval("rm");
    w.press(KeyCode::Esc);
    w.press(KeyCode::Esc);
    assert!(w.calls().is_empty() && w.shows("Run rm?"));
}

// --- the private chat ---

/// The chat, open and with its model there.
fn chat() -> Window {
    let mut w = private(&["A"]);
    w.press(KeyCode::Tab);
    let (id, method, _) = w.only_call();
    assert_eq!(method, "private_ready");
    assert!(w.shows("It is starting"));
    w.answer(json!({"id": id, "result": "small:4b"}));
    w
}

/// Sends it a message, and gives the id of the call that waits for what comes.
fn tell(w: &mut Window, text: &str) -> u64 {
    w.write(text);
    w.press(KeyCode::Enter);
    let calls = w.calls();
    assert_eq!((calls[0].1.as_str(), &calls[0].2), ("private_say", &json!({"text": text})));
    assert_eq!((calls.len(), calls[1].1.as_str()), (2, "private_next"));
    calls[1].0
}

#[test]
fn what_is_written_in_the_private_chat_is_shown_there_and_nowhere_else() {
    let mut w = chat();
    assert!(w.shows("chat with small:4b on this PC") && !w.shows("It is starting"));
    let next = tell(&mut w, "my key is made-up");
    w.answer(json!({"id": next, "result": [{"kind": "text", "text": "It is "}]}));
    let (next, method, _) = w.only_call();
    assert_eq!(method, "private_next");
    w.answer(
        json!({"id": next, "result": [{"kind": "text", "text": "**kept**."}, {"kind": "did", "text": "Read a.txt"},
        {"kind": "end", "text": ""}]}),
    );
    assert!(w.calls().is_empty(), "its turn has ended");
    assert!(w.shows("❯ my key is made-up") && w.shows("It is kept.") && w.shows("Read a.txt"));
    w.press(KeyCode::Esc);
    assert!(!w.shows("made-up") && !w.shows("kept"));
    w.press(KeyCode::Up);
    assert_eq!(w.app.prompt.editor.text, "/private");
    w.press(KeyCode::Enter); // the conversation is still there
    assert!(w.shows("my key is made-up"));
}

#[test]
fn a_change_the_private_chat_wants_to_make_is_shown_and_waits_for_a_yes() {
    let ask = |id: u64| json!({"kind": "ask", "id": id, "title": "Change .env", "lines": ["- A=1", "+ A=2"], "warn": "Git takes it along."});
    for (key, yes) in [(KeyCode::Enter, true), (KeyCode::Char('2'), false), (KeyCode::Esc, false)] {
        let mut w = chat();
        let next = tell(&mut w, "A is 2");
        w.answer(json!({"id": next, "result": [ask(7)]}));
        assert_eq!(w.only_call().1, "private_next");
        assert!(w.shows("Change .env") && w.shows("- A=1") && w.shows("+ A=2") && w.shows("Git takes it along."));
        w.press(KeyCode::Enter); // pressed as it came up: it was not for this
        assert!(w.calls().is_empty() && w.shows("Change .env"));
        w.app.chat.look();
        w.press(key);
        let (_, method, params) = w.only_call();
        assert_eq!((method.as_str(), params), ("private_answer", json!({"asked": 7, "yes": yes})));
        assert!(!w.shows("+ A=2"));
    }
}

#[test]
fn what_is_still_being_typed_is_no_answer_to_a_change_that_comes_up() {
    let mut w = chat();
    let next = tell(&mut w, "A is 2");
    let ask = json!({"kind": "ask", "id": 7, "title": "Change .env", "lines": ["+ A=2"], "warn": ""});
    w.answer(json!({"id": next, "result": [ask]}));
    w.only_call();
    w.app.chat.ask.as_mut().unwrap().1.look(); // it has been there for a while
    for key in ['8', '0', '0', '1'] {
        w.app.chat.key(&KeyEvent::from(KeyCode::Char(key)));
        w.app.chat.key(&KeyEvent::from(KeyCode::Enter));
    }
    assert!(w.calls().is_empty() && w.shows("Change .env"));
    w.app.chat.look();
    w.press(KeyCode::Char('1'));
    assert_eq!(w.only_call().2, json!({"asked": 7, "yes": true}));
}

#[test]
fn a_model_that_answers_after_all_is_no_longer_said_to_be_missing() {
    let mut w = private(&[]);
    w.press(KeyCode::Tab);
    let (id, _, _) = w.only_call();
    w.answer(json!({"id": id, "error": {"code": 1, "message": "Ollama is not on this PC."}}));
    let next = tell(&mut w, "And now?");
    assert!(w.shows("Ollama is not on this PC."));
    w.answer(json!({"id": next, "result": [{"kind": "text", "text": "Hello."}]}));
    assert!(w.shows("Hello.") && !w.shows("Ollama is not on this PC."));
}

#[test]
fn esc_stops_the_private_chats_answer_and_the_next_one_closes_it() {
    let mut w = chat();
    let next = tell(&mut w, "go on");
    w.write("and");
    w.press(KeyCode::Enter); // not while it answers
    assert!(w.calls().is_empty() && w.shows("and") && w.shows("Working…"));
    w.press(KeyCode::Esc);
    assert_eq!(w.only_call().1, "private_stop");
    w.answer(json!({"id": next, "result": [{"kind": "end", "text": "Stopped."}]}));
    assert!(w.shows("Stopped.") && !w.shows("Working…") && w.calls().is_empty());
    w.press(KeyCode::Esc);
    assert!(w.calls().is_empty() && !w.shows("Private:"));
}

#[test]
fn a_message_the_private_chat_does_not_take_comes_back_and_a_missing_model_is_said() {
    let mut w = private(&[]);
    w.app.paste("made-up", false); // a key half written stays, and out of the chat
    w.press(KeyCode::Tab);
    let (id, _, _) = w.only_call();
    w.answer(json!({"id": id, "error": {"code": 1, "message": "Ollama is not on this PC."}}));
    assert!(w.shows("Ollama is not on this PC.") && !w.shows("made-up"));
    w.write("hello");
    w.press(KeyCode::Enter);
    let calls = w.calls();
    w.answer(json!({"id": calls[0].0, "error": {"code": 1, "message": "Not now."}}));
    assert!(w.shows("Not now.") && w.app.chat.editor.text == "hello");
    w.press(KeyCode::Enter);
    assert_eq!(w.only_call().1, "private_say", "one call waits already for what comes");
    w.press(KeyCode::Tab);
    assert!(w.shows("•••••••"));
}

#[test]
fn another_theme_colours_the_private_chat_anew_too() {
    let mut w = chat();
    let next = tell(&mut w, "hello");
    w.answer(json!({"id": next, "result": [{"kind": "end", "text": ""}]}));
    w.shows("hello"); // drawn once in the first colours
    let mut drawn = |anew: bool| {
        if anew {
            w.app.chat.painter.view.redo();
        } else {
            w.app.answer(Some(super::Asked::Saved("theme".into())), json!({"theme": "light"}));
        }
        let mut terminal = Terminal::new(TestBackend::new(80, 30)).unwrap();
        terminal.draw(|frame| w.app.draw(frame)).unwrap();
        terminal.backend().buffer().content().iter().map(|c| c.fg).collect::<Vec<_>>()
    };
    assert_eq!(drawn(false), drawn(true));
}

#[test]
fn clear_leaves_nothing_of_the_private_chat() {
    let mut w = chat();
    let next = tell(&mut w, "made-up");
    w.answer(json!({"id": next, "result": [{"kind": "end", "text": ""}]}));
    w.write("/clear");
    w.press(KeyCode::Enter);
    assert_eq!(w.only_call().1, "private_clear");
    assert!(!w.shows("made-up") && w.shows("small:4b"));
    w.app.key(KeyEvent::new(KeyCode::Char('z'), KeyModifiers::CONTROL));
    assert!(w.app.chat.editor.text.is_empty());
}

#[test]
fn a_question_of_the_agents_waits_while_the_private_chat_is_open() {
    let mut w = chat();
    w.approval("rm");
    w.look();
    assert!(w.shows("Your agent asks something") && !w.shows("Run rm?"));
    let next = tell(&mut w, "1");
    w.answer(json!({"id": next, "result": [{"kind": "end", "text": ""}]}));
    w.press(KeyCode::Esc);
    assert!(w.shows("Run rm?") && w.calls().is_empty());
}

/// An agent needs a key, and the user says that they paste it.
fn needed() -> Window {
    let mut w = Window::new();
    ask_for_key(&mut w);
    w
}

fn ask_for_key(w: &mut Window) {
    w.say(
        "ApprovalRequested",
        json!({"request_id": "tool:1", "kind": "key", "heading": "Your agent needs PAY_KEY", "input": {"name": "PAY_KEY"},
            "detail": "Change .env.local", "about": "An agent that reads this file sees the value.", "can_add_message": true,
            "options": [{"id": "once", "label": "Yes, I paste it now", "kind": "allow_once"}, {"id": "no", "label": "No", "kind": "deny"}]}),
    );
    assert!(w.shows("Your agent needs PAY_KEY") && w.shows("Change .env.local"));
    w.look();
    w.press(KeyCode::Enter);
    assert!(w.calls().is_empty() && w.shows("Private: PAY_KEY for your agent") && w.shows("Change .env.local"));
}

#[test]
fn a_key_an_agent_needs_is_pasted_unseen_and_goes_by_a_call_of_its_own() {
    let mut w = needed();
    w.app.paste("made-up\n", false);
    w.press(KeyCode::Tab); // no chat here
    assert!(w.shows("•••••••") && !w.shows("made-up"));
    w.press(KeyCode::Enter);
    let (id, method, params) = w.only_call();
    assert_eq!((method.as_str(), params), ("give_key", json!({"request_id": "tool:1", "text": "made-up\n"})));
    w.answer(json!({"id": id, "error": {"code": 1, "message": "It has a line break."}}));
    assert!(w.shows("It has a line break.") && w.shows("•••••••"));
    w.press(KeyCode::Enter);
    let (id, _, _) = w.only_call();
    w.answer(json!({"id": id, "result": "PAY_KEY is in .env.local."}));
    assert!(w.shows("PAY_KEY is in .env.local.") && !w.shows("Private:"));
    w.press(KeyCode::Up);
    assert!(w.app.prompt.editor.text.is_empty(), "nothing of it is in the history");
}

#[test]
fn esc_on_the_screen_for_a_key_an_agent_needs_refuses_it() {
    let mut w = needed();
    w.app.paste("made-up", false);
    w.press(KeyCode::Esc);
    let (_, method, params) = w.only_call();
    assert_eq!((method.as_str(), params), ("answer", json!({"request_id": "tool:1", "option_id": "no"})));
    assert!(!w.shows("Private:"));
}

#[test]
fn the_screen_for_a_key_closes_when_the_agent_does_not_wait_and_stays_while_the_key_is_on_its_way() {
    let mut w = needed();
    w.app.paste("made-up", false);
    w.say("ApprovalClosed", json!({"request_id": "tool:1", "resolution": "cancelled"}));
    assert!(!w.shows("Private:") && w.shows("does not wait for this key") && w.calls().is_empty());

    let mut w = needed();
    w.app.paste("made-up", false);
    w.press(KeyCode::Enter);
    let (id, _, _) = w.only_call();
    w.say("ApprovalClosed", json!({"request_id": "tool:1", "resolution": "cancelled"}));
    assert!(w.shows("Private: PAY_KEY"));
    w.answer(json!({"id": id, "error": {"code": 1, "message": "Nothing was written."}}));
    assert!(w.shows("Nothing was written.") && w.shows("•••••••"));
}

#[test]
fn a_late_answer_about_the_users_own_keys_does_not_reach_the_screen_for_an_agents() {
    let mut w = private(&["A"]);
    w.app.paste("B=made-up", false);
    w.press(KeyCode::Enter);
    let (late, _, _) = w.only_call();
    w.press(KeyCode::Esc);
    ask_for_key(&mut w);
    w.app.paste("made-up", false);
    w.press(KeyCode::Enter);
    let (id, _, _) = w.only_call();
    w.answer(json!({"id": late, "result": {"names": ["A", "B"], "note": "B is kept."}}));
    assert!(!w.shows("Your keys:") && w.app.dialog.is_some());
    w.press(KeyCode::Esc); // closed while its key is on the way, and another screen opened
    w.calls();
    w.app.private("");
    w.calls();
    w.answer(json!({"id": id, "result": "PAY_KEY is in .env.local."}));
    assert!(w.shows("PAY_KEY is in .env.local.") && w.shows("Private: keys for your"));
}

#[test]
fn of_a_key_an_agent_needs_only_its_own_name_shows() {
    for (pasted, shows, hides) in
        [("abc_token=made-up", "•", "abc_token"), ("pay_key=made-up", "pay_key=•", "made-up"), ("A=1\nB=2", "•", "A=")]
    {
        let mut w = needed();
        w.app.paste(pasted, false);
        assert!(w.shows(shows) && !w.shows(hides), "{pasted}");
    }
}
