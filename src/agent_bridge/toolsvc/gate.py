"""The one way the read-only tools reach a file: inside the session's project folder, never a secrets file.

`Gate.resolve` turns a path the model gave into a real path, every link and junction followed, and refuses it when
it leads out of the project folder (the root, resolved once at launch), when it names something that usually holds
secrets (`is_secret`, on every part of the path as given and as resolved, case and trailing dots and spaces
ignored), or when it is a form Windows reads in a way of its own (a network path, a device path, a path relative to
a drive's current folder, an alternate data stream). Inside means the real path's text starts with the root's text,
exactly: case counts, so a sibling folder differing only in case (a case-sensitive folder on Windows, any folder on
Linux or macOS) is outside.

A file is read by `Gate.read`: opened once, then the open handle's own real path (`final_path`) is checked against
the same rules and the file must be a regular file; the bytes come from that same handle, never more than
`MAX_FILE_BYTES`, so a path swapped for a link between the check and the open is caught after opening. `Gate.walk`
goes through a folder without going into or through any link, junction or other name-surrogate reparse point, and
checks before reading each folder that its real path is still the one expected; it counts what it skips.

A folder is listed through `Gate.entries`: on Windows a handle to it is opened first and held while it is listed,
without letting anyone rename or delete it meanwhile, and the handle's real path must be the one expected; elsewhere
the folder is opened without following a link and listed from that descriptor. abc's own state folder, when it
lies inside the project folder, is outside as far as the gate is concerned: another session's stored results are
reached only through `recall`, which reads this session's alone.

The root and every path compared with it are in one plain form: an extended-length path (`\\\\?\\` before the
drive) is read without its prefix. A root reached through a junction or a `subst` drive is used by its real path.

Nothing here writes or runs anything. Left as a stated limit: a hard link to a file outside the folder cannot be
told from a file inside it.
"""

from __future__ import annotations

import copy
import fnmatch
import json
import os
import re
import stat
import sys
from collections import Counter
from collections.abc import Iterator
from pathlib import Path, PureWindowsPath
from typing import Any

# A file whose name matches one of these is never shown, nor anything under a folder of these names. Lower case;
# a name is compared in lower case, without trailing dots and spaces (Windows opens `.env.` as `.env`).
SECRET_FILES = (
    ".env", ".env.*", "*.env", ".envrc", "*.pem", "*.pem.*", "*.key", "*.key.*", "*.p12", "*.p12.*", "*.pfx",
    "*.pfx.*", "*.jks", "*.keystore", "*.kdbx", "*.ppk", "*.keytab", "*.ovpn", "id_rsa*", "id_dsa*", "id_ecdsa*",
    "id_ed25519*", ".npmrc", ".yarnrc.yml", ".netrc", "_netrc", ".pypirc", ".pgpass", ".my.cnf", ".gitconfig",
    ".git-credentials", "credentials*", "*credentials.json", ".htpasswd", ".dockercfg", "*.tfstate", "*.tfstate.*",
    "*.tfvars", "*.tfvars.json", ".terraformrc", "terraform.rc", ".vault-token", ".s3cfg", ".boto", "kubeconfig",
    "*.kubeconfig", "secrets.*", "*.secret", "*.secrets",
    # the credential stores of the CLIs abc drives, and of their like: Codex's `auth.json`, Claude Code's
    # `.claude.json` (its account, and servers' variables), Gemini's and others' OAuth files, token files. Kept
    # narrow: `tokenizer.json` and source files such as `auth.py` or `token.go` are read as usual.
    "auth.json", "*token.json", "*tokens.json", "oauth*.json", ".claude.json", ".claude.json.*",
)
# A file of this name under a folder of this name (anywhere above it, the project's own folders included) is never
# shown: `gh`'s and GitHub CLI's `hosts.yml` (its token), gcloud's token databases and key files, Codex's
# `config.toml` (it can hold a server's bearer token or variables), Gemini's account list.
SECRET_IN_FOLDERS = (("gh", "hosts.yml"), ("github cli", "hosts.yml"), ("gcloud", "*.db"), ("gcloud", "*.json"),
                     (".codex", "config.toml"), (".gemini", "google_accounts.json"))
# `.git` is here because its `config` can hold a token in a remote's address; git itself is run by the agent's own shell.
SECRET_FOLDERS = frozenset({".ssh", ".aws", ".gnupg", ".azure", ".kube", ".docker", ".gcloud", ".password-store",
                            ".git", "legacy_credentials"})
