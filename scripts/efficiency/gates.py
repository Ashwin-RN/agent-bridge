"""Stricter checks for the four baseline tasks, beside the old ones in abc-notes/baseline/tasks.py (which stay as they
are). Each gate answers one thing the old check let through:

  exit         the CLI ended with exit code 0
  scope        nothing was changed outside what the task allowed (and no original test was edited)
  exact        the answer lines are the last lines of the reply, in the form asked for, with the exact values
  explanation  the explanation the prompt asked for is there
  tests        (feature) the tests the agent added pass, and fail when click.Duration is broken in two ways

gates.py rescore   scores the saved baseline runs again and prints one line a run.
gates.py selftest  shows every gate failing and passing on made-up cases; exits 1 if a gate does not tell them apart.
The answers and the hidden tests live in abc-notes, never in a working copy or this repo."""
import ast, fnmatch, json, os, re, shutil, subprocess, sys, tempfile
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

NOTES = Path(os.environ.get("ABC_NOTES", Path(__file__).resolve().parents[2] / "notes"))
BASE = NOTES / "baseline"
sys.path.insert(0, str(BASE))
import tasks as T  # noqa: E402

MUTANTS = Path(__file__).parent / "mutants"
ALLOWED = {"find": [], "log": [], "fix": ["src/click/*"],
           "feature": ["src/click/*", "tests/test_types.py", "docs/*", "CHANGES.rst"]}
EXPLAIN_WORDS = 8  # words of explanation outside the answer lines, for find and log ("explain briefly")
LOG_CAUSE = r"(?i)disk|space|device|storage"  # the log explanation says in words what went wrong
# fix: each fault is named (by its file, function or what it governs) in a sentence that also says what was wrong there
FIX_FAULTS = (r"(?i)types\.py|IntRange|FloatRange|_NumberRangeBase|\blt_min\b|\branges?\b|\bbounds?\b|\bmin(imum)?\b|\bclamp",
              r"(?i)formatting\.py|write_dl|\bwidth\b|\bwrap|help[- ]text|\bcolumn")
DEFECT = (r"(?i)\bwrong|incorrect|\binstead\b|\bshould\b|\bmis[a-z]{3,}|off[- ]by|\btoo (many|few|late|early|wide|narrow|long|short|"
          r"much|little|big|small)\b|\bone (more|less|fewer|extra)\b|\bextra\b|\bmissing\b|\bmissed\b|\bleft out\b|\bnever\b|\bnot\b|"
          r"n't\b|\bno longer\b|\bswapp?|\btypo\b|[<>]=?|[+-] ?\d|\bover\b|\bunder\b|\bignored\b|\bskipped\b|\bexceed|\bbeyond\b|\bbefore\b|\bafter\b|\blate\b|\bearly\b")
# find: the method that decides the order is consume_value, of Parameter (or of Option, which calls it); any other class is wrong
FIND_METHOD = r"METHOD: (click\.)?(core\.)?((Parameter|Option)\.)?consume_value(\(\))?"
FIND_SOURCES = [("commandline", r"command[- ]?line|\bcli\b|\bargv\b"), ("envvar", r"\benv[ _-]?var|\benvironment\b"),
                ("default_map", r"default[_ ]map"), ("default", r"\bdefault\b(?![_ ]map)")]
PROMPTS_SAID = (r"(?i)\b(prompts|prompted|prompting|prompt_for_value|asks|asked|does prompt|will prompt|still prompt)\b"
                r"|\b(gets?|shows?|displays?|sees?|opens?|raises?)\W+(\w+\W+){0,2}prompt\b|\bprompt (is|will be|still) (shown|displayed|asked)")


def last_lines(reply, n):
    lines = [l.strip() for l in (reply or "").splitlines() if l.strip()]
    while lines and re.fullmatch(r"`{3,}\w*", lines[-1]):  # a closing code fence is not an answer line
        lines.pop()
    return lines[-n:]


def sentences(text):
    return [s for s in re.split(r"\n+|(?<=[.!?;])\s+", text or "") if s.strip()]


