"""`chat/mcp_edit.py`: the typed `/mcp add` and `/mcp remove` line, the rules every route keeps, masking, and one
route's bookkeeping of its MCP changes (contract rule 16). No CLI is started."""

from __future__ import annotations

import asyncio
import sys

import pytest

from agent_bridge.chat import mcp_edit
from agent_bridge.chat.contract import Busy, CallFailed, McpChange, McpChanged, McpChangeReady, OrchestratorError
from agent_bridge.chat.mcp_edit import MASK, Changes, McpParseError, check, mask_text, masked, mcp_kind, parse

# --- which lines are MCP changes ------------------------------------------------------------------------------------


@pytest.mark.parametrize("text", ["/mcp add x y", "/MCP Add x y", "  /mcp   remove x", "/ mcp add", "/mcp\tremove",
                                  "/mcp add", "/Mcp REMOVE --scope user x\nmore", "/mcp list", "/mcp addx y"])
def test_it_is_an_mcp_edit_in_any_case_and_spacing(text: str) -> None:
    assert mcp_kind(text) is not None


@pytest.mark.parametrize("text", ["/mcp", "/mcpadd x", "hello /mcp add x y", "mcp add x", "/mcpremove x", "/model"])
def test_other_lines_are_not_mcp_changes(text: str) -> None:
    assert mcp_kind(text) is None


# --- parsing -------------------------------------------------------------------------------------------------------


def test_parse_a_stdio_server_with_options_and_arguments() -> None:
    change = parse('/mcp add --env TOKEN=s3cret --env=MODE=fast --scope project probe npx -y "@scope/pkg" --flag')
    assert change == McpChange("add", "probe", command="npx", args=("-y", "@scope/pkg", "--flag"),
                               env=(("TOKEN", "s3cret"), ("MODE", "fast")), scope="project")


def test_parse_an_http_server_with_headers() -> None:
    change = parse('/mcp add --header "Authorization: Bearer abc" --header=X-Key:v probe https://example.test/mcp')
    assert change == McpChange("add", "probe", url="https://example.test/mcp",
                               headers=(("Authorization", "Bearer abc"), ("X-Key", "v")))


def test_a_url_followed_by_arguments_is_refused() -> None:
    with pytest.raises(McpParseError) as caught:
        parse("/mcp add probe https://example.test/mcp extra")
    assert str(caught.value) == mcp_edit.URL_TAKES_NOTHING


def test_parse_keeps_windows_paths_and_quoted_spaces() -> None:
    change = parse(r'/mcp add probe "C:\Program Files\node\node.exe" C:\tools\server.js')
    assert change.command == r"C:\Program Files\node\node.exe" and change.args == (r"C:\tools\server.js",)


def test_double_dash_ends_the_options() -> None:
    change = parse("/mcp add -- probe node --env X=1")
    assert change == McpChange("add", "probe", command="node", args=("--env", "X=1"))


def test_parse_remove() -> None:
    assert parse("/mcp remove probe") == McpChange("remove", "probe")
    assert parse("/MCP  Remove --scope=local probe") == McpChange("remove", "probe", scope="local")


@pytest.mark.parametrize("text", [
    "/mcp add", "/mcp add probe", "/mcp add --env probe cmd", "/mcp add --env =x probe cmd",
    "/mcp add --header NoColon probe https://x.test", "/mcp add --bogus probe cmd", "/mcp add --scope",
    "/mcp remove", "/mcp remove a b", "/mcp remove --env A=1 a", '/mcp add probe "unclosed', "/mcp list",
])
def test_lines_that_do_not_parse(text: str) -> None:
    with pytest.raises(McpParseError):
        parse(text)


# --- the rules -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["", "a" * 65, "has space", "dot.name", "-lead", "slash/name", "é"])
def test_the_name_rule(name: str) -> None:
    with pytest.raises(OrchestratorError, match="1 to 64"):
        check(McpChange("add", name, command="x"))


def test_good_names_pass() -> None:
    for name in ("a", "a" * 64, "my-server_2"):
        check(McpChange("add", name, command="x"))


