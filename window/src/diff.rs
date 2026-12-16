//! The lines an edit changed, from whatever the agent gave: a unified diff, or the old and the new text.

use serde_json::Value;
use similar::{ChangeTag, TextDiff};
use std::ops::Range;

#[derive(Debug, Clone, PartialEq)]
pub struct Line {
    pub sign: char,
    pub number: Option<u32>,
    pub text: String,
}

/// The lines of a unified diff, numbered from its hunk headers; None when there is no hunk in it.
pub fn unified(text: &str) -> Option<Vec<Line>> {
    let mut out = None;
    let (mut old, mut new) = (Range::default(), Range::default()); // the lines the hunk still has, by their numbers
    for raw in text.lines() {
        if let Some(ranges) = hunk(raw).filter(|_| old.is_empty() && new.is_empty()) {
            (old, new) = ranges;
            out.get_or_insert_with(Vec::new);
            continue;
        }
        let Some(lines) = out.as_mut() else { continue };
        if old.is_empty() && new.is_empty() {
            continue; // between two hunks: another file's header
        }
        let sign = raw.chars().next().unwrap_or(' ');
        let number = match sign {
            '-' => old.next(),
            '+' => new.next(),
            ' ' => old.next().and(new.next()),
            _ => continue, // "\ No newline at end of file"
        };
        lines.push(Line { sign, number, text: raw.get(1..).unwrap_or_default().into() });
    }
    out
}

/// The lines of the old and the new text a hunk covers, from its header: `@@ -12,3 +14,4 @@`.
fn hunk(line: &str) -> Option<(Range<u32>, Range<u32>)> {
    let (old, rest) = line.strip_prefix("@@ -")?.split_once(" +")?;
    let range = |s: &str| {
        let (first, count) = s.split_once(',').unwrap_or((s, "1"));
        let first: u32 = first.parse().ok()?;
        Some(first..first + count.parse::<u32>().ok()?)
    };
    Some((range(old)?, range(rest.split_once(" @@")?.0)?))
}

/// `text` is what came with the edit: a diff, or the listing of the changed lines with their numbers.
pub fn of_edit(input: &Value, text: &str) -> Option<Vec<Line>> {
    let word = |v: &Value, key: &str| v.get(key).and_then(Value::as_str).map(String::from);
    if let Some(lines) = unified(text).or_else(|| unified(input.as_str()?)) {
        return Some(lines);
    }
    if let Some(lines) = ["diff", "patch", "unified_diff"].iter().find_map(|k| unified(&word(input, k)?)) {
        return Some(lines);
    }
    let edits = input.get("edits").and_then(Value::as_array).map(Vec::as_slice).unwrap_or_default();
    let pairs: Vec<_> = std::iter::once(input)
        .chain(edits)
        .filter_map(|e| Some((word(e, "old_string")?, word(e, "new_string")?)))
        .collect();
    if pairs.is_empty() {
        let lines = word(input, "content")?;
        let lines = lines.lines().zip(1..).map(|(l, n)| Line { sign: '+', number: Some(n), text: l.into() });
        return Some(lines.collect());
    }
    Some(pairs.iter().flat_map(|(old, new)| between(old, new, place_of(text, new))).collect())
}

/// The changed lines of two snippets, numbered from where the snippet starts in the file, when that is known.
fn between(old: &str, new: &str, start: Option<u32>) -> Vec<Line> {
    let diff = TextDiff::from_lines(old, new);
    let line = |c: similar::Change<&str>| {
        let (sign, at) = match c.tag() {
            ChangeTag::Delete => ('-', c.old_index()),
            ChangeTag::Insert => ('+', c.new_index()),
            ChangeTag::Equal => (' ', c.new_index()),
        };
        let number = start.zip(at).map(|(s, at)| s + at as u32);
        Line { sign, number, text: c.value().trim_end_matches(['\n', '\r']).into() }
    };
    diff.iter_all_changes().map(line).collect()
}

/// The line the new text starts at, from a numbered listing (`   12\tcode`) of the file after the edit.
fn place_of(listing: &str, new: &str) -> Option<u32> {
    let first = new.lines().next().filter(|l| !l.trim().is_empty())?.trim_end();
    listing.lines().find_map(|raw| {
        let (number, code) = raw.split_once(['\t', '→'])?;
        (code.trim_end() == first).then(|| number.trim().parse().ok())?
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn shown(lines: &[Line]) -> Vec<String> {
        lines
            .iter()
            .map(|l| format!("{}{}{}", l.number.map_or("?".into(), |n| n.to_string()), l.sign, l.text))
            .collect()
    }

    #[test]
    fn a_unified_diff_is_numbered_from_its_hunks() {
        let text = "--- a\n+++ b\n@@ -3,3 +3,3 @@\n x\n--- old\n+new\n y\n--- c\n+++ d\n@@ -20 +20,2 @@ fn\n z\n+w\n";
        assert_eq!(shown(&unified(text).unwrap()), ["3 x", "4--- old", "4+new", "5 y", "20 z", "21+w"]);
        assert_eq!(unified("no diff here"), None);
    }

    #[test]
    fn an_edit_given_as_two_texts_is_numbered_from_the_listing_that_came_with_it() {
        let input = json!({"old_string": "a\nb\nc", "new_string": "a\nB\nc"});
        let listing = "   41\ta\n   42\tB\n   43\tc";
        assert_eq!(shown(&of_edit(&input, listing).unwrap()), ["41 a", "42-b", "42+B", "43 c"]);
        assert_eq!(shown(&of_edit(&input, "").unwrap()), ["? a", "?-b", "?+B", "? c"]);
        assert_eq!(shown(&of_edit(&json!({"content": "x\ny"}), "").unwrap()), ["1+x", "2+y"]);
    }
}
