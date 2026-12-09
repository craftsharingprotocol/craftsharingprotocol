"""Persistent canonical event streams and their report consumers."""

from __future__ import annotations

import json
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import pytest
from typer.testing import CliRunner

from csp.cli import app
from csp.workspace import Workspace
from csp.workspace.providers.analytics_events_fs import AnalyticsEventsFileSystemProvider
from tests.analytics_helpers import URI, usage_record


def test_usage_append_writes_one_line(tmp_path: Path) -> None:
    provider = AnalyticsEventsFileSystemProvider(tmp_path, "csp.craft.loaded")
    record = usage_record(conversation_id="s1", timestamp="2026-08-19T00:00:00", event_id="evt_" + "0" * 32)

    provider.append(record)

    assert [r.attributes.craft_uri for r in provider.load()] == [URI]


def _append_long_records(args: tuple[Path, int]) -> None:
    directory, writer = args
    provider = AnalyticsEventsFileSystemProvider(directory, "csp.craft.loaded")
    for index in range(20):
        provider.append(
            usage_record(
                craft_uri=("csp+file:///" + "nested/" * 1000 + "store#craft_4z3gq4mysx9j79mr9dby5grfgq")
                + "@sha256:"
                + "a" * 64,
                conversation_id=f"{writer}-{index}",
                timestamp="2026-08-19T00:00:00",
                event_id=f"evt_{writer:016x}{index:016x}",
            )
        )


def test_concurrent_usage_append_preserves_long_records(tmp_path: Path) -> None:
    with ProcessPoolExecutor(max_workers=4) as pool:
        list(pool.map(_append_long_records, [(tmp_path, writer) for writer in range(4)]))
    records = list(AnalyticsEventsFileSystemProvider(tmp_path, "csp.craft.loaded").load())
    assert len(records) == 80
    assert len({record.event_id for record in records}) == 80
    assert all(len(record.attributes.craft_uri) > 4096 for record in records)


@pytest.mark.parametrize(
    "changes",
    [
        *({"schema_version": version} for version in ["4", None, 3, 999]),
        {"attributes": {"csp.craft.uri": "broken", "csp.craft.id": "craft_4z3gq4mysx9j79mr9dby5grfgq"}},
    ],
)
def test_invalid_records_do_not_interrupt_usage_readers(tmp_path, changes):
    workspace = Workspace(root=tmp_path)
    first = usage_record(event_id="evt_" + "0" * 32)
    last = usage_record(event_id="evt_" + "2" * 32)
    invalid = first.model_dump(by_alias=True, exclude_none=True)
    invalid.update({"event_id": "evt_" + "1" * 32, **changes})
    path = workspace.events.path("csp.craft.loaded")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(
            json.dumps(row)
            for row in [
                first.model_dump(by_alias=True, exclude_none=True),
                invalid,
                last.model_dump(by_alias=True, exclude_none=True),
            ]
        )
        + "\n"
    )
    provider = AnalyticsEventsFileSystemProvider(workspace.analytics_dir, "csp.craft.loaded")
    expected = [first.event_id, last.event_id]
    assert [record.event_id for record in provider.load()] == expected
    assert [record.event_id for record in provider.scan_by_ids([*expected, invalid["event_id"]])] == expected
    result = CliRunner().invoke(app, ["--workspace", str(tmp_path), "--output", "json", "usage"])
    assert result.exit_code == 0, result.output
    assert sum(row["loads"] for row in json.loads(result.stdout)["crafts"]) == 2
