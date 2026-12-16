//! Writes THIRD-PARTY.md, the licences of all that is built into abc's window. Run it after a change of dependencies:
//! `cargo run --example notices > THIRD-PARTY.md`

use serde_json::Value;
use std::collections::{BTreeMap, BTreeSet};
use std::path::Path;
use std::process::Command;

fn cargo(args: &[&str]) -> String {
    let out = Command::new(env!("CARGO")).args(args).output().expect("cargo runs");
    assert!(out.status.success(), "{}", String::from_utf8_lossy(&out.stderr));
    String::from_utf8(out.stdout).expect("cargo writes UTF-8")
}

fn main() {
    // what goes into the program: no build or test tools
    let tree = cargo(&["tree", "-e", "normal", "--target", "all", "--prefix", "none", "--format", "{p}"]);
    let used: BTreeSet<String> =
        tree.lines().filter_map(|l| l.split_once(" v")).map(|(name, rest)| key(name, rest)).collect();
    let all: Value = serde_json::from_str(&cargo(&["metadata", "--format-version", "1"])).expect("cargo's JSON");
    let mut texts: BTreeMap<String, Vec<String>> = BTreeMap::new(); // a licence's text and those under it
    for package in all["packages"].as_array().expect("packages") {
        let field = |name: &str| package[name].as_str().unwrap_or_default().to_string();
        if package["source"].is_null() || !used.contains(&key(&field("name"), &field("version"))) {
            continue;
        }
        let manifest = field("manifest_path");
        let folder = Path::new(&manifest).parent().expect("a manifest is in a folder");
        let title = format!("{} {} ({})", field("name"), field("version"), field("license"));
        let mut found = false;
        for file in folder.read_dir().expect("the package's folder").flatten() {
            let name = file.file_name().to_string_lossy().to_uppercase();
            if ["LICENSE", "LICENCE", "COPYING", "NOTICE", "UNLICENSE"].iter().any(|word| name.starts_with(word))
                && let Ok(text) = std::fs::read_to_string(file.path())
            {
                let text = text.replace("\r\n", "\n").trim().to_string();
                texts.entry(text).or_default().push(title.clone());
                found = true;
            }
        }
        if !found {
            texts
                .entry(format!("No licence file in the package; see {}", field("repository")))
                .or_default()
                .push(title);
        }
    }
    println!("# What abc's window is built with\n");
    println!("Written by `cargo run --example notices`; not to be edited by hand.");
    for (text, names) in texts {
        println!("\n## {}\n\n```text\n{text}\n```", names.join(", "));
    }
    println!("\n# The grammars that colour code\n\n{}", two_face::acknowledgement::listing().to_md());
}

/// A package by its name and version; `cargo tree` adds words after the version.
fn key(name: &str, version: &str) -> String {
    format!("{name} {}", version.split_whitespace().next().unwrap_or_default())
}
