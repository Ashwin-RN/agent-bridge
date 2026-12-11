"""abc's own settings file (`chat/settings.py`): reading it, writing it, and the modes it never saves.

Every test hands the module its own path under `tmp_path`, so none depends on the environment.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from agent_bridge.chat import settings as settings_mod
from agent_bridge.chat.settings import NEVER_SAVED_MODES, load_settings


def _file(tmp_path: Path, content: object) -> Path:
    path = tmp_path / "chat" / "config.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
    return path


def _on_disk(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8"))


# --- reading ------------------------------------------------------------------------------------------------------


def test_a_missing_file_is_empty_settings_with_no_line_and_nothing_is_made(tmp_path: Path) -> None:
    path = tmp_path / "chat" / "config.json"
    loaded = load_settings(path)
    assert (loaded.default_agent, loaded.agents, loaded.theme, loaded.vim, loaded.problem) == (None, {}, None, None,
                                                                                                None)
    assert not path.parent.exists()


def test_a_good_file_reads_every_known_key(tmp_path: Path) -> None:
    path = _file(tmp_path, {"default_agent": "codex", "agents": {"codex": {"model": "m", "effort": "high",
                                                                           "mode": "ask"}},
                            "theme": "dark", "vim": True})
    loaded = load_settings(path)
    assert loaded.problem is None
    assert (loaded.default_agent, loaded.agent("codex"), loaded.theme, loaded.vim) == (
        "codex", {"model": "m", "effort": "high", "mode": "ask"}, "dark", True)


@pytest.mark.parametrize("content", ["{not json", "[1, 2]", "\"text\"", b"\xff\xfe\x00bad"])
def test_a_file_that_does_not_read_as_an_object_is_left_out_with_one_line_and_not_touched(
        tmp_path: Path, content: object) -> None:
    path = tmp_path / "chat" / "config.json"
    path.parent.mkdir(parents=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")  # type: ignore[arg-type]
    before = path.read_bytes()
    loaded = load_settings(path)
    assert (loaded.default_agent, loaded.agents) == (None, {})
    assert loaded.problem == f"abc could not read its settings file {path}. It starts with its own defaults."
    assert path.read_bytes() == before and not path.with_name("config.json.bad").exists()


def test_a_value_of_the_wrong_type_is_left_out_on_its_own_and_named_in_one_line(tmp_path: Path) -> None:
    path = _file(tmp_path, {"default_agent": 3, "theme": ["dark"], "vim": "yes",
                            "agents": {"codex": {"model": 5, "effort": "high"}, "agy": "fast"}})
    loaded = load_settings(path)
    assert (loaded.default_agent, loaded.theme, loaded.vim) == (None, None, None)
    assert loaded.agents == {"codex": {"effort": "high"}}  # the good value beside a bad one is kept
    assert loaded.problem == (f"abc left out what it could not read in its settings file {path}: default_agent, "
                              "theme, vim, agents.codex.model, agents.agy. It uses its own defaults there.")


@pytest.mark.parametrize("mode", sorted(NEVER_SAVED_MODES))
def test_a_saved_mode_that_asks_nothing_is_dropped_on_load_with_one_line(tmp_path: Path, mode: str) -> None:
    path = _file(tmp_path, {"agents": {"claude": {"mode": mode, "model": "opus"}}})
    loaded = load_settings(path)
    assert loaded.agent("claude") == {"model": "opus"}
    assert loaded.problem == (f"abc left out the mode {mode} saved for claude in {path}. That mode asks nothing, so "
                              "abc never starts in it from the settings file.")


# --- writing ------------------------------------------------------------------------------------------------------


def test_a_save_makes_the_folder_and_the_file_and_a_removal_takes_the_key_away(tmp_path: Path) -> None:
    path = tmp_path / "new" / "chat" / "config.json"
    loaded = load_settings(path)
    assert loaded.save(("agents", "codex", "model"), "gpt") is None
    assert _on_disk(path) == {"agents": {"codex": {"model": "gpt"}}}
    assert loaded.agent("codex") == {"model": "gpt"}
    assert loaded.save(("agents", "codex", "model"), None) is None
    assert _on_disk(path) == {} and loaded.agent("codex") == {}


def test_unknown_keys_at_every_level_are_kept_on_write(tmp_path: Path) -> None:
    path = _file(tmp_path, {"later": {"a": 1}, "agents": {"codex": {"model": "m", "colour": "red"},
                                                           "future": {"x": True}}})
    loaded = load_settings(path)
    assert loaded.problem is None
    assert loaded.save(("default_agent",), "codex") is None
    assert loaded.save(("agents", "codex", "model"), None) is None
    assert _on_disk(path) == {"later": {"a": 1}, "default_agent": "codex",
                              "agents": {"codex": {"colour": "red"}, "future": {"x": True}}}


def test_a_file_unreadable_as_a_whole_is_kept_as_bad_before_the_new_one_is_written(tmp_path: Path) -> None:
    path = _file(tmp_path, "{broken")
    bad = path.with_name("config.json.bad")
    bad.write_text("an older copy", encoding="utf-8")
    loaded = load_settings(path)
    assert loaded.save(("theme",), "light") is None
    assert bad.read_text(encoding="utf-8") == "{broken"  # the older copy replaced
    assert _on_disk(path) == {"theme": "light"}


def test_a_write_that_fails_leaves_the_old_file_and_the_setting_holds_in_the_window(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _file(tmp_path, {"default_agent": "agy"})
    loaded = load_settings(path)

    def refuse(src: object, dst: object) -> None:
        raise PermissionError("read-only folder")

    monkeypatch.setattr(settings_mod.os, "replace", refuse)
    line = loaded.save(("default_agent",), "codex")
    assert line == f"abc could not save the setting in {path}, so it holds for this window only."
    assert _on_disk(path) == {"default_agent": "agy"}  # the old file, whole
    assert [p.name for p in path.parent.iterdir()] == ["config.json"]  # no temp file left behind
    assert loaded.default_agent == "codex"


def test_two_windows_keep_each_others_settings(tmp_path: Path) -> None:
    path = tmp_path / "chat" / "config.json"
    first, second = load_settings(path), load_settings(path)
    assert first.save(("agents", "codex", "model"), "gpt") is None
    assert second.save(("default_agent",), "codex") is None  # read again before it writes: the model stays
    assert _on_disk(path) == {"agents": {"codex": {"model": "gpt"}}, "default_agent": "codex"}
    assert second.agent("codex") == {"model": "gpt"}


@pytest.mark.parametrize(("key", "value"), [
    (("agents", "claude", "mode"), "bypassPermissions"), (("agents", "codex", "mode"), "full-access"),
    (("vim",), "yes"), (("agents", "codex", "model"), 3), (("agents", "codex", "colour"), "red"), (("nope",), "x"),
])
def test_save_refuses_a_mode_that_asks_nothing_a_wrong_type_and_an_unknown_key(
        tmp_path: Path, key: tuple[str, ...], value: object) -> None:
    path = tmp_path / "chat" / "config.json"
    loaded = load_settings(path)
    with pytest.raises(ValueError):
        loaded.save(key, value)  # type: ignore[arg-type]
    assert not path.exists()


def test_the_module_imports_without_textual() -> None:
    import subprocess
    import sys

    code = "import sys\nsys.modules['textual'] = None\nimport agent_bridge.chat.settings\nprint('ok')\n"
    done = subprocess.run([sys.executable, "-c", code], check=False, capture_output=True, text=True, timeout=60,
                          env={**os.environ})
    assert done.returncode == 0 and done.stdout.strip() == "ok"


# --- the modes that ask nothing, as each route lists them (Capabilities.unattended_modes) --------------------------


def test_each_route_lists_its_unattended_modes() -> None:
    from agent_bridge.chat.agy import AgyOrchestrator
    from agent_bridge.chat.claude import ClaudeOrchestrator
    from agent_bridge.chat.codex import FULL_ACCESS, CodexOrchestrator
    from agent_bridge.chat.demo import CAPABILITIES
    from agent_bridge.chat.nvidia import NvidiaOrchestrator

    assert ClaudeOrchestrator()._capabilities().unattended_modes == ("bypassPermissions",)  # also when not offered
    assert CodexOrchestrator()._capabilities().unattended_modes == (FULL_ACCESS,)
    assert NvidiaOrchestrator()._capabilities().unattended_modes == (FULL_ACCESS,)
    assert AgyOrchestrator()._capabilities().unattended_modes == ()
    assert CAPABILITIES.unattended_modes == ("bypass",)
    assert set(CAPABILITIES.unattended_modes) <= {mode.id for mode in CAPABILITIES.modes}


def test_the_never_saved_list_holds_every_routes_unattended_modes() -> None:
    from agent_bridge.chat.agy import AgyOrchestrator
    from agent_bridge.chat.claude import ClaudeOrchestrator
    from agent_bridge.chat.codex import CodexOrchestrator
    from agent_bridge.chat.nvidia import NvidiaOrchestrator

    for route in (ClaudeOrchestrator, CodexOrchestrator, NvidiaOrchestrator, AgyOrchestrator):
        assert set(route()._capabilities().unattended_modes) <= NEVER_SAVED_MODES, route.__name__