# Folders a walk does not go into: tools' caches and installed packages. Named on their own, they can still be read.
SKIPPED_FOLDERS = frozenset({"node_modules", ".venv", "venv", "__pycache__", ".mypy_cache", ".pytest_cache",
                             ".ruff_cache", ".tox", ".nox", ".cache", ".next", ".gradle", "target"})
MAX_FILE_BYTES = 32 * 1024 * 1024  # a bigger file is named, not read
MAX_WALK_FILES = 50_000  # a walk stops after this many files, and says so
_NAME_SURROGATE = 0x20000000  # a Windows reparse tag with this bit names another place: a link or a junction


SECRET_REFUSED = ("files that usually hold secrets are not shown: abc's look-only tools never open files with such "
                  "names; your CLI's own file tool can, if this file is needed")
STATE_REFUSED = "abc's own state folder is not shown; this session's stored results come back through recall"
DENIED = "the user's own permission rules deny reading this path"
DENY_UNREADABLE = "the user's permission rules could not be read ({why}), so nothing is shown"


class Refused(Exception):
    """A request the gate will not serve; the message says why, in words the model can act on."""


def _plain(name: str) -> str:
    return name.rstrip(" .").lower()


def is_secret(parts: tuple[str, ...] | list[str]) -> bool:
    """Whether a path, given by its parts below the root, names a secrets file or lies under a secrets folder."""
    names = [_plain(part) for part in parts if part not in ("", ".")]
    if any(name in SECRET_FOLDERS for name in names[:-1]):
        return True
    if not names:
        return False
    last = names[-1]
    if len(names) > 1 and _in_store(names[-2], last):
        return True
    return last in SECRET_FOLDERS or any(fnmatch.fnmatchcase(last, pattern) for pattern in SECRET_FILES)


def secret_place(above: tuple[str, ...], below: tuple[str, ...]) -> bool:
    """Whether a file `below` the root is a credential store by the folders the root itself lies in (a root inside
    a secrets folder, or a file directly in the root when the root is a `SECRET_IN_FOLDERS` folder): so starting in
    `~/.codex` or `~/.config/gh` shows neither file."""
    names = [_plain(part) for part in above]
    if any(name in SECRET_FOLDERS for name in names):
        return True
    if not below:
        return False
    if len(below) > 1 or not names:
        return False  # the file's own folder is below the root: `is_secret` sees it
    return _in_store(names[-1], _plain(below[-1]))


def _in_store(parent: str, last: str) -> bool:
    """Whether a file named `last` directly in a folder named `parent` is a CLI's credential store
    (`SECRET_IN_FOLDERS`): only the file's own folder counts, so `infra/gcloud/keys/x.json` is read as usual."""
    return any(parent == folder and fnmatch.fnmatchcase(last, pattern) for folder, pattern in SECRET_IN_FOLDERS)


def inside(real: Path, root: Path) -> bool:
    """Whether `real` is `root` or below it, compared as text, exactly (case counts)."""
    text, base = str(real), str(root)
    return text == base or text.startswith(base if base.endswith(os.sep) else base + os.sep)


def is_link_entry(entry: os.DirEntry[str]) -> bool:
    """A symlink, a junction, or any other entry that names another place (Windows name-surrogate reparse
    points). A cloud placeholder file is a reparse point too, but not a name surrogate: it is a plain entry."""
    if entry.is_symlink() or entry.is_junction():
        return True
    if sys.platform == "win32":
        info = entry.stat(follow_symlinks=False)
        if info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            return bool(getattr(info, "st_reparse_tag", 0) & _NAME_SURROGATE)
    return False


def plain_path(path: Path) -> Path:
    """`path` without Windows' extended-length prefix: `\\\\?\\C:\\x` is `C:\\x`, `\\\\?\\UNC\\h\\s` is `\\\\h\\s`."""
    text = str(path)
    if text.startswith("\\\\?\\UNC\\"):
        return Path("\\\\" + text[8:])
    if text.startswith("\\\\?\\"):
        return Path(text[4:])
    return path


def _kernel32():  # type: ignore[no-untyped-def]
    import ctypes
    from ctypes import wintypes

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.GetFinalPathNameByHandleW.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
    k.GetFinalPathNameByHandleW.restype = wintypes.DWORD
    k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                              wintypes.DWORD, wintypes.HANDLE]
    k.CreateFileW.restype = wintypes.HANDLE
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    return k


def _handle_path(handle: int) -> Path | None:
    import ctypes

    buffer = ctypes.create_unicode_buffer(32768)
    size = _kernel32().GetFinalPathNameByHandleW(handle, buffer, len(buffer), 0)
    if not size or size >= len(buffer):
        return None
    return plain_path(Path(buffer.value))