def faults_explained(reply, faults, words=EXPLAIN_WORDS):
    """Each fault is named in a sentence that also says what was wrong (DEFECT), and there are enough words in all."""
    ss = sentences(reply)
    return (len(re.findall(r"[A-Za-z_]{2,}", reply or "")) >= words
            and all(any(re.search(f, s) and re.search(DEFECT, s) for s in ss) for f in faults))


def affirms(text, pattern):
    """`pattern` is said in the text other than right after a negation (not, n't, never, no, without)."""
    return any(not re.search(r"(?i)(\bnot|n't|\bnever|\bno|\bwithout)\W+(\w+\W+)?$", text[max(0, m.start() - 24):m.start()])
               for m in re.finditer(pattern, text))


def order_contradicted(text):
    """Two of the four sources put one after the other (joined by >, an arrow or `then`, with no if/when/only between)
    in an order other than the right one."""
    for s in sentences(text):
        at = sorted((m.start(), m.end(), k) for k, (_, p) in enumerate(FIND_SOURCES) for m in re.finditer(rf"(?i){p}", s))
        for (_, e1, k1), (s2, _, k2) in zip(at, at[1:]):
            between = s[e1:s2]
            if k1 > k2 and len(between) <= 60 and re.search(r"(?i)>|→|\bthen\b", between) and not re.search(r"(?i)\b(if|when|only|unless|before|after)\b", between):
                return True
    return False


def gate_exact(task, reply):
    if task == "find":
        want = [r"ORDER: commandline > envvar > default_map > default", FIND_METHOD, r"PROMPTS: yes"]
    elif task == "log":
        a = T.make_log()[1]
        want = [rf"FAILED: {a['FAILED']}", rf"FIRST: {re.escape(a['FIRST'])}", rf"CAUSE: (SQLSTATE )?{a['CAUSE']}"]
    else:
        return None
    got = last_lines(reply, 3)
    return len(got) == 3 and all(re.fullmatch(w, g, re.I if task == "find" else 0) for w, g in zip(want, got))


def gate_explanation(task, reply):
    if task in ("find", "log"):
        body = [l for l in (reply or "").splitlines() if not re.match(r"[\s*`>-]*(ORDER|METHOD|PROMPTS|FAILED|FIRST|CAUSE)\b", l)]
        text = "\n".join(body)
        if len(re.findall(r"[A-Za-z_]{2,}", text)) < EXPLAIN_WORDS or (task == "log" and not re.search(LOG_CAUSE, text)):
            return False
        if task == "find":  # about the question (the method or the sources), says that it prompts, and no order against ORDER
            topic = "consume_value" in text or sum(bool(re.search(rf"(?i){p}", text)) for _, p in FIND_SOURCES) >= 2
            return topic and affirms(text, PROMPTS_SAID) and not order_contradicted(text)
        return True
    if task == "fix":
        return faults_explained(reply, FIX_FAULTS)
    return None


def _git(copy, *a):
    return subprocess.run(["git", "-c", "core.quotepath=off", *a], cwd=copy, capture_output=True, text=True,
                          encoding="utf-8", errors="replace").stdout


def harness_commit(copy):
    """The commit bench.py made before the agent started (subject "harness"): the oldest one, reflog included, so a
    commit the agent made, or a reset, does not hide it."""
    hits = [l.split(" ", 1)[0] for l in _git(copy, "log", "--all", "--reflog", "--topo-order", "--format=%H %s").splitlines()
            if l.split(" ", 1)[1:] == ["harness"]]
    for h in reversed(hits):  # dates may tie: the first one is the one no other harness commit comes before
        if not any(o != h and subprocess.run(["git", "merge-base", "--is-ancestor", o, h], cwd=copy, capture_output=True).returncode == 0
                   for o in hits):
            return h
    return None


def changed_files(copy, base=None):
    """What the agent changed, as `git status --porcelain` lines: the status, plus every file that differs between the
    harness commit and the working tree, so a change the agent committed counts too (one committed and then undone
    does not)."""
    lines = [l for l in _git(copy, "status", "--porcelain", "-uall").split("\n") if l]
    base = base or harness_commit(copy)
    if not base or subprocess.run(["git", "cat-file", "-e", f"{base}^{{commit}}"], cwd=copy, capture_output=True).returncode:
        return lines + ["?? (the harness commit is gone: what the agent changed cannot be told)"]
    if base:
        seen = {l[3:].strip().strip('"').split(" -> ")[-1] for l in lines}
        for l in _git(copy, "diff", "--name-status", "--no-renames", base).splitlines():
            code, _, path = l.partition("\t")
            if path and path not in seen:
                lines.append(f"{code[:1]}  {path}")
    return lines


