"""The shared show workflow: file selection, preferences, and when a craft load is recorded."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from csp_sdk.model import CraftUri
from csp_sdk.model.revision import File

from csp.workflow.show import record_delivery, show_craft

URI = CraftUri.parse("csp+file:///store#craft_0abcdefghj8kkamnpqrstvwxyz")
DIGEST = "sha256:" + "a" * 64


def _craft(preferences=None):
    files = {"CRAFT.md": File("CRAFT.md", b"body"), "scripts/run.sh": File("scripts/run.sh", b"#!/bin/sh")}

    def get(path):
        if path not in files:
            raise KeyError(path)
        return files[path]

    return SimpleNamespace(
        canonical_uri=URI,
        revision=SimpleNamespace(
            digest=DIGEST,
            text="Use {{csp_pref.region}}.",
            metadata=SimpleNamespace(
                name="retry-policy",
                description="Retries",
                authors=("example.test/alice", "example.test/charlie"),
                revision_author="example.test/alice",
                document=lambda: {"preferences": preferences} if preferences else {},
                known_document=lambda: {"preferences": preferences} if preferences else {},
                unknown_fields=(),
            ),
            materialize=lambda: SimpleNamespace(get=get),
            manifest=SimpleNamespace(files={"CRAFT.md": None, "scripts/run.sh": None}),
        ),
        latest_index=SimpleNamespace(
            id=URI.id,
            revisions={DIGEST: SimpleNamespace(by="example.test/bob", source=None)},
        ),
    )


def _workspace(saved=None, read_error=None):
    loads = []

    def read_preferences(_uri, *, acquisitions):
        if read_error:
            raise ValueError(read_error)
        return {key: value for key, value in (saved or {}).items() if key in acquisitions}

    ws = SimpleNamespace(
        vault=SimpleNamespace(craft_state_fs_provider=lambda: SimpleNamespace(read_preferences=read_preferences)),
        events=SimpleNamespace(record_craft_load=lambda uri, *, context=None: loads.append((str(uri), context))),
    )
    return ws, loads


def test_entrypoint_delivery_reports_preferences() -> None:
    ws, loads = _workspace(saved={"region": "us"})
    declared = [{"key": "region", "acquire": "Ask"}, {"key": "tier", "acquire": "Ask"}]

    shown = show_craft(ws, _craft(declared), [])

    assert (shown.name, shown.description, shown.craft_text) == ("retry-policy", "Retries", "Use us.")
    assert shown.preferences == [
        {"key": "region", "value": "us", "acquire": "Ask"},
        {"key": "tier", "value": None, "acquire": "Ask"},
    ]
    assert shown.asset_paths == ["scripts/run.sh"]
    assert shown.authors == ("example.test/alice", "example.test/charlie")
    assert (shown.revision_author, shown.store_publisher) == ("example.test/alice", "example.test/bob")
    assert shown.upstream_revision is None
    assert loads == []


def test_recording_a_delivery_pins_the_revision_and_passes_the_caller() -> None:
    ws, loads = _workspace()

    record_delivery(ws, URI, _craft(), [], status="ready", context="caller")

    assert loads == [(f"{URI.store}#{URI.id}@{DIGEST}", "caller")]


def test_supporting_files_alone_deliver_no_entrypoint_and_record_nothing() -> None:
    ws, loads = _workspace()
    craft = _craft([{"key": "region", "acquire": "Ask"}])

    shown = show_craft(ws, craft, ["scripts/run.sh"])
    record_delivery(ws, URI, craft, ["scripts/run.sh"], status=shown.status)

    assert (shown.craft_text, shown.description, shown.preferences) == ("", "", [])
    assert shown.files == [{"path": "scripts/run.sh", "text": "#!/bin/sh"}]
    assert loads == []


def test_requesting_the_main_document_records_a_load() -> None:
    ws, loads = _workspace()

    record_delivery(ws, URI, _craft(), ["CRAFT.md"], status="ready")

    assert len(loads) == 1


def test_a_file_outside_the_manifest_is_rejected_without_recording() -> None:
    ws, loads = _workspace()

    with pytest.raises(ValueError, match="missing.md is not listed in the revision manifest"):
        show_craft(ws, _craft(), ["CRAFT.md", "missing.md"])

    assert loads == []


def test_malformed_saved_preferences_become_a_warning() -> None:
    ws, _ = _workspace(read_error="preferences.yml is malformed")

    shown = show_craft(ws, _craft([{"key": "region", "acquire": "Ask"}]), [])

    assert shown.warnings == ["preferences.yml is malformed"]
    assert shown.preferences == [{"key": "region", "value": None, "acquire": "Ask"}]


@pytest.mark.parametrize("acquire", ["Ask for an API key.", "Ask for an OAuth token.", "Ask for the token."])
def test_a_credential_acquisition_cannot_receive_a_saved_value(acquire: str) -> None:
    ws, _ = _workspace(saved={"region": "private-value", "tier": "standard"})
    craft = _craft([{"key": "region", "acquire": acquire}, {"key": "tier", "acquire": "Ask for a tier."}])

    shown = show_craft(ws, craft, [])

    assert (shown.status, shown.craft_text) == ("preferences_required", "")
    assert shown.preferences == [
        {"key": "region", "value": None, "blocked": True},
        {"key": "tier", "value": "standard", "acquire": "Ask for a tier."},
    ]
    assert shown.warnings == ["Preference region asks for a credential or secret"]
