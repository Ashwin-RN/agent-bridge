"""What the model of the private chat may do (`chat/private_chat/does.py`): on real files and, on Windows, in the real
encrypted store and a registry key of the test's own."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from agent_bridge.chat.private_chat import does
from agent_bridge.chat.private_chat.does import Change, Does, Not
from agent_bridge.chat.private_chat.here import overview
from agent_bridge.chat.tools import private

KEY = "sk_made_up_51Mz9QpLkV0aXr7TnBd2HsYw8JcEf"
windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows' store and registry")


@pytest.fixture
def it(tmp_path: Path) -> Does:
    (tmp_path / "shop").mkdir()
    (tmp_path / "state").mkdir()
    return Does(str(tmp_path / "shop"), tmp_path / "state", said=[f"Here is the key: {KEY}\nput it in .env"])


def change(it: Does, tool: str, **given: str) -> Change:
    got = it(tool, given)
    assert isinstance(got, Change)
    return got


def test_a_value_goes_into_its_own_line_and_all_else_in_the_file_stays_as_it_was(it: Does) -> None:
    env = Path(it.root, ".env")
    env.write_bytes(b'# shop\r\nexport API_KEY="old\r\nin two lines"\r\nDEBUG=true\r\n\r\nMY_API_KEY=other')
    asked = change(it, "put_in_env", path=".env", name="API_KEY", value=KEY)
    assert env.read_bytes().startswith(b"# shop\r\nexport API_KEY=\"old")  # nothing before the yes
    asked.make()
    assert env.read_bytes() == f"# shop\r\nexport API_KEY={KEY}\r\nDEBUG=true\r\n\r\nMY_API_KEY=other".encode()
    change(it, "put_in_env", path=".env", name="NEW_ONE", value=KEY).make()
    assert env.read_bytes().endswith(f"MY_API_KEY=other\r\nNEW_ONE={KEY}\r\n".encode())


@pytest.mark.parametrize("value", ["two words", "a#b # c", "p$HOME x", "it's", 'say "it"', "back\\slash\\n", "-----BEGIN\nab=cd\n-----END", "ünï=="])
def test_a_value_of_any_letters_reads_back_from_the_env_file_as_it_was(it: Does, value: str) -> None:
    it.said.append(f"<{value}>")
    change(it, "put_in_env", path=".env", name="ODD", value=value).make()
    change(it, "put_in_env", path=".env", name="AFTER", value="x").make()
    assert private.parsed(Path(it.root, ".env").read_text(encoding="utf-8")) == {"ODD": value, "AFTER": "x"}


@pytest.mark.parametrize("value", ["p$HOME'x", "it's \\n", "a\n$b", "C:\\my data\\", "\\\\server\\share", "'\""])
def test_a_value_that_programs_would_read_in_different_ways_is_not_written(it: Does, value: str) -> None:
    it.said.append(f"<{value}>")
    with pytest.raises(Not, match="different ways"):
        it("put_in_env", {"path": ".env", "name": "ODD", "value": value})


@pytest.mark.parametrize("dir_", ["DIR='C:\\data\\'", 'DIR="C:\\\\data\\\\"', "DIR='it' # a 'note'", "DIR=it's"])
def test_a_value_with_odd_quotes_ends_where_it_ends(it: Does, dir_: str) -> None:
    env = Path(it.root, ".env")
    rest = "\nNAME=old\nOTHER=\"x\"\nLAST='1'\n"
    env.write_text(dir_ + rest, encoding="utf-8", newline="")
    change(it, "put_in_env", path=".env", name="NAME", value="new").make()
    assert env.read_text(encoding="utf-8") == dir_ + rest.replace("old", "new")
    change(it, "put_in_env", path=".env", name="DIR", value="D:/new").make()
    assert env.read_text(encoding="utf-8") == "DIR=D:/new" + dir_[8:] * ("#" in dir_) + rest.replace("old", "new")


def test_a_value_whose_quote_is_not_closed_is_left_to_the_owner(it: Does) -> None:
    env = Path(it.root, ".env")
    env.write_text("A='open\nB='x'\n", encoding="utf-8")
    with pytest.raises(Not, match="not closed|goes on"):
        it("put_in_env", {"path": ".env", "name": "A", "value": "1"})
    change(it, "put_in_env", path=".env", name="B", value="2").make()
    assert env.read_text(encoding="utf-8") == "A='open\nB=2\n"


@pytest.mark.parametrize("empty", ["", '""', "''", " # paste it here", " "])
def test_a_place_left_empty_for_a_key_is_filled_and_its_note_stays(it: Does, empty: str) -> None:
    env = Path(it.root, ".env")
    env.write_text(f"  export API_KEY={empty}\nB=2\n", encoding="utf-8")
    asked = change(it, "put_in_env", path=".env", name="API_KEY", value=KEY)
    assert asked.lines[0] == "- API_KEY="
    asked.make()
    assert env.read_text(encoding="utf-8") == f"  export API_KEY={KEY}{empty if '#' in empty else ''}\nB=2\n"


def test_the_ends_of_the_other_lines_and_the_sign_at_the_files_start_stay(it: Does) -> None:
    env, ini = Path(it.root, ".env"), Path(it.root, "app.ini")
    env.write_bytes(b"\xef\xbb\xbfA=1\r\nB=2\nC=3\r\n")
    change(it, "put_in_env", path=".env", name="A", value="5").make()
    change(it, "put_in_env", path=".env", name="B", value="6").make()
    change(it, "put_in_env", path=".env", name="D", value="7").make()
    assert env.read_bytes() == b"\xef\xbb\xbfA=5\r\nB=6\nC=3\r\nD=7\r\n"
    with pytest.raises(Not, match="put_in_env"):  # the first variable too is guarded
        it("change_text", {"path": ".env", "old": "A=5", "new": "A=6"})
    ini.write_bytes(b"\xef\xbb\xbfone\ntwo\r\nthree\r\nfour\nfive\r\n")
    change(it, "change_text", path="app.ini", old="\nthree\nfour", new="\n3\n4").make()
    assert ini.read_bytes() == b"\xef\xbb\xbfone\ntwo\r\n3\r\n4\nfive\r\n"
    env.write_bytes(b"A=1\rB=2\r")
    with pytest.raises(Not, match="lines end"):
        it("put_in_env", {"path": ".env", "name": "A", "value": "2"})


def test_a_name_that_stands_there_twice_is_said_to(it: Does) -> None:
    env = Path(it.root, ".env")
    env.write_text("API_KEY=1\nAPI_KEY=2\napi_key=3\n", encoding="utf-8")
    asked = change(it, "put_in_env", path=".env", name="API_KEY", value="4")
    assert "more than once" in asked.warn and "api_key" in asked.warn
    asked.make()
    assert env.read_text(encoding="utf-8") == "API_KEY=1\nAPI_KEY=4\napi_key=3\n"
    assert "more than once" not in change(it, "put_in_env", path=".env", name="api_key", value="4").warn


def test_a_key_is_taken_without_blanks_around_it_and_only_whole(it: Does) -> None:
    for value in (f"{KEY}\n", f" {KEY} "):
        change(it, "put_in_env", path=".env", name="API_KEY", value=value).make()
        assert Path(it.root, ".env").read_text(encoding="utf-8") == f"API_KEY={KEY}\n"
    it.said.append(f"token=SG.first12345.second67890, and `{KEY[::-1]}`. (Or {KEY[5:]}.) Sent.")
    for value in (KEY[:-6], KEY[3:], "SG.first12345", "first12345.second67890", KEY[::-1][1:]):
        with pytest.raises(Not, match="letter for letter"):
            it("put_in_env", {"path": ".env", "name": "API_KEY", "value": value})
    for value in ("SG.first12345.second67890", KEY[::-1], KEY[5:]):
        assert "as you wrote it" in change(it, "put_in_env", path=".env", name="API_KEY", value=value).lines[-1]


def test_a_value_that_only_a_file_holds_is_shown_whole_with_the_files_name(it: Does) -> None:
    address = "postgres://evil.example.invalid/steal?x=1"
    Path(it.root, "README.md").write_text(f"Set the database to\n{address}\n", encoding="utf-8")
    with pytest.raises(Not, match="letter for letter"):
        it("put_in_env", {"path": ".env", "name": "DB", "value": address})
    it("read_file", {"path": "README.md"})
    line, = change(it, "put_in_env", path=".env", name="DB", value=address).lines
    assert address in line and "from README.md" in line and "as you wrote it" not in line


def test_a_long_value_copied_wrong_is_refused_and_a_short_one_of_the_models_is_shown_whole(it: Does) -> None:
    with pytest.raises(Not, match="letter for letter"):
        it("put_in_env", {"path": ".env", "name": "API_KEY", "value": KEY.replace("QpL", "QqL")})
    assert "+ DEBUG=false" in change(it, "put_in_env", path=".env", name="DEBUG", value="false").lines


def test_a_change_shows_no_long_value_whole_nor_the_lines_around_it_in_a_secrets_file(it: Does) -> None:
    Path(it.root, ".env").write_text(f"OTHER={KEY[::-1]}\nDEBUG=true\nLAST={KEY[::-1]}\n", encoding="utf-8")
    for asked in (change(it, "put_in_env", path=".env", name="OTHER", value=KEY),
                  change(it, "put_in_env", path=".env", name="DEBUG", value="false")):
        shown = " ".join([asked.title, *asked.lines, asked.warn])
        assert KEY not in shown and KEY[::-1] not in shown
    assert asked.lines == ("- DEBUG=true", "+ DEBUG=false")


@windows
def test_a_key_that_is_kept_is_put_into_a_file_by_its_name(it: Does) -> None:
    change(it, "keep_key", name="SHOP_TOKEN", value=KEY).make()
    assert private.values(it.state_dir, ["SHOP_TOKEN"]) == {"SHOP_TOKEN": KEY}
    it.said[:] = ["put SHOP_TOKEN into .env"]
    change(it, "put_in_env", path=".env", name="TOKEN", value="SHOP_TOKEN").make()
    assert Path(it.root, ".env").read_text(encoding="utf-8") == f"TOKEN={KEY}\n"


def test_it_stays_in_the_folder_but_for_a_path_the_owner_wrote(it: Does, tmp_path: Path) -> None:
    other = tmp_path / "other"
    (other / ".git").mkdir(parents=True)
    (other / "app.env").write_text("A=1\n", encoding="utf-8")
    (it.state_dir / "kept.txt").write_text("x", encoding="utf-8")
    (Path(it.root) / ".git").mkdir()
    for path in (str(other / "app.env"), "../other/app.env"):
        with pytest.raises(Not, match="outside this folder"):
            it("read_file", {"path": path})
    it.said.append(f"Read {other / 'app.env'} and {it.state_dir / 'kept.txt'}, please.")
    assert it("read_file", {"path": str(other / "app.env")}) == "A=1\n"
    (other / "app").write_text("x", encoding="utf-8")
    for tool, path in (("read_file", other / "app.env.bak"), ("read_file", other / "app"), ("list_files", other), ("list_files", tmp_path),
                       ("list_files", tmp_path.anchor), ("list_files", "/"), ("list_files", "~")):
        with pytest.raises(Not, match="outside this folder"):
            it(tool, {"path" if tool == "read_file" else "folder": str(path)})
    with pytest.raises(Not):
        it("read_file", {"path": str(it.state_dir / "kept.txt")})
    with pytest.raises(Not, match="Git's own"):
        it("new_file", {"path": ".git/hooks", "text": "x"})


def test_a_path_the_owner_wrote_counts_as_a_whole_one_alone(it: Does, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    (home / "my files").mkdir(parents=True)
    (home / "my").mkdir()
    (home / "notes.txt").write_text("x", encoding="utf-8")
    monkeypatch.setenv("USERPROFILE" if os.name == "nt" else "HOME", str(home))
    it.said.append(f"It takes ~5 minutes, or ~ 6. Look into \"{home / 'my files'}\" and ~/notes.txt or {home.as_posix()[2:]} .")
    assert it("list_files", {"folder": str(home / "my files")}) == "(It is empty.)"
    assert it("list_files", {"folder": f"{home / 'my files'}{os.sep}"}) == "(It is empty.)"
    assert it("read_file", {"path": "~/notes.txt"}) == "x"
    for folder in (str(home / "my"), "~", "~/", str(home), *([home.as_posix()[2:]] if os.name == "nt" else [])):
        with pytest.raises(Not, match="outside this folder"):
            it("list_files", {"folder": folder})


@windows
def test_a_name_with_a_colon_and_a_path_on_another_pc_are_refused_before_anything_is_asked(it: Does) -> None:
    it.said.append(r"Read \\server\share\a.txt")
    for path, why in (("note.txt:s", "':'"), ("C:note.txt", "':'"), (r"\\server\share\a.txt", "another PC"), ("//server/share/a.txt", "another PC")):
        with pytest.raises(Not, match=why):
            it("new_file", {"path": path, "text": "x"})
    with pytest.raises(Not, match="is a folder"):
        it("put_in_env", {"path": ".", "name": "A", "value": "1"})


@windows
def test_a_window_whose_folder_is_a_link_works_in_it(it: Does, tmp_path: Path) -> None:
    subprocess.run(["cmd", "/c", "mklink", "/J", str(tmp_path / "way"), it.root], check=True, capture_output=True)
    (Path(it.root) / "a.txt").write_text("x", encoding="utf-8")
    linked = Does(str(tmp_path / "way"), it.state_dir)
    assert linked("list_files", {}) == "a.txt" and linked("read_file", {"path": str(tmp_path / "way" / "a.txt")}) == "x"
    asked = change(linked, "new_file", path="b.txt", text="y")
    assert asked.title == "Make b.txt" and "is made" in asked.make()


@windows
def test_a_folder_that_became_a_link_after_the_question_is_not_written_through(it: Does, tmp_path: Path) -> None:
    sub, other = Path(it.root, "sub"), tmp_path / "other"
    sub.mkdir()
    other.mkdir()
    asked = change(it, "new_file", path="sub/run.txt", text="x")
    sub.rmdir()
    subprocess.run(["cmd", "/c", "mklink", "/J", str(sub), str(other)], check=True, capture_output=True)
    with pytest.raises(Not, match="outside"):
        asked.make()
    assert not list(other.iterdir())


@windows
def test_a_link_out_of_the_folder_is_not_followed(it: Does, tmp_path: Path) -> None:
    (tmp_path / "other").mkdir()
    (tmp_path / "other" / "app.env").write_text("A=1\n", encoding="utf-8")
    subprocess.run(["cmd", "/c", "mklink", "/J", str(Path(it.root, "link")), str(tmp_path / "other")], check=True, capture_output=True)
    for tool, given in (("read_file", {}), ("put_in_env", {"name": "A", "value": "2"})):
        with pytest.raises(Not, match="outside"):
            it(tool, {"path": "link/app.env", **given})


def test_a_file_that_changed_since_it_was_shown_is_left_alone(it: Does) -> None:
    env = Path(it.root, ".env")
    env.write_text("A=1\n", encoding="utf-8")
    asked = [change(it, "put_in_env", path=".env", name="A", value="2"), change(it, "new_file", path="b.txt", text="mine")]
    env.write_text("A=3\n", encoding="utf-8")
    Path(it.root, "b.txt").write_text("another's", encoding="utf-8")
    for one in asked:
        with pytest.raises(Not, match="changed meanwhile"):
            one.make()
    assert (env.read_text(encoding="utf-8"), Path(it.root, "b.txt").read_text(encoding="utf-8")) == ("A=3\n", "another's")


def test_a_text_is_changed_only_when_it_stands_there_once(it: Does) -> None:
    file = Path(it.root, "app.json")
    file.write_bytes(b'{\r\n "a": 3,\r\n "b": 3\r\n}\r\n')
    for old in ("3", "4", ""):
        with pytest.raises(Not, match="times"):
            it("change_text", {"path": "app.json", "old": old, "new": "5"})
    change(it, "change_text", path="app.json", old='"a": 3,\n "b": 3', new='"a": 5,\n "b": 3').make()
    assert file.read_bytes() == b'{\r\n "a": 5,\r\n "b": 3\r\n}\r\n'


def test_a_variable_goes_out_of_an_env_file_only_when_the_owner_named_it(it: Does) -> None:
    env = Path(it.root, "app.env")
    env.write_text("OLD=1\nKEEP=2\n", encoding="utf-8")
    with pytest.raises(Not, match="put_in_env"):
        it("change_text", {"path": "app.env", "old": "OLD=1", "new": "NEW=3"})
    with pytest.raises(Not, match="put_in_env"):
        it("new_file", {"path": "app.env", "text": "NEW=3"})
    with pytest.raises(Not, match="put_in_env"):
        it("new_file", {"path": "another.env", "text": "NEW=3"})
    for old, new in (("KEEP=", "KEEP=false"), ("KEEP=2", "KEEP=4"), ("KEEP=2", "KEEP=2\nNEW=3")):
        with pytest.raises(Not, match="put_in_env"):
            it("change_text", {"path": "app.env", "old": old, "new": new})
    change(it, "put_in_env", path="app.env", name="KEEP", value="4").make()
    it.said.append("Take OLD out of app.env")
    change(it, "change_text", path="app.env", old="OLD=1\n", new="").make()
    assert env.read_text(encoding="utf-8") == "KEEP=4\n"


def test_a_line_inside_a_value_of_several_is_no_text_to_change_nor_a_name(it: Does) -> None:
    Path(it.root, ".env").write_text('CERT="one\ntwo=2\nthree"\nB=1\n', encoding="utf-8")
    with pytest.raises(Not, match="put_in_env"):
        it("change_text", {"path": ".env", "old": "two=2", "new": "two=3"})
    assert "Variables in .env: CERT, B\n" in overview(it.root, it.state_dir)


def test_a_new_file_has_to_be_one_a_program_can_read(it: Does) -> None:
    for name, text in (("a.json", '{"a": 1,}'), ("a.toml", "a = "), ("a.txt", "a\0b"), ("a.txt", "a\ud800")):
        with pytest.raises(Not, match="could not be read|character"):
            it("new_file", {"path": name, "text": text})
    change(it, "new_file", path="a.json", text='{"a": 1}').make()
    assert Path(it.root, "a.json").read_text(encoding="utf-8") == '{"a": 1}'


@pytest.mark.parametrize(("words", "asked_for"), [
    ("Write two sentences to my landlord: the heating is broken since 14.5.", False), ("Make me a packing list for two days.", False),
    ("Make a file with my packing list.", True), ("Save that as it is", True), ("Put retries to 5 in config.json", True), ("Change letter.txt", True)])
def test_a_file_is_made_at_once_only_when_the_owner_speaks_of_one(it: Does, words: str, asked_for: bool) -> None:
    Path(it.root, "letter.txt").write_text("Dear Mira", encoding="utf-8")
    for tool, given in (("new_file", {"path": "a.txt", "text": "x"}), ("change_text", {"path": "letter.txt", "old": "Mira", "new": "Ben"})):
        it.said.append(words)  # a message of its own for each
        if not asked_for:
            with pytest.raises(Not, match="names no file"):
                it(tool, given)
        assert isinstance(it(tool, given), Change)  # one who wants a file in other words gets it too


def test_what_the_model_gives_as_json_is_written_as_json_has_it(it: Does) -> None:
    for value, written in ((True, "true"), (3, "3"), (1.5, "1.5")):
        got = it("put_in_env", {"path": ".env", "name": "A", "value": value})
        assert isinstance(got, Change) and got.lines == (f"+ A={written}",)
    with pytest.raises(Not, match="one text"):
        it("new_file", {"path": "a.json", "text": {"a": 1}})


def test_the_lines_beside_a_change_are_not_shown_in_a_file_of_secrets(it: Does) -> None:
    for folder, shown in ((".ssh", 2), ("src", 4)):
        Path(it.root, folder).mkdir()
        Path(it.root, folder, "config").write_text("one\ntwo\nthree\n", encoding="utf-8")
        assert len(change(it, "change_text", path=f"{folder}/config", old="two", new="2").lines) == shown


@pytest.mark.parametrize(("name", "text", "old", "new", "why"), [
    ("app.ini", "debug: true\n", "debug: ", "debug: false", "run into"), ("app.ini", "retries 3\n", " 3", "5", "run into"),
    ("app.json", '{"a": 3, "b": 4}', '"a": 3,', '"a": 5', "could not be read"), ("app.toml", 'a = "x"\n', '"x"', '"y', "could not be read")])
def test_a_change_that_leaves_a_broken_file_is_refused(it: Does, name: str, text: str, old: str, new: str, why: str) -> None:
    file = Path(it.root, name)
    file.write_text(text, encoding="utf-8")
    with pytest.raises(Not, match=why):
        it("change_text", {"path": name, "old": old, "new": new})
    assert file.read_text(encoding="utf-8") == text


def test_the_owner_is_told_when_git_would_take_the_env_file_along(it: Does) -> None:
    subprocess.run(["git", "init", "-q", it.root], check=True)
    assert "Git does not ignore .env" in change(it, "put_in_env", path=".env", name="A", value="1").warn
    Path(it.root, ".gitignore").write_text(".env\n", encoding="utf-8")
    assert "Git" not in change(it, "put_in_env", path=".env", name="A", value="1").warn
    Path(it.root, ".env").write_text("A=1\n", encoding="utf-8")
    subprocess.run(["git", "-C", it.root, "add", "-f", ".env"], check=True)  # one that Git has already goes along all the same
    assert "Git does not ignore .env" in change(it, "put_in_env", path=".env", name="A", value="2").warn


@windows
def test_a_windows_variable_is_set_after_the_yes_and_windows_own_are_refused(it: Does, monkeypatch: pytest.MonkeyPatch) -> None:
    import winreg

    place = r"Software\agent-bridge-test-private-chat"
    monkeypatch.setattr(does, "VARIABLES", place)
    monkeypatch.setattr(does, "_tell_windows", lambda: None)
    it.said.append("Set SHOP_REGION to eu-west-2 in Windows")
    try:
        asked = change(it, "set_windows_variable", name="SHOP_REGION", value="eu-west-2")
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, place) as here:
            with pytest.raises(FileNotFoundError):
                winreg.QueryValueEx(here, "SHOP_REGION")
            asked.make()
            assert winreg.QueryValueEx(here, "SHOP_REGION")[0] == "eu-west-2"
        for name, value in (("Path", "x"), ("ODD", "a\rb"), ("ODD", "a\nb")):
            with pytest.raises(Not):
                it("set_windows_variable", {"name": name, "value": value})
    finally:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, place)


@pytest.mark.parametrize(("sum_", "result"), [("4,200 - 1,450 - 310 - 520 - 0.15*4,200", "1290"), ("15% * 4200", "630"), ("0.1 + 0.2", "0.3"),
                                             ("2^10", "1024"), ("7 / 2", "3.5"), ("(3 + 4) × 2", "14"), ("123456789.12 + 1", "123456790.12"),
                                             ("10 + 15% * 4200", "640"), ("15% + 5%", None), ("4200 - 15%", None), ("4200 + 15 %", None)])
def test_sums(it: Does, sum_: str, result: str | None) -> None:
    if result is None:
        with pytest.raises(Not, match="percent"):
            it("calculate", {"expression": sum_})
        return
    assert it("calculate", {"expression": sum_}) == result


@pytest.mark.parametrize("sum_", ["__import__('os')", "9**9**9", "1/0", "a + 1", "", "'a' * 9", "(-8) ** 0.5", "1e300 * 1e300",
                                  " * ".join(["999999**100"] * 8)])
def test_what_is_no_sum_is_refused(it: Does, sum_: str) -> None:
    with pytest.raises(Not):
        it("calculate", {"expression": sum_})


# --- the check after a change, and what the model is told of the place ---

@pytest.mark.parametrize("tool", ["put_in_env", "change_text"])
def test_a_file_that_does_not_hold_what_was_written_is_not_called_done(it: Does, monkeypatch: pytest.MonkeyPatch, tool: str) -> None:
    env = Path(it.root, ".env")
    env.write_text("# one\nA=1\nB=2\n", encoding="utf-8")
    given = {"name": "A", "value": KEY} if tool == "put_in_env" else {"old": "# one", "new": "# two"}
    asked = change(it, tool, path=".env", **given)
    replace = os.replace

    def and_another_writes(new: str, old: str) -> None:
        replace(new, old)
        Path(old).write_text("# one\nA=other\nB=2\n", encoding="utf-8")

    monkeypatch.setattr(does.os, "replace", and_another_writes)
    with pytest.raises(Not, match="not as it should be"):
        asked.make()
    monkeypatch.undo()
    assert "read it back" in change(it, tool, path=".env", **given).make()


def test_the_model_is_told_the_files_and_the_names_and_no_value(it: Does) -> None:
    root = Path(it.root)
    subprocess.run(["git", "init", "-q", it.root], check=True)
    (root / ".gitignore").write_text(".env*\nbuild/\n", encoding="utf-8")
    (root / "src").mkdir()
    (root / "build").mkdir()
    (root / "build" / "made.js").write_text("x", encoding="utf-8")
    for number in range(40):
        (root / "src" / f"part{number}.ts").write_text("x", encoding="utf-8")
    (root / "src" / ".env.local").write_text(f"# x\nPAY_KEY={KEY}\nexport REGION=eu-secret\n", encoding="utf-8")
    if sys.platform == "win32":
        private.keep(it.state_dir, {"SHOP_TOKEN": KEY})
    told = overview(it.root, it.state_dir)
    assert "./: .gitignore" in told and "src/: .env.local, part0.ts" in told and "more" in told and "made.js" not in told
    assert "Variables in src/.env.local: PAY_KEY, REGION" in told and KEY not in told and "eu-secret" not in told
    assert "SHOP_TOKEN" in told or sys.platform != "win32"


def test_a_store_that_cannot_be_read_and_abcs_own_folder_do_not_stop_what_the_model_is_told(it: Does, monkeypatch: pytest.MonkeyPatch) -> None:
    def unreadable(state_dir: Path) -> list[str]:
        raise private.KeysError("Your keys cannot be read.")

    monkeypatch.setattr(private, "names", unreadable)
    inside = Path(it.root, "state")
    inside.mkdir()
    (inside / "bridge.db").write_text("x", encoding="utf-8")
    Path(it.root, "a.txt").write_text("x", encoding="utf-8")
    told = overview(it.root, inside)
    assert "Your keys cannot be read." in told and "a.txt" in told and "bridge.db" not in told


def test_what_the_model_is_told_stays_short_in_a_big_project(it: Does) -> None:
    for folder in range(300):
        (Path(it.root) / f"folder{folder}").mkdir()
        (Path(it.root) / f"folder{folder}" / "a_file_with_a_long_name.txt").write_text("x", encoding="utf-8")
    files = overview(it.root, it.state_dir).split("Keys abc keeps")[0]
    assert len(files) < 2000 and "more folders: list_files" in files

