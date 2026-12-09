"""Counts remain complete while local and exported attribution show their coverage."""

import json

import pytest
from typer.testing import CliRunner

from csp.cli import app
from csp.formats.craft_loaded import CraftLoadedEvent
from csp.formats.events import AnalyticsEvent
from csp.ops.analytics.aggregation import aggregate
from csp.ops.analytics.definitions import resolve_event_definition
from csp.providers.posthog import build_posthog_event
from csp.workspace import Workspace
from csp.workspace.providers.analytics_events_fs import AnalyticsEventsFileSystemProvider
from tests.analytics_helpers import CRAFT_ID, URI, usage_record


def attributed_record(agent_host=None, conversation=None):
    document = usage_record(conversation_id=conversation).model_dump(by_alias=True, exclude_none=True)
    if agent_host is not None:
        document["attributes"].update({"csp.agent_host.name": agent_host, "csp.agent_host.version": "private-version"})
    document["attributes"].update({"csp.client.name": "mcp", "csp.client.version": "0.1.0"})
    return CraftLoadedEvent.model_validate(document)


def test_local_cli_totals_are_independent_of_attribution(tmp_path):
    ws = Workspace(root=tmp_path)
    records = [
        attributed_record(),
        attributed_record("codex", "s1"),
        attributed_record("codex", "s1"),
        attributed_record("devin"),
        attributed_record(conversation="s2"),
    ]
    for record in records:
        AnalyticsEventsFileSystemProvider(ws.analytics_dir, "csp.craft.loaded").append(record)
    result = CliRunner().invoke(app, ["--workspace", str(tmp_path), "--output", "json", "usage"])
    assert result.exit_code == 0, result.output
    row = json.loads(result.stdout)["crafts"][0]
    assert row == {
        "craft_id": CRAFT_ID,
        "craft_uri": URI,
        "loads": 5,
        "conversations": 2,
        "last_loaded_at": "2026-01-10T10:00:00.000Z",
    }
    plain = CliRunner().invoke(app, ["--workspace", str(tmp_path), "--output", "plain", "usage"])
    assert plain.exit_code == 0
    row_line = next(line for line in plain.output.splitlines() if URI in line)
    assert row_line.split()[:3] == ["1", "5", "2"]


@pytest.mark.parametrize("kind", ["csp.craft.loaded", "csp.operation.completed", "csp.skill.read"])
def test_remote_totals_preserve_unknown_callers_without_exporting_raw_context(tmp_path, kind):
    spec = resolve_event_definition(kind)
    records = []
    for agent_host, conversation in [
        (None, None),
        ("codex", "private-conversation"),
        ("private-caller-name", "private-conversation"),
        ("CODEX", None),
    ]:
        doc = attributed_record(agent_host, conversation).model_dump(by_alias=True, exclude_none=True)
        doc["attributes"].update({"gen_ai.agent.name": "private-agent-profile", "gen_ai.agent.version": "profile-v2"})
        doc["event_name"] = spec.event_name
        if kind != "csp.craft.loaded":
            doc["attributes"].pop("csp.craft.uri")
            doc["attributes"].pop("csp.craft.id")
            doc["attributes"].update(
                {"csp.operation.name": "list_crafts", "csp.operation.success": True}
                if kind == "csp.operation.completed"
                else {"gen_ai.skill.name": "csp-discover", "gen_ai.skill.resource.name": "SKILL.md"}
            )
        if kind == "csp.skill.read":
            doc["attributes"].pop("csp.client.name")
            doc["attributes"].pop("csp.client.version")
        records.append(AnalyticsEvent.model_validate(doc))
    events = [
        build_posthog_event(
            event_name=spec.event_name,
            analytics_id=daily.analytics_id,
            date=daily.date,
            dimensions=spec.dimension_properties(daily.dimension_key),
            counts=spec.tally.properties(daily.counts),
            event_ids=daily.event_ids,
        )
        for daily in aggregate(spec, records)
    ]
    props = {event["properties"]["csp.agent_host.name"]: event["properties"] for event in events}
    count = "csp.agg.success_count" if kind == "csp.operation.completed" else "csp.agg.count"
    assert {name: values[count] for name, values in props.items()} == {"unknown": 1, "codex": 2, "other": 1}
    encoded = json.dumps(events)
    for private in (
        "private-conversation",
        "private-caller-name",
        "private-version",
        "private-agent-profile",
        "profile-v2",
        records[0].attributes.craft_uri,
    ):
        assert private is None or private not in encoded
    if kind != "csp.skill.read":
        assert all(values["csp.client.name"] == "mcp" for values in props.values())
    assert records[2].attributes.agent_host_name == "private-caller-name"
    assert records[2].attributes.agent_name == "private-agent-profile"
