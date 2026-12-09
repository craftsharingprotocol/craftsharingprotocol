"""Local usage readers consume the current analytics contract."""

from pathlib import Path

from csp.workspace import Workspace
from csp.workspace.providers.analytics_events_fs import AnalyticsEventsFileSystemProvider
from tests.analytics_helpers import CRAFT_ID, OTHER_ID, usage_record


def test_usage_counts_every_load_and_only_known_sessions(tmp_path: Path) -> None:
    provider = AnalyticsEventsFileSystemProvider(tmp_path / "vault" / "data" / "analytics", "csp.craft.loaded")
    for session in (None, "s1", "s1", "s2"):
        provider.append(usage_record(conversation_id=session))
    provider.append(usage_record(craft_id=OTHER_ID))
    stats = Workspace(root=tmp_path).usage.load()
    assert stats[CRAFT_ID].reads == 4
    assert stats[CRAFT_ID].session_ids == {"s1", "s2"}
    assert sum(entry.reads for entry in stats.values()) == 5


def test_usage_keeps_the_latest_event_time(tmp_path: Path) -> None:
    provider = AnalyticsEventsFileSystemProvider(tmp_path / "vault" / "data" / "analytics", "csp.craft.loaded")
    latest = f"csp+https://github.com/a/new#{CRAFT_ID}@sha256:{'b' * 64}"
    for timestamp, uri in (
        ("2026-01-12T14:00:00.000Z", latest),
        ("2026-01-10T10:00:00.000Z", f"csp+https://github.com/a/old#{CRAFT_ID}@sha256:{'a' * 64}"),
    ):
        provider.append(usage_record(timestamp=timestamp, craft_uri=uri))
    data = Workspace(root=tmp_path).usage.load()[CRAFT_ID]
    assert data.last == "2026-01-12T14:00:00.000Z"
    assert data.craft_uri == latest


def test_empty_and_missing_usage_are_empty(tmp_path: Path) -> None:
    assert Workspace(root=tmp_path).usage.load() == {}
    (tmp_path / "vault" / "data" / "analytics").mkdir(parents=True)
    (tmp_path / "vault" / "data" / "analytics" / "csp.craft.loaded.jsonl").touch()
    assert Workspace(root=tmp_path).usage.load() == {}


def test_revisions_and_locations_share_identity_without_rewriting_history():
    from csp.ops.usage import aggregate_usage, rank_usage

    records = [
        usage_record(
            craft_uri=f"csp+https://github.com/{location}#{CRAFT_ID}@sha256:{digest * 64}",
            conversation_id=session,
            timestamp=f"2026-01-{day:02}T10:00:00.000Z",
        )
        for location, digest, session, day in [
            ("a/old", "a", "s1", 1),
            ("a/old", "b", "s1", 2),
            ("b/new", "c", None, 3),
        ]
    ]
    original = [record.attributes.craft_uri for record in records]
    raw = aggregate_usage(records)
    used = rank_usage(raw)
    assert len(used) == 1
    assert used[0].model_dump() == {
        "craft_id": CRAFT_ID,
        "craft_uri": original[-1],
        "loads": 3,
        "conversations": 1,
        "last_loaded_at": "2026-01-03T10:00:00.000Z",
    }
    assert [record.attributes.craft_uri for record in records] == original