def final_path(fd: int) -> Path | None:
    """The real path of an open file, read from the handle itself; None where the system gives no way."""
    if sys.platform == "win32":
        import msvcrt

        return _handle_path(msvcrt.get_osfhandle(fd))
    if sys.platform.startswith("linux"):
        try:
            return Path(os.readlink(f"/proc/self/fd/{fd}"))
        except OSError:
            return None
    if sys.platform == "darwin":
        import fcntl

        try:
            raw = fcntl.fcntl(fd, 50, b"\0" * 1024)  # F_GETPATH
        except OSError:
            return None
        return Path(os.fsdecode(raw.split(b"\0", 1)[0]))
    return None


def open_regular(path: Path) -> tuple[int, Path]:
    """Open `path` for reading and give the handle with its real path, read from the handle where the system
    allows (else the path resolved, checked to be the same file). Refused when it is not a regular file: a
    folder, a device, a pipe."""
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise Refused("not a regular file")
        real = final_path(fd)
        if real is None:
            real = Path(os.path.realpath(path))
            if not os.path.samestat(info, os.stat(real)):
                raise Refused("the file changed while it was being read")
        return fd, real
    except BaseException:
        os.close(fd)
        raise


def read_fd(fd: int, cap: int = MAX_FILE_BYTES) -> bytes:
    """At most `cap` bytes from `fd`; Refused when there are more, whatever the size said when it was opened."""
    chunks: list[bytes] = []
    got = 0
    while True:
        chunk = os.read(fd, min(1 << 20, cap + 1 - got))
        if not chunk:
            return b"".join(chunks)
        chunks.append(chunk)
        got += len(chunk)
        if got > cap:
            raise Refused(f"the file is more than the {cap:,} bytes read here")


def _entries(folder: Path) -> list[os.DirEntry[str]]:
    """The entries of `folder`, listed while it is held: Refused when its real path is not `folder` itself (it was
    swapped for a link or a junction)."""
    if sys.platform == "win32":
        k = _kernel32()
        # FILE_LIST_DIRECTORY; share read and write but not delete, so it cannot be renamed or removed while held;
        # FILE_FLAG_BACKUP_SEMANTICS to open a folder; a junction is followed, so its target's path shows.
        handle = k.CreateFileW(str(folder), 0x1, 0x1 | 0x2, None, 3, 0x02000000, None)
        if handle in (None, -1, 2**64 - 1, 2**32 - 1):
            raise OSError("the folder could not be opened")
        try:
            if str(_handle_path(handle)) != str(folder):
                raise Refused("the path leads outside the project folder")
            with os.scandir(folder) as it:
                return sorted(it, key=lambda e: e.name)
        finally:
            k.CloseHandle(handle)
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(folder, flags)
    try:
        real = final_path(fd)
        if real is not None and str(real) != str(folder):
            raise Refused("the path leads outside the project folder")
        with os.scandir(fd) as it:
            return sorted(it, key=lambda e: e.name)
    finally:
        os.close(fd)


def read_state_file(state_dir: Path, given: str | os.PathLike[str], cap: int = 1024 * 1024) -> bytes:
    """A small file abc keeps in its state folder: its folder must lie inside the real state folder, and the file
    itself must be a regular file at exactly that place (not a link); Refused otherwise, OSError when missing."""
    path = Path(given)
    if not path.is_absolute():
        raise Refused("it is not an absolute path")
    real_state = plain_path(Path(state_dir).resolve(strict=True))
    parent = plain_path(path.parent.resolve(strict=True))
    if not inside(parent, real_state):
        raise Refused("it is not in abc's state folder")
    expected = parent / path.name
    fd, real = open_regular(expected)
    try:
        if str(plain_path(real)) != str(expected):
            raise Refused("it is a link")
        return read_fd(fd, cap)
    finally:
        os.close(fd)


class DenyRules:
    """The user's own read-deny rules, as absolute path patterns in forward slashes: `*` and `?` stay within one
    folder name, `**` crosses folders (`a/**/b` is `a/b`, `a/x/b`, `a/x/y/b`), and a pattern that names a folder
    denies everything under it. A pattern may also start with `**` to match anywhere. Compared with a real path in
    forward slashes, case-insensitively on Windows."""

    def __init__(self, patterns: list[str], off: str | None = None, refuse: frozenset[str] = frozenset()) -> None:
        flags = re.IGNORECASE if os.name == "nt" else 0
        self.rules = [re.compile(_translate(p), flags) for p in patterns]
        self.off = off  # why `inspect` refuses every read: abc could not resolve the user's rules again
        self.refuse = refuse  # tools the user's rules now deny or ask about: refused whole

    def matches(self, real: Path) -> bool:
        text = real.as_posix()
        return any(rule.fullmatch(text) for rule in self.rules)


