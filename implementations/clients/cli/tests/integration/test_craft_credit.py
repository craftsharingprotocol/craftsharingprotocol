"""Craft attribution: turn boundary, lookup, session commands."""

from __future__ import annotations

import json
from pathlib import Path

from csp_sdk.model import UserUri
from typer.testing import CliRunner

from csp.cli import app
from csp.ops.craft_credit import CraftCredit, credit_from_metadata, format_footer
from csp.ops.turn import last_prompt_at
from csp.workflow.craft_credit import turn_credits
from csp.workspace import Workspace
from csp.workspace.providers.analytics_events_fs import AnalyticsEventsFileSystemProvider

_runner = CliRunner()


def _user(ts: str, *blocks: dict, sidechain: bool = False) -> str:
    return json.dumps(
        {
            "type": "user",
            "timestamp": ts,
            "isSidechain": sidechain,
            "message": {"role": "user", "content": list(blocks)},
        }
    )


_TEXT = {"type": "text", "text": "do the thing"}
_RESULT = {"type": "tool_result", "tool_use_id": "t1", "content": "ok"}


def _transcript(*lines: str) -> str:
    return "\n".join(lines) + "\n"


def _add_craft(ws: Workspace, name: str) -> str:
    from csp_sdk.client.state import FileIndexState
    from csp_sdk.model.identity import CraftUri, new_craft_id
    from csp_sdk.model.index import RevisionPublication
    from csp_sdk.model.publication import select_revision

    from tests.craft_helpers import write_craft

    revision = write_craft(ws.root / "scratch" / name, name=name, identity=new_craft_id())
    store = ws.draft_store_fs_provider().uri()
    index = select_revision(
        store,
        None,
        revision,
        RevisionPublication("2026-11-05T02:00:00.000Z", UserUri("github.com/alice"), None, None),
    )
    fetched = ws.fetched_fs_provider()
    FileIndexState(fetched.directory / "index").accept(store, index)
    fetched.materialize(revision.metadata.id, revision.digest, revision.files.files)
    return str(CraftUri(store, revision.metadata.id, revision.digest))


def _use(ws: Workspace, craft: str, at: str, session: str = "sess-1") -> None:
    from csp_sdk.model.identity import CraftUri

    from tests.analytics_helpers import URI, usage_record

    if "#" in craft:
        uri = CraftUri.parse(craft)
        uri = CraftUri(uri.store, uri.id, uri.digest or "sha256:" + "a" * 64)
    else:
        uri = CraftUri.parse(URI)
    AnalyticsEventsFileSystemProvider(ws.analytics_dir, "csp.craft.loaded").append(
        usage_record(craft_uri=str(uri), craft_id=uri.id, conversation_id=session, timestamp=at)
    )


def test_last_prompt_is_the_latest_text_entry() -> None:
    text = _transcript(
        _user("2026-10-22T15:28:42.868Z", _TEXT),
        _user("2026-10-22T15:28:46.666Z", _RESULT),
        _user("2026-10-22T15:36:00.428Z", _TEXT),
        _user("2026-10-22T15:36:58.326Z", _RESULT),
    )
    assert last_prompt_at(text) == "2026-10-22T15:36:00"


def test_last_prompt_accepts_a_plain_string_prompt() -> None:
    line = json.dumps({"type": "user", "timestamp": "2026-10-22T15:36:00Z", "message": {"content": "hello"}})
    assert last_prompt_at(line) == "2026-10-22T15:36:00"


def test_last_prompt_ignores_sidechains_and_other_entry_types() -> None:
    text = _transcript(
        _user("2026-10-22T15:00:00Z", _TEXT),
        _user("2026-10-22T16:00:00Z", _TEXT, sidechain=True),
        json.dumps({"type": "assistant", "timestamp": "2026-10-22T17:00:00Z", "message": {"content": [_TEXT]}}),
        "not json",
    )
    assert last_prompt_at(text) == "2026-10-22T15:00:00"


def test_last_prompt_is_none_without_a_prompt_or_a_usable_timestamp() -> None:
    assert last_prompt_at("") is None
    assert last_prompt_at(_transcript(_user("2026-10-22T15:28:46Z", _RESULT))) is None
    assert last_prompt_at(_transcript(_user("garbage", _TEXT))) is None


def test_credit_uses_authors_and_store(tmp_path: Path) -> None:
    from csp_sdk.model import StoreUri

    from tests.craft_helpers import write_craft

    revision = write_craft(tmp_path / "craft", name="team-retry")
    credit = credit_from_metadata(revision.metadata, StoreUri("csp+https://github.com/alice/team-store"))
    assert credit == CraftCredit(name="team-retry", author="@alice", store="alice/team-store")