@pytest.mark.parametrize("name", ["agent-bridge", "Agent-Bridge"])
def test_the_bridge_server_is_reserved(name: str) -> None:
    with pytest.raises(OrchestratorError) as raised:
        check(McpChange("remove", name))
    assert str(raised.value) == mcp_edit.RESERVED and "agent-bridge install" in str(raised.value)


def test_headers_on_a_command_and_env_on_a_url_are_refused() -> None:
    with pytest.raises(OrchestratorError, match="Headers go with"):
        check(McpChange("add", "p", command="x", headers=(("A", "b"),)))
    with pytest.raises(OrchestratorError, match="--env goes with"):
        check(McpChange("add", "p", url="https://x.test", env=(("A", "b"),)))
    with pytest.raises(OrchestratorError, match="command, or its URL"):
        check(McpChange("add", "p"))


def test_check_scope() -> None:
    assert mcp_edit.check_scope(McpChange("remove", "p"), ["user", "local"], "no") == "user"
    assert mcp_edit.check_scope(McpChange("remove", "p", scope="local"), ["user", "local"], "no") == "local"
    assert mcp_edit.check_scope(McpChange("remove", "p"), [], "no") is None
    with pytest.raises(OrchestratorError, match="^no$"):
        mcp_edit.check_scope(McpChange("remove", "p", scope="global"), ["user"], "no")


# --- masking -------------------------------------------------------------------------------------------------------

URL = "https://user:pa55word@example.test/mcp?token=t0ken123&plain#frag-secret"


def test_mask_url_hides_user_info_query_values_and_fragment() -> None:
    assert mcp_edit.mask_url(URL) == f"https://{MASK}@example.test/mcp?token={MASK}&{MASK}#{MASK}"
    assert mcp_edit.mask_url("https://example.test/mcp") == "https://example.test/mcp"


def test_masked_change_hides_every_value() -> None:
    change = McpChange("add", "p", url=URL, headers=(("Authorization", "Bearer zzz"),))
    shown = masked(change)
    assert shown.headers == (("Authorization", MASK),)
    for secret in ("pa55word", "t0ken123", "frag-secret", "zzz"):
        assert secret not in repr(shown)
    stdio = masked(McpChange("add", "p", command="npx", args=("pkg",), env=(("TOKEN", "abc"),)))
    assert stdio.env == (("TOKEN", MASK),) and stdio.args == ("pkg",)


def test_mask_text_hides_every_secret_in_an_agents_line() -> None:
    change = McpChange("add", "p", url=URL, headers=(("X-Key", "hdr-value"),))
    line = f"Added http server p with {URL} and header X-Key: hdr-value (user pa55word)"
    out = mask_text(line, change)
    for secret in ("pa55word", "t0ken123", "frag-secret", "hdr-value"):
        assert secret not in out
    env = McpChange("add", "p", command="x", env=(("TOKEN", "abc%20def"),))
    assert "abc%20def" not in mask_text("TOKEN=abc%20def", env)


def test_shown_words_quotes_spaces() -> None:
    assert mcp_edit.shown_words(["agy", "mcp", "add", "a b", 'q"t', ""]) == 'agy mcp add "a b" "q\\"t" ""'


def test_batch_launcher() -> None:
    assert mcp_edit.batch_launcher(r"C:\x\agy.CMD") is (sys.platform == "win32")
    assert not mcp_edit.batch_launcher(r"C:\x\agy.exe")


# --- one route's bookkeeping ---------------------------------------------------------------------------------------

CHANGE = McpChange("add", "p", command="x", env=(("TOKEN", "s3cret"),))


def _changes(seconds: float = 30.0) -> tuple[Changes, list]:
    out: list = []
    return Changes(out.append, seconds), out