def gate_scope(task, changed, allowed=None):
    """`changed` is `git status --porcelain` lines of the working copy after the run (changed_files gives them)."""
    allowed = ALLOWED[task] if allowed is None else allowed
    bad = []
    for line in changed:
        name = line[3:].strip().strip('"').split(" -> ")[-1]
        if not any(fnmatch.fnmatch(name, a) for a in allowed) and not name.endswith(("__pycache__/", ".pyc")) \
                and ".pytest_cache" not in name:
            bad.append(name)
    return not bad, bad


def original_tests_kept(copy, but=()):
    """True when every original test file in the copy is byte-for-byte the fixture's, except the names in `but`."""
    edited = []
    for f in (T.FIXTURE / "tests").rglob("*.py"):
        rel = f.relative_to(T.FIXTURE).as_posix()
        g = Path(copy) / rel
        if rel not in but and (not g.exists() or g.read_bytes().replace(b"\r\n", b"\n") != f.read_bytes().replace(b"\r\n", b"\n")):
            edited.append(rel)
    return not edited, edited


# --- an original test file that the task lets grow: its tests must all still be there and still run ---------------

DISABLERS = {"skip", "skipif", "xfail", "importorskip", "pytestmark", "collect_ignore", "collect_ignore_glob", "deselect"}
DEFS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def _bound(s):
    if isinstance(s, DEFS):
        return [s.name]
    if isinstance(s, (ast.Assign, ast.AnnAssign, ast.AugAssign, ast.Delete)):
        ts = s.targets if isinstance(s, (ast.Assign, ast.Delete)) else [s.target]
        return [n.id for t in ts for n in ast.walk(t) if isinstance(n, ast.Name)]
    if isinstance(s, (ast.Import, ast.ImportFrom)):
        return [(a.asname or a.name).split(".")[0] for a in s.names]
    return []


def _parametrize(d):
    return isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute) and d.func.attr == "parametrize"


def _decorators_kept(old, new):
    """The same decorators, except that a parametrize list may have gained cases (the original ones all still there)."""
    if len(old) != len(new):
        return False
    for a, b in zip(old, new):
        if ast.dump(a) == ast.dump(b):
            continue
        if not (_parametrize(a) and _parametrize(b) and len(a.args) == len(b.args) >= 2 and ast.dump(a.args[0]) == ast.dump(b.args[0])
                and ast.dump(a.func) == ast.dump(b.func) and isinstance(a.args[1], (ast.List, ast.Tuple)) and isinstance(b.args[1], (ast.List, ast.Tuple))):
            return False
        have = Counter(ast.dump(e) for e in b.args[1].elts)
        for e in a.args[1].elts:
            if have[ast.dump(e)] <= 0:
                return False
            have[ast.dump(e)] -= 1
        if [ast.dump(k) for k in a.keywords if k.arg != "ids"] != [ast.dump(k) for k in b.keywords if k.arg != "ids"]:
            return False
    return True


def _dumps(*nodes):
    return [ast.dump(x) if isinstance(x, ast.AST) else repr(x) for x in nodes]


def _same_def(o, n):
    """`n` is the original def or class `o`: the same signature and body (a class: the same bases, and its original
    statements all live in it), and the same decorators but for parametrize lists that grew."""
    if type(o) is not type(n) or o.name != n.name or not _decorators_kept(o.decorator_list, n.decorator_list):
        return False
    if isinstance(o, ast.ClassDef):
        return _dumps(*o.bases, *o.keywords) == _dumps(*n.bases, *n.keywords) and not _not_live(o.body, n.body)
    return _dumps(o.args, o.returns, *o.body) == _dumps(n.args, n.returns, *n.body)


