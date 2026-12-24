"""What abc says on Discord: without diffs and keys, and in pieces a message can hold."""

from __future__ import annotations

import os
import re
from collections.abc import Iterable

from agent_bridge.nesting import credential_env_names

MOST = 1850  # of the 2,000 characters a message takes: room for the mention, a closed code block and an answer
PARTS = 3  # messages one text may take; a longer one is its beginning, and all of it attached
KEY = "[key left out]"
DIFF = "[a diff, left out]"

_FENCE = re.compile(r"(?P<before>[\s>]*)(?P<mark>`{3,}|~{3,})\s*(?P<kind>[\w+-]{0,20})(?P<rest>.*)")
_DIFF_LINE = re.compile(r"[\s>]*(?:diff --git |@@ -\d|--- a/|\+\+\+ b/)")
_IN_DIFF = re.compile(r"[-+ @\\]|diff --git |index |(?:new|deleted) file |old mode |new mode |similarity |rename |Binary ")
_KEYS = re.compile(r"""
    -----BEGIN\ [A-Z ]*PRIVATE\ KEY-----.*?(?:-----END\ [A-Z ]*PRIVATE\ KEY-----|\Z)
  | \b(?:sk-|nvapi-|glpat-|xox[a-z]-|gh[a-z]_|github_pat_|hf_)[\w-]{16,}
  | \bAKIA[0-9A-Z]{16}\b | \bAIza[\w-]{30,}
  | \beyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]{8,}
  | \b[\w-]{23,28}\.[\w-]{6}\.[\w-]{27,}
  | (?<=Bearer\ )[\w.~+/=-]{16,}
""", re.VERBOSE | re.DOTALL)
_LOWER = re.compile(r"""(\b[\w-]*(?:(?:api|access|private|secret)[_-]?key|secret|token|passwd|password)["']?\s*[=:]\s*["']?)
                        [^\s"',;]{8,}""", re.VERBOSE | re.IGNORECASE)
_ADDRESS = re.compile(r"(://[^\s/:@]*:)[^\s/@]+(?=@)")  # the password in one
_NAMED = re.compile(r"\b([A-Z][A-Z0-9_]*(?:KEY|TOKEN|SECRET|PASSWORD)[\"']?\s*[=:]\s*[\"']?)[^\s\"']{8,}")


def fit(text: str, secrets: Iterable[str] = ()) -> str:
    """`text` as it may go out: no block that is a diff, no key. `secrets` go too, and the value of every variable that
    is named like a credential."""
    lines: list[str] = []
    block: list[str] | None = None  # the code block being read, and its first line
    begun: re.Match[str] | None = None
    diff = False  # in one that stands outside a block
    for line in text.split("\n"):
        fence = _fence(line, begun)
        if block is None and fence:
            block, begun = [line], fence
        elif block is not None:
            block.append(line)
            if fence:
                lines += _kept(block, begun)
                block = begun = None
        elif _DIFF_LINE.match(line) or diff and (not line.strip() or _IN_DIFF.match(line)):
            lines += [] if diff else [DIFF]
            diff = True
            continue
        else:
            lines.append(line)
        diff = False
    lines += _kept(block, begun) if block else []
    said = "\n".join(lines)
    held = [*secrets, *(os.environ[name].strip() for name in credential_env_names(os.environ))]
    for value in sorted({v for v in held if len(v) >= 8}, key=len, reverse=True):
        said = said.replace(value, KEY)
    said = _KEYS.sub(KEY, said)
    for named in (_NAMED, _LOWER, _ADDRESS):
        said = named.sub(rf"\1{KEY}", said)
    return said


def _fence(line: str, begun: re.Match[str] | None) -> re.Match[str] | None:
    """`line`, when it opens a code block, or closes the one that `begun` opened. One that stands further in does not:
    in a diff of Markdown it is a line of the diff."""
    found = _FENCE.match(line)
    if found is None or begun is None:
        return found if found is not None and "`" not in found["rest"] else None
    closes = found["mark"].startswith(begun["mark"]) and not (found["kind"] + found["rest"]).strip()
    return found if closes and len(found["before"]) <= len(begun["before"]) else None


def _kept(block: list[str], begun: re.Match[str] | None) -> list[str]:
    kind = begun["kind"].lower() if begun else ""
    return [DIFF] if kind in ("diff", "patch") or any(_DIFF_LINE.match(line) for line in block[1:]) else block


def size(text: str) -> int:
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def parts(text: str, most: int = MOST) -> list[str]:
    """`text` in pieces of at most `most` characters, cut between lines where it can be; a code block cut in two is
    closed in the one and opened again in the next."""
    out: list[str] = []
    now = fence = ""
    begun: re.Match[str] | None = None
    for line in text.strip("\n").split("\n"):
        while True:
            closing = "\n```" if fence else ""
            joined = f"{now}\n{line}" if now else line
            if size(joined) + size(closing) + 4 <= most:
                now = joined
                break
            if now and now != fence:
                out.append(now + closing)
                now = fence
                continue
            room = most - size(now) - 8  # one line longer than a message
            cut = room
            while size(line[:cut]) > room:
                cut -= max(1, (size(line[:cut]) - room) // 2)
            out.append((f"{now}\n" if now else "") + line[:cut] + closing)
            now, line = fence, line[cut:]
        if found := _fence(line, begun):
            begun = None if begun else found
            fence = f"```{found['kind']}" if begun else ""
    if now.strip() and now != fence:
        out.append(now + ("\n```" if fence else ""))
    return out