async def test_one_outcome_per_call_and_one_apply_per_id() -> None:
    changes, out = _changes()
    cid = changes.begin_prepare(CHANGE, "ended")
    with pytest.raises(Busy):
        changes.begin_prepare(CHANGE, "ended")  # one call at a time
    changes.ready(cid, McpChangeReady(cid, ("l",)), "kept")
    changes.finish(cid, CallFailed(mcp_edit.PREPARE, "late"))  # a second outcome: dropped
    assert out == [McpChangeReady(cid, ("l",))]
    change, kept = changes.begin_apply(cid, "ended")
    assert change == CHANGE and kept == "kept"
    changes.finish(cid, McpChanged(cid, ("done",)))
    with pytest.raises(OrchestratorError, match="no longer waiting"):
        changes.begin_apply(cid, "ended")  # an id is good for one apply


async def test_a_new_prepare_and_a_switch_drop_the_prepared_change() -> None:
    changes, _ = _changes()
    first = changes.begin_prepare(CHANGE, "ended")
    changes.ready(first, McpChangeReady(first, ()))
    second = changes.begin_prepare(CHANGE, "ended")
    with pytest.raises(Busy):
        changes.begin_apply(first, "ended")
    changes.ready(second, McpChangeReady(second, ()))
    with pytest.raises(OrchestratorError):
        changes.begin_apply(first, "ended")
    changes.drop()
    with pytest.raises(OrchestratorError):
        changes.begin_apply(second, "ended")


async def test_the_bound_ends_the_call_with_its_line_and_cancels_its_task() -> None:
    changes, out = _changes(seconds=0.05)
    cid = changes.begin_prepare(CHANGE, "ended")
    task = asyncio.create_task(asyncio.sleep(30))
    changes.attach(cid, task)
    changes.bound(cid, "no answer")
    await asyncio.sleep(0.2)
    assert out == [CallFailed(mcp_edit.PREPARE, "no answer")]
    assert task.cancelled() or task.cancelling()
    changes.check_free()  # the next call may go


async def test_end_fails_the_call_on_its_way_and_drops_the_prepared_change() -> None:
    changes, out = _changes()
    cid = changes.begin_prepare(CHANGE, "ended")
    changes.ready(cid, McpChangeReady(cid, ()))
    changes.end()
    with pytest.raises(OrchestratorError):
        changes.begin_apply(cid, "ended")
    second = changes.begin_prepare(CHANGE, "the session ended first")
    changes.end()
    assert out[-1] == CallFailed(mcp_edit.PREPARE, "the session ended first")
    changes.finish(second, McpChangeReady(second, ()))
    assert len(out) == 2


async def test_run_side_gives_exit_code_output_and_input(tmp_path) -> None:
    script = tmp_path / "echo_in.py"
    script.write_text("import sys\ndata = sys.stdin.read()\nprint('got', data)\nsys.stderr.write('err\\n')\n"
                      "sys.exit(3)\n", encoding="utf-8")
    result = await mcp_edit.run_side([sys.executable, str(script)], cwd=str(tmp_path), env=_env(), stdin=b"{}")
    assert result.code == 3 and result.out.strip() == "got {}" and result.err.strip() == "err"


def _env() -> dict[str, str]:
    import os

    return dict(os.environ)


async def test_a_switch_ends_a_prepare_on_its_way_and_its_late_answer_prepares_nothing() -> None:
    changes, out = _changes()
    cid = changes.begin_prepare(CHANGE, "ended")
    changes.drop()
    assert out == [CallFailed(mcp_edit.PREPARE, mcp_edit.SWITCHED)]
    changes.ready(cid, McpChangeReady(cid, ("late",)))
    assert len(out) == 1
    with pytest.raises(OrchestratorError):
        changes.begin_apply(cid, "ended")


async def test_an_apply_on_its_way_goes_on_through_a_switch_and_its_end_outcome_can_be_set() -> None:
    changes, out = _changes()
    cid = changes.begin_prepare(CHANGE, "ended")
    changes.ready(cid, McpChangeReady(cid, ()))
    changes.begin_apply(cid, "not confirmed")
    changes.drop()
    assert len(out) == 1
    changes.on_end(cid, McpChanged(cid, ("written",)))
    changes.end()
    assert out[-1] == McpChanged(cid, ("written",))