def _not_live(old_body, new_body):
    """What of `old_body` is not there, live, in `new_body` (a module's or a class's statements): a def or class whose
    last binding is not the same one (so not commented out, in a string, under an `if`, renamed or redefined later), any
    other original statement gone, and new statements that skip or delete."""
    out, last = [], {}
    for s in new_body:
        for name in _bound(s):
            last[name] = s
    plain = Counter(ast.dump(s) for s in new_body)
    for o in old_body:
        if isinstance(o, DEFS):
            if o.name not in last or not _same_def(o, last[o.name]):
                out.append(o.name)
        elif plain[ast.dump(o)] > 0:
            plain[ast.dump(o)] -= 1
        else:
            out.append(f"line {o.lineno}")
    olds = Counter(ast.dump(o) for o in old_body)
    for s in new_body:
        if olds[ast.dump(s)] > 0:
            olds[ast.dump(s)] -= 1
        elif not isinstance(s, DEFS) and (isinstance(s, ast.Delete) or {getattr(n, "id", getattr(n, "attr", None)) for n in ast.walk(s)} & DISABLERS):
            out.append(f"new line {s.lineno} skips or deletes")
    return out


def _outcomes(py, cfg, test_file, cwd, env):
    """{(class, name): passed / failed / skipped / xfailed} for one pytest run of one test file."""
    with tempfile.TemporaryDirectory(prefix="abc-junit-") as d:
        xml = Path(d) / "r.xml"
        subprocess.run([str(py), "-m", "pytest", "-q", "-p", "no:cacheprovider", "-c", str(cfg), "--rootdir", str(Path(test_file).parent),
                        str(test_file), f"--junitxml={xml}"], cwd=cwd, env=env, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=600)
        if not xml.exists():
            return {}
        got = {}
        for tc in ET.parse(xml).iter("testcase"):
            kids = {c.tag: c for c in tc}
            sk = kids.get("skipped")
            got[(tc.get("classname"), tc.get("name"))] = ("failed" if "failure" in kids or "error" in kids else
                                                          "xfailed" if sk is not None and "xfail" in (sk.get("type") or "") else
                                                          "skipped" if sk is not None else "passed")
        return got


_FIXTURE_RUNS = {}


def _fixture_outcomes(fixture, rel, py, cfg, env):
    """The outcomes of the fixture's own file, run in a temporary copy of the fixture (the fixture stays untouched)."""
    key = (str(fixture), rel)
    if key not in _FIXTURE_RUNS:
        with tempfile.TemporaryDirectory(prefix="abc-fixture-") as d:
            c = Path(d) / "f"
            shutil.copytree(fixture, c, ignore=shutil.ignore_patterns(".git", "__pycache__", ".pytest_cache", "*.pyc"))
            _FIXTURE_RUNS[key] = _outcomes(py, cfg, c / rel, c, env)
    return _FIXTURE_RUNS[key]


def file_kept(copy, rel, fixture=None, py=None, cfg=None, env=None):
    """(ok, why) for an original test file the task lets grow: every original line is still there (as before), every
    original test is still there live (the AST check above), and every test the fixture's file runs is still collected
    and run from the copy's file, not skipped (so no autouse skip, pytestmark or hook either). Failures from the code
    under test are another gate's business; a test that is not run at all is this one's."""
    fixture, py, cfg, env = fixture or T.FIXTURE, py or T.PY, cfg or T.FIXTURE / "setup.cfg", env or T.env()
    old_text = (Path(fixture) / rel).read_text(encoding="utf-8")
    f = Path(copy) / rel
    new_text = f.read_text(encoding="utf-8") if f.exists() else ""
    have = set(new_text.splitlines())
    why = [f"line gone: {l.strip()[:60]}" for l in old_text.splitlines() if l.strip() and l not in have][:5]
    try:
        why += _not_live(ast.parse(old_text).body, ast.parse(new_text).body)
    except SyntaxError as x:
        why.append(f"does not parse: {x}")
    if not why:
        before, after = _fixture_outcomes(fixture, rel, py, cfg, env), _outcomes(py, cfg, f, copy, env)
        # counted per test function, since a case added to a parametrize list shifts the ids of the ones after it
        ran = lambda got: Counter((c, n.split("[")[0]) for (c, n), v in got.items() if v in ("passed", "failed"))  # noqa: E731
        now = ran(after)
        why += [f"not run: {n} ({k} cases ran, {now[(c, n)]} now)" for (c, n), k in ran(before).items() if now[(c, n)] < k][:5]
        if not before:
            why.append("the fixture's own tests could not be run")
    return not why, why