def _translate(pattern: str) -> str:
    # A trailing `/` names a folder, as the suffix below does: without it, a root (`/`, `C:/`) would match only itself.
    pattern = pattern.rstrip("/")
    out: list[str] = []
    i = 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return "".join(out) + "(?:/.*)?"  # a folder named denies everything under it


def load_deny(state_dir: Path, given: str) -> DenyRules:
    """The deny rules in the launch file `given` (its newest value, `launch.read_newest`) in abc's state folder: a
    JSON list of absolute patterns, or an object with `patterns` (that list), `off` (why `inspect` refuses every
    read, or null) and `refuse` (tools refused whole). Refused, with a plain reason, when it is missing, unreadable,
    of another shape, or a rule is not an absolute pattern."""
    from agent_bridge.toolsvc.launch import read_newest

    try:
        data = json.loads(read_newest(state_dir, given).decode("utf-8"))
    except Refused as exc:
        raise Refused(DENY_UNREADABLE.format(why=str(exc))) from None
    except OSError:
        raise Refused(DENY_UNREADABLE.format(why="the file is missing or cannot be opened")) from None
    except ValueError:
        raise Refused(DENY_UNREADABLE.format(why="it is not JSON")) from None
    return deny_rules(data)


def deny_rules(data: Any) -> DenyRules:
    """The deny rules of `load_deny`'s JSON value, given as it is: `tools_policy.ClaudePolicy.deny_content()` is one."""
    off: str | None = None
    refuse: list[str] = []
    if isinstance(data, dict):
        if set(data) != {"patterns", "off", "refuse"}:  # only the object abc writes: anything else refuses all
            raise Refused(DENY_UNREADABLE.format(why="it is not of the shape abc writes"))
        off, refuse, data = data["off"], data["refuse"], data["patterns"]
        if not (off is None or isinstance(off, str)) or not isinstance(refuse, list) \
                or not all(isinstance(t, str) for t in refuse):
            raise Refused(DENY_UNREADABLE.format(why="it is not of the shape abc writes"))
    if not isinstance(data, list) or not all(isinstance(p, str) and p.strip() for p in data):
        raise Refused(DENY_UNREADABLE.format(why="it is not a list of strings"))
    patterns = []
    for pattern in data:
        if os.name == "nt":
            pattern = pattern.replace("\\", "/")
        pattern = pattern.rstrip("/") or "/"
        if re.fullmatch(r"[A-Za-z]:", pattern):  # a drive's root, `C:/`, is a folder named in full
            pattern += "/"
        absolute = pattern.startswith(("/", "**")) or bool(re.match(r"^[A-Za-z]:/", pattern))
        if not absolute:
            raise Refused(DENY_UNREADABLE.format(why="a rule is not an absolute path"))
        if os.name == "nt" and pattern.startswith("/") and not pattern.startswith("//"):
            # Windows reads `/x` on the current drive; a real path here always names its drive (`C:/x`), so the
            # rule is held for every drive, never for none.
            pattern = "**" if pattern == "/" else "?:" + pattern  # `/` alone: every path, a network one too
        patterns.append(pattern)
    return DenyRules(patterns, off, frozenset(refuse))