def test_footer_lists_each_craft_then_collapses_past_three() -> None:
    few = [CraftCredit(name="a", author="@x"), CraftCredit(name="b")]
    assert format_footer(few) == "⬡ Craft used: a · credited creator @x\n⬡ Craft used: b"
    many = [CraftCredit(name=n, author="@x") for n in "abcd"]
    assert format_footer(many) == "⬡ Craft used: a, b, c, d"
    assert format_footer([]) == ""


def test_turn_credits_only_cover_this_session_since_the_latest_prompt(tmp_paths: Workspace) -> None:
    mine = _add_craft(tmp_paths, "mine")
    theirs = _add_craft(tmp_paths, "theirs")
    _use(tmp_paths, mine, "2026-10-22T15:30:00")  # an earlier turn
    _use(tmp_paths, theirs, "2026-10-22T15:36:00")  # same second as the prompt
    _use(tmp_paths, theirs, "2026-10-22T15:37:00")  # used twice, listed once
    _use(tmp_paths, mine, "2026-10-22T15:38:00", session="sess-2")
    transcript = _transcript(_user("2026-10-22T15:36:00.428Z", _TEXT))

    credits = turn_credits(tmp_paths, "sess-1", transcript)

    assert credits == [CraftCredit(name="theirs", author="@alice", store=None)]


def test_turn_credits_are_empty_when_the_turn_start_is_unknown(tmp_paths: Workspace) -> None:
    mine = _add_craft(tmp_paths, "mine")
    _use(tmp_paths, mine, "2026-10-22T15:36:00")
    assert turn_credits(tmp_paths, "sess-1", "") == []
    assert turn_credits(tmp_paths, "", _transcript(_user("2026-10-22T15:00:00Z", _TEXT))) == []


def test_a_craft_that_is_gone_is_still_named(tmp_paths: Workspace) -> None:
    _use(tmp_paths, "deleted-craft", "2026-10-22T15:36:00")
    transcript = _transcript(_user("2026-10-22T15:00:00Z", _TEXT))
    from tests.analytics_helpers import CRAFT_ID

    assert turn_credits(tmp_paths, "sess-1", transcript) == [CraftCredit(name=CRAFT_ID)]


def test_a_store_craft_used_by_uri_is_credited_to_that_store(tmp_paths: Workspace) -> None:
    _use(tmp_paths, "csp+https://github.com/alice/not-added#craft_3ry5622s1j9ptv7b1swjq1y9qd", "2026-10-22T15:36:00")
    transcript = _transcript(_user("2026-10-22T15:00:00Z", _TEXT))
    assert turn_credits(tmp_paths, "sess-1", transcript) == [CraftCredit(name="craft_3ry5622s1j9ptv7b1swjq1y9qd")]


def _invoke(ws: Workspace, *args: str):
    return _runner.invoke(app, ["--workspace", str(ws.root), *args])


def test_attribution_command_uses_the_revision_name_and_credited_creator(tmp_paths: Workspace, tmp_path: Path) -> None:
    craft = _add_craft(tmp_paths, "retry")
    _use(tmp_paths, craft, "2026-10-22T15:36:30")
    transcript = tmp_path / "t.jsonl"
    transcript.write_text(_transcript(_user("2026-10-22T15:36:00Z", _TEXT)))

    result = _invoke(tmp_paths, "sessions", "attribution", "--session-id", "sess-1", "--transcript", str(transcript))

    assert result.exit_code == 0, result.output
    assert result.output.strip() == "⬡ Craft used: retry · credited creator @alice"


def test_attribution_command_json_carries_the_crafts_and_footer(tmp_paths: Workspace, tmp_path: Path) -> None:
    mine = _add_craft(tmp_paths, "mine")
    _use(tmp_paths, mine, "2026-10-22T15:36:30")
    transcript = tmp_path / "t.jsonl"
    transcript.write_text(_transcript(_user("2026-10-22T15:36:00Z", _TEXT)))

    result = _invoke(
        tmp_paths,
        "--output",
        "json",
        "sessions",
        "attribution",
        "--session-id",
        "sess-1",
        "--transcript",
        str(transcript),
    )

    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == {
        "crafts": [{"name": "mine", "author": "@alice", "store": None}],
        "footer": "⬡ Craft used: mine · credited creator @alice",
    }


def test_attribution_command_is_silent_when_nothing_was_used_or_the_transcript_is_missing(
    tmp_paths: Workspace, tmp_path: Path
) -> None:
    transcript = tmp_path / "t.jsonl"
    transcript.write_text(_transcript(_user("2026-10-22T15:36:00Z", _TEXT)))
    for path in (transcript, tmp_path / "absent.jsonl"):
        result = _invoke(tmp_paths, "sessions", "attribution", "--session-id", "sess-1", "--transcript", str(path))
        assert result.exit_code == 0, result.output
        assert result.output == ""