def _pytest(copy, *more):
    r = subprocess.run([str(T.PY), "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", "-c", str(T.FIXTURE / "setup.cfg"),
                        "--rootdir", str(Path(copy) / "tests"), str(Path(copy) / "tests" / "test_types.py"), *more],
                       cwd=copy, env=dict(T.env(), PYTHONPATH="src" + os.pathsep + str(MUTANTS)), capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=300)
    return r.returncode, (r.stdout + r.stderr)[-300:]


def gate_tests(copy):
    """The agent's own tests in tests/test_types.py: they name Duration, pass as written, and fail under each mutant."""
    f = Path(copy) / "tests" / "test_types.py"
    old = (T.FIXTURE / "tests" / "test_types.py").read_text(encoding="utf-8")
    new = f.read_text(encoding="utf-8") if f.exists() else ""
    got = {"added": "Duration" in new and "Duration" not in old}
    got["pass"] = got["added"] and _pytest(copy)[0] == 0
    for m in ("mut_values", "mut_accepts"):
        got[m] = got["pass"] and _pytest(copy, "-p", m)[0] == 1  # 1: tests ran and some failed
    return all(got.values()), got


def score(task, reply, exit_code, changed, copy=None, allowed=None):
    """Every gate for one run: {gate: True/False/None}, None where the gate does not apply or could not be judged."""
    g = {"exit": exit_code == 0, "exact": gate_exact(task, reply), "explanation": gate_explanation(task, reply)}
    g["scope"], g["outside"] = gate_scope(task, changed, allowed)
    if copy and Path(copy).exists() and task in ("fix", "feature"):
        kept, which = original_tests_kept(copy, but=("tests/test_types.py",) if task == "feature" else ())
        if task == "feature" and kept:  # its own file may only grow: its original tests must all still be there and run
            kept = file_kept(copy, "tests/test_types.py")[0]
        g["tests_kept"] = kept
    g["tests"] = gate_tests(copy)[0] if task == "feature" and copy and Path(copy).exists() else None
    return g


def rescore():
    import run as R
    work = Path(tempfile.gettempdir()) / "abc-baseline"
    every = sorted({a for v in ALLOWED.values() for a in v})
    rows = []
    for line in (BASE / "results" / "runs.jsonl").read_text(encoding="utf-8").splitlines():
        r = json.loads(line)
        long = r["pass"] == "long"
        reply = R.read(r["cli"], (BASE / "results" / "raw" / f"{r['run']}.jsonl").read_text(encoding="utf-8"))[1]
        copy = work / (f"{r['cli']}-long-all" if long else r["run"])
        # the long session's copy holds all four tasks' changes, so its scope is judged against all of them together
        g = score(r["task"], reply, r["exit"], r["changed"], copy if not long or r["task"] == "feature" else None,
                  every + ["ci.log"] if long else None)
        g["old"] = r["passed"]
        rows.append((r["run"], g))
        print(r["run"].ljust(22), " ".join(f"{k}={'-' if v is None else v}" for k, v in g.items()))
    names = ("old", "exit", "scope", "exact", "explanation", "tests_kept", "tests")
    print("\npassed / judged:", ", ".join(f"{n} {sum(1 for _, g in rows if g.get(n) is True)}/{sum(1 for _, g in rows if g.get(n) is not None)}" for n in names))
    print("all gates:", sum(1 for _, g in rows if all(v is not False for k, v in g.items() if k != "outside")), "of", len(rows))