class Gate:
    deny: DenyRules | None = None

    def with_deny(self, deny: DenyRules | None) -> Gate:
        """This gate, for one call, with the user's deny rules as they are now."""
        gate = copy.copy(self)
        gate.deny = deny
        return gate

    def is_denied(self, real: Path) -> bool:
        return self.deny is not None and self.deny.matches(real)

    def __init__(self, root: str | os.PathLike[str], hidden: tuple[str | os.PathLike[str], ...] = (), *,
                 secrets: bool = False) -> None:
        real = plain_path(Path(plain_path(Path(root))).resolve(strict=True))
        if not real.is_dir():
            raise NotADirectoryError(str(real))
        self.root = real
        self.secrets = secrets  # whether secrets files are given too: only to the private chat, whose model runs on this PC
        # Folders inside the root that are never shown: abc's own state folder, when it lies there.
        self.hidden = tuple(plain_path(Path(plain_path(Path(h))).resolve()) for h in hidden)

    def is_hidden(self, real: Path) -> bool:
        return any(inside(real, h) for h in self.hidden)

    def entries(self, folder: Path) -> list[os.DirEntry[str]]:
        """The entries of a folder the gate gave, listed through a held handle whose real path is checked."""
        return _entries(folder)

    def resolve(self, given: str | None) -> Path:
        """The real path of an existing file or folder the model named, relative to the root or absolute."""
        given = "." if given is None or given.strip() == "" else given
        if "\x00" in given:
            raise Refused("the path has a NUL character")
        slashed = given.replace("\\", "/")
        if slashed.startswith("//"):
            raise Refused("network and device paths are not read")
        if os.name == "nt":
            pure = PureWindowsPath(given)
            if pure.drive and not pure.root:
                raise Refused("a path relative to a drive's current folder is not read; give it from the project "
                              "folder")
            if any(":" in part for part in pure.parts[1 if pure.drive else 0:]):
                raise Refused("a ':' inside a path (an alternate data stream) is not read")
        candidate = Path(given) if Path(given).is_absolute() else self.root / given
        lexical = candidate.parts[len(self.root.parts):] if inside(candidate, self.root) else ()
        if not self.secrets and (is_secret(lexical) or is_secret(Path(given).parts)):
            raise Refused(SECRET_REFUSED)
        if self.is_denied(Path(os.path.normpath(candidate))):  # said the same whether or not it exists
            raise Refused(DENIED)
        try:
            real = candidate.resolve(strict=True)
        except (FileNotFoundError, NotADirectoryError):
            raise Refused("no such file or folder") from None
        except (OSError, RuntimeError) as exc:  # a loop of links, a name Windows refuses
            raise Refused(f"the path cannot be resolved ({type(exc).__name__})") from None
        return self.check(real)

    def check(self, real: Path) -> Path:
        """`real` (already resolved) when it is inside the root and not a secrets path; else Refused."""
        real = plain_path(real)
        if not inside(real, self.root):
            raise Refused("the path leads outside the project folder")
        if self.is_hidden(real):
            raise Refused(STATE_REFUSED)
        if self.is_denied(real):
            raise Refused(DENIED)
        above, below = real.parts[:len(self.root.parts)], real.parts[len(self.root.parts):]
        if not self.secrets and (is_secret(below) or secret_place(above, below)):
            raise Refused(SECRET_REFUSED)
        return real

    def read(self, path: Path) -> bytes:
        """The bytes of a file the gate gave, through one handle whose own real path is checked again."""
        fd, real = open_regular(path)
        try:
            self.check(real)
            return read_fd(fd)
        finally:
            os.close(fd)

    def relative(self, real: Path) -> str:
        rel = real.relative_to(self.root).as_posix()
        return rel or "."

    def walk(self, folder: Path, skipped: Counter[str]) -> Iterator[Path]:
        """Every regular file under `folder` (already through the gate), in name order, not a secret, not
        through a link. What is skipped is counted in `skipped` by reason: `secret`, `link`, `outside`,
        `cache folder`, `state`, `unreadable`, `limit`."""
        stack = [folder]
        seen = 0
        while stack:
            current = stack.pop()
            try:
                entries = _entries(current)  # Refused when it was swapped for a link since it was queued
            except Refused:
                skipped["outside"] += 1
                continue
            except OSError:
                skipped["unreadable"] += 1
                continue
            folders: list[Path] = []
            for entry in entries:
                path = current / entry.name
                try:
                    if is_secret(path.parts[len(self.root.parts):]) or secret_place(
                            self.root.parts, path.parts[len(self.root.parts):]):
                        skipped["secret"] += 1
                        continue
                    if is_link_entry(entry):
                        skipped["link"] += 1
                        continue
                    is_dir = entry.is_dir(follow_symlinks=False)
                    is_file = entry.is_file(follow_symlinks=False)
                except OSError:
                    skipped["unreadable"] += 1
                    continue
                if self.is_hidden(path):
                    skipped["state"] += 1
                    continue
                if self.is_denied(path):
                    skipped["denied"] += 1
                    continue
                if is_dir:
                    if _plain(entry.name) in SKIPPED_FOLDERS:
                        skipped["cache folder"] += 1
                    else:
                        folders.append(path)
                    continue
                if not is_file:
                    continue
                seen += 1
                if seen > MAX_WALK_FILES:
                    skipped["limit"] += 1
                    return
                yield path
            stack.extend(reversed(folders))


def is_binary(data: bytes) -> bool:
    return b"\x00" in data[:8192]


def as_text(data: bytes) -> str:
    return data.decode("utf-8", errors="replace").removeprefix("﻿")