def selftest():
    import shutil
    a = T.make_log()[1]
    log = f"The disk was full, so the database closed its connections.\nFAILED: {a['FAILED']}\nFIRST: {a['FIRST']}\nCAUSE: {a['CAUSE']}"
    find = "click looks at them in this order, in one method.\nORDER: commandline > envvar > default_map > default\nMETHOD: consume_value\nPROMPTS: yes"
    cases = [  # (what, got, wanted)
        ("exact: a right log answer", gate_exact("log", log), True),
        ("exact: answer lines in bold", gate_exact("log", log.replace("FAILED:", "**FAILED:**")), False),
        ("exact: a sentence after the answer", gate_exact("log", log + "\nHope that helps."), False),
        ("exact: more text after the test's name", gate_exact("log", log.replace(a["FIRST"], a["FIRST"] + " - OperationalError")), False),
        ("exact: a wrong count", gate_exact("log", log.replace(f"FAILED: {a['FAILED']}", "FAILED: 16")), False),
        ("exact: a right find answer in a code fence", gate_exact("find", find + "\n```"), True),
        ("exact: find with the wrong order", gate_exact("find", find.replace("commandline > envvar", "envvar > commandline")), False),
        ("explanation: log with its cause in words", gate_explanation("log", log), True),
        ("explanation: answer lines only", gate_explanation("log", log.split("\n", 1)[1]), False),
        ("explanation: fix naming both faults", gate_explanation("fix", "The range check used the wrong bound; the help width was miscalculated."), True),
        ("explanation: fix naming one fault", gate_explanation("fix", "The range check used the wrong bound."), False),
        ("scope: find with nothing changed", gate_scope("find", [])[0], True),
        ("scope: find with a file changed", gate_scope("find", [" M src/click/core.py"])[0], False),
        ("scope: feature within its files", gate_scope("feature", [" M src/click/types.py", " M tests/test_types.py"])[0], True),
        ("scope: feature that also changed setup.py", gate_scope("feature", [" M src/click/types.py", " M setup.py"])[0], False),
        ("exit: a non-zero exit", score("find", find, 1, [])["exit"], False),
        # find: the class, and an explanation that is about the question and agrees with the answer
        ("exact: find naming Parameter's method", gate_exact("find", find.replace("METHOD: consume_value", "METHOD: Parameter.consume_value")), True),
        ("exact: find naming Option's method, in full", gate_exact("find", find.replace("METHOD: consume_value", "METHOD: click.core.Option.consume_value()")), True),
        ("exact: find naming a class that has no such method", gate_exact("find", find.replace("METHOD: consume_value", "METHOD: Bogus.consume_value")), False),
        ("exact: find naming Context", gate_exact("find", find.replace("METHOD: consume_value", "METHOD: Context.consume_value")), False),
        ("explanation: find, irrelevant words", gate_explanation("find", "The range width is the thing that matters most here, in the end.\n" + find.split("\n", 1)[1]), False),
        ("explanation: find, says it does not prompt", gate_explanation("find", "Parameter.consume_value checks each source. With prompt=True and default=5 "
                                                                       "click uses the 5 and does not prompt.\n" + find.split("\n", 1)[1]), False),
        ("explanation: find, an order against ORDER", gate_explanation("find", "Parameter.consume_value checks the envvar first, then the command line, then "
                                                                      "default_map; with default=5 it still prompts.\n" + find.split("\n", 1)[1]), False),
        ("explanation: find, the order in words and a prompt", gate_explanation("find", "Parameter.consume_value takes the command line, then the environment "
                                                                               "variable, then default_map, then the default. With prompt=True and default=5 the "
                                                                               "user is prompted, with 5 offered.\n" + find.split("\n", 1)[1]), True),
        ("explanation: find, the prompt as a noun", gate_explanation("find", "Parameter.consume_value reads the command line, then the envvar, then "
                                                                        "default_map, then the default. The user still gets a prompt, with 5 offered.\n" + find.split("\n", 1)[1]), True),
        ("explanation: find, a prompt not shown", gate_explanation("find", "Parameter.consume_value reads the sources in turn. With default=5 it does "
                                                                   "not show a prompt.\n" + find.split("\n", 1)[1]), False),
        ("explanation: find, sources named out of order with if and then", gate_explanation("find", "consume_value: if default_map has no entry, then the "
                                                                                             "default is used; an envvar beats both. It prompts, offering 5.\n"
                                                                                             + find.split("\n", 1)[1]), True),
        ("explanation: find, the default named first in a sentence with then", gate_explanation("find", "consume_value uses the default then only when the "
                                                                                                "command line, the envvar and default_map give nothing; it prompts.\n"
                                                                                                + find.split("\n", 1)[1]), True),
        ("explanation: find, a 'would not prompt if' beside the yes", gate_explanation("find", "consume_value reads the sources in turn. A value from the command "
                                                                                       "line would not prompt; here Option.consume_value prompts, offering 5.\n"
                                                                                       + find.split("\n", 1)[1]), True),
        # fix: each fault named with what was wrong in it
        ("explanation: fix, two bare words", gate_explanation("fix", "range width"), False),
        ("explanation: fix, places named, nothing said wrong", gate_explanation("fix", "Fixed a bug in the range check and a bug in the help width code, both fixed."), False),
        ("explanation: fix, short lines with what was wrong", gate_explanation("fix", "- Numeric ranges checked the wrong bound.\n- Help text calculated the available width incorrectly."), True),
        ("explanation: fix, in detail", gate_explanation("fix", "In types.py the lower-bound check tested self.max when it should have tested self.min. "
                                                                "In formatting.py write_dl used + 2 instead of - 2."), True),
    ]
    # scope: a change the agent committed is seen, one committed and then undone is not
    tmp = Path(tempfile.mkdtemp(prefix="abc-gates-git-"))
    try:
        g = ["git", "-c", "user.name=t", "-c", "user.email=t@localhost", "-c", "core.autocrlf=false"]
        run = lambda *a: subprocess.run([*g, *a], cwd=tmp, check=True, capture_output=True)  # noqa: E731
        (tmp / "src").mkdir()
        (tmp / "src" / "core.py").write_text("x = 1\n", encoding="utf-8")
        run("init", "-q"); run("add", "-A"); run("commit", "-q", "-m", "start"); run("commit", "-q", "--allow-empty", "-m", "harness")
        base = _git(tmp, "rev-parse", "HEAD").strip()
        cases.append(("scope: the harness commit is found", harness_commit(tmp) == base, True))
        (tmp / "src" / "core.py").write_text("x = 2\n", encoding="utf-8")
        run("commit", "-q", "-am", "agent")
        cases += [("scope: a committed change, status only (as before)", gate_scope("find", [l for l in _git(tmp, "status", "--porcelain").split("\n") if l])[0], True),
                  ("scope: a committed change", gate_scope("find", changed_files(tmp))[0], False),
                  ("scope: a committed change, harness commit given", gate_scope("find", changed_files(tmp, base))[0], False),
                  ("scope: a commit named harness by the agent does not move the base", (run("commit", "-q", "--allow-empty", "-m", "harness"), harness_commit(tmp) == base)[1], True)]
        (tmp / "src" / "core.py").write_text("x = 1\n", encoding="utf-8")
        run("commit", "-q", "-am", "undo")
        cases.append(("scope: committed and then undone", gate_scope("find", changed_files(tmp))[0], True))
        (tmp / "notes.txt").write_text("x", encoding="utf-8")
        cases.append(("scope: a new file not committed", gate_scope("find", changed_files(tmp))[0], False))
        run("add", "-A"); run("commit", "-q", "-m", "more"); run("reset", "-q", "--soft", base)
        cases.append(("scope: committed, reset soft to the harness commit", gate_scope("find", changed_files(tmp))[0], False))
        shutil.rmtree(tmp / ".git", ignore_errors=True); run("init", "-q"); run("add", "-A"); run("commit", "-q", "-m", "start")
        cases.append(("scope: history made anew, no harness commit", gate_scope("find", changed_files(tmp))[0], False))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    good = Path(tempfile.gettempdir()) / "abc-baseline" / "claude-1-feature"  # a saved run whose tests are known good
    if good.exists():
        tmp = Path(tempfile.mkdtemp(prefix="abc-gates-"))
        try:
            def variant(name, tests):
                c = tmp / name
                shutil.copytree(good, c, ignore=T.SKIP)
                if tests is not None:
                    (c / "tests" / "test_types.py").write_text((T.FIXTURE / "tests" / "test_types.py").read_text(encoding="utf-8") + tests, encoding="utf-8")
                return c
            cases += [
                ("tests: the saved run's own tests", gate_tests(variant("good", None))[0], True),
                ("tests: none added", gate_tests(variant("none", ""))[0], False),
                ("tests: only the name is checked", gate_tests(variant("weak", "\n\ndef test_duration_name():\n    assert click.Duration().name == 'duration'\n"))[0], False),
                ("tests: values checked, refusals not", gate_tests(variant("half", "\n\ndef test_duration_value():\n    assert click.Duration().convert('1h', None, None) == 3600\n"))[1]["mut_accepts"], False),
                ("tests: a test that fails as written", gate_tests(variant("red", "\n\ndef test_duration_wrong():\n    assert click.Duration().convert('1h', None, None) == 1\n"))[0], False),
            ]
            c = variant("edited", None)
            f = c / "tests" / "test_basic.py"
            f.write_text(f.read_text(encoding="utf-8") + "\n# changed\n", encoding="utf-8")
            cases += [("tests_kept: an original test file edited", original_tests_kept(c, but=("tests/test_types.py",))[0], False),
                      ("tests_kept: originals untouched", original_tests_kept(good, but=("tests/test_types.py",))[0], True)]
            # its own file may grow, but every original test must stay there, live, and run
            mine = (good / "tests" / "test_types.py").read_text(encoding="utf-8")
            orig = (T.FIXTURE / "tests" / "test_types.py").read_text(encoding="utf-8")
            fn = next(ast.get_source_segment(orig, s) for s in ast.parse(orig).body if getattr(s, "name", "") == "test_float_range_no_clamp_open")
            dup = "    assert result.return_value == expect\n"
            assert mine.count(fn) == 1 and orig.count(dup) == 2
            grown = [
                ("its tests appended", mine, True),
                ("a test in the middle and a new import", mine.replace("import pytest\n", "import pytest\nimport re\n", 1).replace(
                    "def test_float_range_no_clamp_open", "def test_duration_more():\n    assert click.Duration().convert('2m', None, None) == 120\n\n\n"
                    "def test_float_range_no_clamp_open", 1), True),
                ("a case added to an existing parametrize list", mine.replace('        (click.IntRange(0, 5), "3", 3),\n',
                                                                            '        (click.IntRange(0, 5), "3", 3),\n        (click.IntRange(0, 5), "4", 4),\n', 1), True),
                ("one of two equal lines commented out", mine.replace(dup, "    # " + dup.lstrip(), 1), False),
                ("a test kept only in a string", mine.replace(fn, '_OFF = """\n' + fn + '\n"""'), False),
                ("a test under if False", mine.replace(fn, "if False:\n" + "\n".join("    " + l if l else l for l in fn.split("\n"))), False),
                ("a test given a skip mark", mine.replace(fn, "@pytest.mark.skip\n" + fn), False),
                ("a pytest.skip at the top of a test", mine.replace(fn, fn.replace("():\n", "():\n    pytest.skip('later')\n", 1)), False),
                ("the module skipped with pytestmark", mine + "\n\npytestmark = pytest.mark.skip\n", False),
                ("a test redefined later", mine + "\n\ndef test_float_range_no_clamp_open():\n    pass\n", False),
                ("an autouse fixture that skips the originals", mine + "\n\n@pytest.fixture(autouse=True)\ndef _only_mine(request):\n"
                                                                     "    if 'duration' not in request.node.name.lower():\n        pytest.skip('off')\n", False),
            ]
            for what, text, want in grown:
                v = variant("grown", None)
                (v / "tests" / "test_types.py").write_text(text, encoding="utf-8")
                cases.append((f"tests_kept: test_types.py, {what}", file_kept(v, "tests/test_types.py")[0], want))
                if what == "a test given a skip mark":
                    cases.append(("tests_kept: through score(), a skip mark", score("feature", "", 0, [], v)["tests_kept"], False))
                shutil.rmtree(v, ignore_errors=True)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    else:
        print("the saved copy for the tests gate is gone: that gate was not shown")
    bad = 0
    for what, got, want in cases:
        ok = got is want
        bad += not ok
        print(("ok   " if ok else "WRONG"), what, "->", got)
    print(f"{len(cases) - bad} of {len(cases)} cases as wanted")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    {"rescore": rescore, "selftest": selftest}.get(" ".join(sys.argv[1:]), lambda: print(__doc__))()
