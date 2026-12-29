"""csp craft clean <CraftUri>: a draft, or a craft copied from another store, is staged, audited and published."""

from __future__ import annotations

import json
import re
import shlex
import shutil
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml
from csp_backend_file.factory import BackendFactory
from csp_sdk.backend import StoreAudience
from csp_sdk.client import Client, MemoryIndexState
from csp_sdk.model.craft_document import join_craft_document, split_craft_document
from csp_sdk.model.identity import CraftUri, StoreUri, new_craft_id
from csp_sdk.model.revision import (
    File,
    RevisionFiles,
    build_authored_revision,
    complete_authored_revision,
    parse_manifest,
)
from typer.testing import CliRunner

from csp import __version__
from csp.cli import app
from csp.formats.servers import StdioServerDef
from csp.formats.store import StoreRegistration
from csp.workflow.clean import CleanAgentResponse, CleanDestination
from csp.workflow.config import set_value
from csp.workflow.security_auditor import AuditAgentResponse
from csp.workspace import Workspace
from csp.workspace.providers.craft_state_fs import write_preferences_file
from csp.workspace.providers.craft_submission_fs import read_revision
from tests.config_helpers import config_file, write_config

runner = CliRunner()
USER = "github.com/alice"
FIELDS = {
    "name": "api-clients__retry-with-backoff",
    "description": "Exponential backoff with jitter for transient API failures.",
    "kinds": ["procedure"],
    "applicability_contexts": ["An API client receives HTTP 429 and must keep request traffic bounded."],
    "evidence": [
        {"summary": "Load test showed bounded retries.", "allowed_audience": {"scope": "public"}},
        {"summary": "Team postmortem on the outage.", "allowed_audience": {"scope": "organization"}},
    ],
}
PLANTED_TOKEN = "ghp_" + "A1b2C3d4" * 5
BODY = "# Retry with backoff\n\nCall build.corp.example before retrying. See [notes](references/notes.md).\n"


@pytest.fixture
def ws(draft_workspace: Path, tmp_path: Path) -> Path:
    """A private draft store and two independent destinations."""
    root = draft_workspace
    workspace = Workspace(root=root)
    stores = tmp_path / "stores"
    stores.mkdir()
    client = Client(BackendFactory().file(roots=(stores,), user_uri=USER), MemoryIndexState())
    target = StoreUri("csp+" + (stores / "team").as_uri())
    metadata = {"uri": str(target), "name": "team", "description": "Team crafts", "guidelines": "Reviewed"}
    metadata |= {"csp_spec": "0.19.0", "tags": [], "curator": {"uri": USER}}
    client.store_creator.create(target, json.dumps(metadata).encode(), StoreAudience(scope="personal"))
    other = StoreUri("csp+" + (stores / "other").as_uri())
    client.store_creator.create(
        other, json.dumps(metadata | {"uri": str(other), "name": "other"}).encode(), StoreAudience(scope="personal")
    )
    command = [sys.executable, "-m", "csp_backend_file", "serve", "--stdio", "--root", str(stores)]
    workspace.servers_fs_provider().add(
        "local", StdioServerDef(uri_prefixes=["csp+file://"], command=[*command, "--user-uri", USER])
    )
    _register(root, target)
    return root


def _register(root: Path, store: StoreUri) -> None:
    Workspace(root=root).vault.stores_fs_provider().configure(StoreRegistration(store, destination=True))


def _craft_runs(ws: Path) -> list[Path]:
    """Runs that still hold a working or prepared copy of a craft."""
    crafts = ws / ".scratch" / "crafts"
    return sorted(path for path in crafts.iterdir() if path.is_dir()) if crafts.exists() else []


def _cli(root: Path, *args: str):  # noqa: ANN202
    return runner.invoke(app, ["--workspace", str(root), "--user-uri", USER, "--output", "json", *args])


def _approval(path: Path | str) -> list[str]:
    """Approve the working copy's current bytes, as a reviewing user would."""
    return ["--approved-revision", read_revision(Path(path)).digest]


def _target(ws: Path) -> str:
    return "csp+" + (ws.parent / "stores" / "team").as_uri()


def _draft(
    ws: Path,
    tmp_path: Path,
    kinds: list[str] | None = None,
    *,
    body: str = BODY,
    notes: str = "Related notes.\n",
    **fields: object,
) -> dict:
    folder = tmp_path / "authored"
    (folder / "references").mkdir(parents=True)
    header = yaml.safe_dump({**FIELDS, **({} if kinds is None else {"kinds": kinds}), **fields}, sort_keys=False)
    (folder / "CRAFT.md").write_text(f"---\n{header}---\n{body}", encoding="utf-8")
    (folder / "references" / "notes.md").write_text(notes, encoding="utf-8")
    result = _cli(ws, "craft", "create", str(folder))
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


def _discard(ws: Path, created: dict) -> dict:
    result = _cli(
        ws,
        "craft",
        "deprecate",
        created["craft_uri"],
        "--expected-index-digest",
        created["index_digest"],
        "--reason",
        "Not useful",
    )
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


def _draft_files(ws: Path, created: dict) -> dict[str, bytes]:
    """The exact files of the draft revision, as the draft store holds them."""
    craft_id = created["index"]["id"]
    revision = ws / "vault" / "data" / "drafts" / "store" / ".csp_store" / "crafts" / craft_id / "revisions"
    directory = revision / created["revision"].removeprefix("sha256:")
    return {
        str(path.relative_to(directory)): path.read_bytes()
        for path in sorted(directory.rglob("*"))
        if path.is_file() and path.name != "craft_manifest.json"
    }


def _fields(path: Path) -> tuple[dict, str]:
    return _fields_of((path / "CRAFT.md").read_bytes())


def _fields_of(document: bytes) -> tuple[dict, str]:
    header, body, _ = split_craft_document(document)
    return yaml.safe_load(header), body


def agent(edit=None):  # noqa: ANN001, ANN201
    """Return a fake clean agent that applies *edit* to the staged CRAFT.md text."""

    def run(
        craft_path: Path,
        destinations: list[CleanDestination],
        preferences_path: Path,
        context: str = "",
        *,
        workspace: Path | None = None,
    ) -> CleanAgentResponse:
        if edit is not None:
            edit(craft_path, preferences_path)
        return CleanAgentResponse(success=True, craft_path=str(craft_path))

    return run


def _generalize_host(craft_path: Path, _preferences: Path) -> None:
    document = craft_path / "CRAFT.md"
    document.write_text(document.read_text().replace("build.corp.example", "your build server"))


def _append_review_note(craft_path: Path, _preferences: Path) -> None:
    document = craft_path / "CRAFT.md"
    document.write_text(document.read_text() + "\nReviewed again before publishing.\n")


def _audit(path: Path, collected=None, **_) -> AuditAgentResponse:  # noqa: ANN001
    return AuditAgentResponse(cleared=True)


def _other(ws: Path) -> str:
    return "csp+" + (ws.parent / "stores" / "other").as_uri()


def _resolve_alias(monkeypatch: pytest.MonkeyPatch, alias: str, canonical: StoreUri) -> None:
    from csp_sdk.backend import ResolveResult
    from csp_sdk.client.stdio import RpcResolution

    resolve = RpcResolution.resolve

    def resolve_alias(self: RpcResolution, store: StoreUri) -> ResolveResult:
        return resolve(self, canonical if str(store) == alias else store)

    monkeypatch.setattr(RpcResolution, "resolve", resolve_alias)


@pytest.fixture
def published(ws: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[str, str]:
    """Seed the team store with a real published revision."""
    monkeypatch.setattr("csp.workflow.clean.run_clean_agent", agent())
    monkeypatch.setattr("csp.workflow.security_auditor.run_audit_agent", _audit)
    target = StoreUri(_target(ws))
    uri = CraftUri(target, new_craft_id())
    environment = {"csp.client.name": "cli", "csp.client.version": __version__}
    notes = File("references/notes.md", b"Related notes.\n")
    draft = complete_authored_revision(
        RevisionFiles((File("CRAFT.md", join_craft_document(FIELDS, BODY)), notes)),
        identity=uri.id,
        by=str(Workspace(root=ws).identity.draft()),
        at="2026-01-01T00:00:00.000Z",
        environment=environment,
    )
    fields = draft.metadata.document()
    fields["provenance"].append(
        {
            "action": "revised",
            "at": "2026-01-02T00:00:00.000Z",
            "by": USER,
            "parent": draft.digest,
            "environment": environment,
        }
    )
    files = build_authored_revision(RevisionFiles((File("CRAFT.md", join_craft_document(fields, BODY)), notes))).files
    backend = BackendFactory().file(roots=(ws.parent / "stores",), user_uri=USER)
    publisher = Client(backend, MemoryIndexState()).publisher
    assert publisher is not None
    result = publisher.publish(uri, files)
    _register(ws, StoreUri(_other(ws)))
    return str(uri), result.revision


class TestDraftPublication:
    @pytest.mark.parametrize(
        "instruction",
        [
            "implementations/plugins/csp/skills/share/publish.md",
            "implementations/clients/cli/docs/workspace/preferences.yml.md",
        ],
    )
    def test_draft_is_staged_cleaned_audited_published_and_retired(
        self, ws: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, instruction: str
    ) -> None:
        created = _draft(ws, tmp_path)
        monkeypatch.setattr("csp.workflow.clean.run_clean_agent", agent(_generalize_host))
        monkeypatch.setattr("csp.workflow.security_auditor.run_audit_agent", _audit)

        document = Path(__file__).resolve().parents[5] / instruction
        matched = re.search(r"\bcsp (?:--output json )?craft clean [^\n`]+", document.read_text())
        assert matched, f"{instruction} must include a clean command"
        command = matched.group().split(" [", 1)[0].removeprefix("csp ").removeprefix("--output json ")
        arguments = shlex.split(command.replace("<CraftUri>", created["craft_uri"]).replace("<StoreUri>", _target(ws)))
        result = _cli(ws, *arguments)

        assert result.exit_code == 0, f"{result.output} {result.exception}"
        staged = json.loads(result.stdout)
        path = Path(staged["craft_path"])
        assert staged["draft_uri"] == created["craft_uri"]
        assert staged["draft_index_digest"] == created["index_digest"]
        assert read_revision(path).digest == staged["revision"]
        fields, body = _fields(path)
        assert "your build server" in body
        craft_id = created["index"]["id"]
        assert [event["action"] for event in fields["provenance"]] == ["created"]
        assert fields["provenance"][0]["by"] == USER
        assert fields["provenance"][0]["by"] != str(Workspace(root=ws).identity.draft())
        assert [event["environment"] for event in fields["provenance"]] == [
            {"csp.client.name": "cli", "csp.client.version": __version__},
        ]
        assert len(fields["evidence"]) == 2, "a private destination keeps internal evidence"
        draft_dir = ws / "vault" / "data" / "drafts" / "store" / ".csp_store" / "crafts" / craft_id / "revisions"
        draft_manifest = (draft_dir / created["revision"].removeprefix("sha256:") / "craft_manifest.json").read_bytes()
        staged_manifest = parse_manifest((path / "craft_manifest.json").read_bytes(), staged["revision"])
        assert {p: r.media_type for p, r in staged_manifest.files.items()} == {
            p: r.media_type for p, r in parse_manifest(draft_manifest, created["revision"]).files.items()
        }

        assert _cli(ws, "craft", "audit", str(path)).exit_code == 0
        published = _cli(ws, "craft", "publish", str(path), *_approval(str(path)), "--store", _target(ws))
        assert published.exit_code == 0, published.output
        assert json.loads(published.stdout)["revision"] == staged["revision"]
        assert not path.parent.exists()

        retired = _cli(
            ws,
            "craft",
            "deprecate",
            created["craft_uri"],
            "--expected-index-digest",
            staged["draft_index_digest"],
            "--reason",
            "Published to the team store",
            "--replaced-by",
            f"{_target(ws)}#{craft_id}",
        )
        assert retired.exit_code == 0, retired.output
        assert json.loads(retired.stdout)["index"]["deprecated"]["replaced_by"] == [f"{_target(ws)}#{craft_id}"]

    def test_discarded_draft_is_not_prepared_until_restored(
        self, ws: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        created = _draft(ws, tmp_path)
        monkeypatch.setattr("csp.workflow.clean.run_clean_agent", agent())
        discarded = _discard(ws, created)

        refused = _cli(ws, "craft", "clean", created["craft_uri"], "--store", _target(ws))
        assert refused.exit_code != 0
        assert "discarded: Not useful" in refused.output
        assert f"craft undeprecate '{created['craft_uri']}' --expected-index-digest {discarded['index_digest']}" in (
            refused.output
        )
        assert _craft_runs(ws) == []

        restored = _cli(
            ws,
            "craft",
            "undeprecate",
            created["craft_uri"],
            "--expected-index-digest",
            discarded["index_digest"],
            "--reason",
            "Review complete",
        )
        assert restored.exit_code == 0, restored.output
        prepared = _cli(ws, "craft", "clean", created["craft_uri"], "--store", _target(ws))
        assert prepared.exit_code == 0, prepared.output

    def test_draft_discarded_after_preparation_is_not_published(
        self, ws: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        created = _draft(ws, tmp_path)
        monkeypatch.setattr("csp.workflow.clean.run_clean_agent", agent())
        monkeypatch.setattr("csp.workflow.security_auditor.run_audit_agent", _audit)
        staged = json.loads(_cli(ws, "craft", "clean", created["craft_uri"], "--store", _target(ws)).stdout)
        path = staged["craft_path"]
        assert _cli(ws, "craft", "audit", path).exit_code == 0
        discarded = _discard(ws, created)

        refused = _cli(ws, "craft", "publish", path, *_approval(path), "--store", _target(ws))
        assert refused.exit_code != 0
        assert "discarded: Not useful" in refused.output
        assert not (ws.parent / "stores" / "team" / ".csp_store" / "crafts" / created["index"]["id"]).exists()

        assert (
            _cli(
                ws,
                "craft",
                "undeprecate",
                created["craft_uri"],
                "--expected-index-digest",
                discarded["index_digest"],
                "--reason",
                "Review complete",
            ).exit_code
            == 0
        )
        published = _cli(ws, "craft", "publish", path, *_approval(path), "--store", _target(ws))
        assert published.exit_code == 0, published.output

    def test_naming_the_discarded_draft_as_source_does_not_publish_it(
        self, ws: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        created = _draft(ws, tmp_path)
        monkeypatch.setattr("csp.workflow.clean.run_clean_agent", agent())
        monkeypatch.setattr("csp.workflow.security_auditor.run_audit_agent", _audit)
        path = json.loads(_cli(ws, "craft", "clean", created["craft_uri"], "--store", _target(ws)).stdout)["craft_path"]
        assert _cli(ws, "craft", "audit", path).exit_code == 0
        _discard(ws, created)

        refused = _cli(
            ws,
            "craft",
            "publish",
            path,
            *_approval(path),
            "--store",
            _target(ws),
            "--source",
            f"{created['craft_uri']}@{created['revision']}",
        )
        assert refused.exit_code != 0
        assert "discarded: Not useful" in refused.output
        assert not (ws.parent / "stores" / "team" / ".csp_store" / "crafts" / created["index"]["id"]).exists()

    def test_draft_discarded_after_preparation_does_not_update_its_publication(
        self, ws: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        created = _draft(ws, tmp_path)
        monkeypatch.setattr("csp.workflow.clean.run_clean_agent", agent())
        monkeypatch.setattr("csp.workflow.security_auditor.run_audit_agent", _audit)
        first = json.loads(_cli(ws, "craft", "clean", created["craft_uri"], "--store", _target(ws)).stdout)[
            "craft_path"
        ]
        assert _cli(ws, "craft", "audit", first).exit_code == 0
        published = _cli(ws, "craft", "publish", first, *_approval(first), "--store", _target(ws))
        assert published.exit_code == 0, published.output
        publication = json.loads(published.stdout)
        monkeypatch.setattr("csp.workflow.clean.run_clean_agent", agent(_generalize_host))
        second = json.loads(_cli(ws, "craft", "clean", created["craft_uri"], "--store", _target(ws)).stdout)[
            "craft_path"
        ]
        assert _cli(ws, "craft", "audit", second).exit_code == 0
        _discard(ws, created)
        publication_uri = f"{_target(ws)}#{created['index']['id']}"

        refused = _cli(
            ws,
            "craft",
            "update",
            publication_uri,
            "--path",
            second,
            *_approval(second),
            "--expected-index-digest",
            publication["index_digest"],
        )
        assert refused.exit_code != 0
        assert "discarded: Not useful" in refused.output
        current = _cli(ws, "craft", "show", publication_uri)
        assert json.loads(current.stdout)["index_digest"] == publication["index_digest"]

    def test_published_draft_can_be_prepared_for_another_store(
        self, ws: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        created = _draft(ws, tmp_path)
        monkeypatch.setattr("csp.workflow.clean.run_clean_agent", agent())
        _register(ws, StoreUri(_other(ws)))
        retired = _cli(
            ws,
            "craft",
            "deprecate",
            created["craft_uri"],
            "--expected-index-digest",
            created["index_digest"],
            "--reason",
            "Published to the team store",
            "--replaced-by",
            f"{_target(ws)}#{created['index']['id']}",
        )
        assert retired.exit_code == 0, retired.output

        prepared = _cli(ws, "craft", "clean", created["craft_uri"], "--store", _other(ws))
        assert prepared.exit_code == 0, prepared.output

    def test_an_unchanged_draft_is_published_as_created_by_the_publisher(
        self, ws: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        created = _draft(ws, tmp_path)
        draft_files = _draft_files(ws, created)
        draft_created = _fields_of(draft_files["CRAFT.md"])[0]["provenance"][0]
        monkeypatch.setattr("csp.workflow.clean.run_clean_agent", agent())
        monkeypatch.setattr("csp.workflow.security_auditor.run_audit_agent", _audit)
        result = _cli(ws, "craft", "clean", created["craft_uri"], "--store", _target(ws))
        assert result.exit_code == 0, result.output
        staged = json.loads(result.stdout)
        assert staged["changed_files"] == []
        assert staged["revision"] != created["revision"]
        path = Path(staged["craft_path"])
        fields, body = _fields(path)
        assert body == BODY
        assert fields["provenance"] == [{**draft_created, "by": USER}]
        staged_files = {
            file.path: file.content for file in read_revision(path).files.files if file.path != "craft_manifest.json"
        }
        assert {name: data for name, data in staged_files.items() if name != "CRAFT.md"} == {
            name: data for name, data in draft_files.items() if name != "CRAFT.md"
        }
        assert read_revision(path).digest == staged["revision"]
        assert _cli(ws, "craft", "audit", str(path)).exit_code == 0
        published = _cli(ws, "craft", "publish", str(path), *_approval(path), "--store", _target(ws))
        assert published.exit_code == 0, published.output
        result = json.loads(published.stdout)
        assert result["revision"] == staged["revision"]
        assert "source" not in result["index"]["revisions"][staged["revision"]]

    def test_a_noop_rewrite_by_the_clean_agent_changes_only_the_creator(
        self, ws: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        created = _draft(ws, tmp_path)
        draft_files = _draft_files(ws, created)

        def reorder(craft_path: Path, _preferences: Path) -> None:
            fields, body = _fields(craft_path)
            document = craft_path / "CRAFT.md"
            document.write_bytes(
                b"---\n" + yaml.safe_dump(dict(reversed(fields.items()))).encode() + b"---\n" + body.encode()
            )
            assert document.read_bytes() != draft_files["CRAFT.md"]

        monkeypatch.setattr("csp.workflow.clean.run_clean_agent", agent(reorder))
        result = _cli(ws, "craft", "clean", created["craft_uri"], "--store", _target(ws))
        assert result.exit_code == 0, result.output
        staged = json.loads(result.stdout)
        assert staged["changed_files"] == []
        fields, body = _fields(Path(staged["craft_path"]))
        draft_fields, _ = _fields_of(draft_files["CRAFT.md"])
        assert body == BODY
        assert {key: value for key, value in fields.items() if key != "provenance"} == {
            key: value for key, value in draft_fields.items() if key != "provenance"
        }
        assert [event["by"] for event in fields["provenance"]] == [USER]

    @pytest.mark.parametrize(
        ("before", "after"),
        [
            pytest.param(["procedure"], ["intention"], id="procedure-to-intention"),
            pytest.param(["intention"], ["procedure"], id="intention-to-procedure"),
        ],
    )
    def test_a_clean_agent_cannot_turn_a_draft_into_an_intention_or_back(
        self, ws: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, before: list[str], after: list[str]
    ) -> None:
        created = _draft(ws, tmp_path, kinds=before)

        def change_kinds(craft_path: Path, _preferences: Path) -> None:
            fields, body = _fields(craft_path)
            fields["kinds"] = after
            (craft_path / "CRAFT.md").write_text(f"---\n{yaml.safe_dump(fields, sort_keys=False)}---\n{body}")

        monkeypatch.setattr("csp.workflow.clean.run_clean_agent", agent(change_kinds))

        result = _cli(ws, "craft", "clean", created["craft_uri"], "--store", _target(ws))

        assert result.exit_code == 1, result.output
        assert "an intention and its answer require different IDs" in result.output
        assert _craft_runs(ws) == []

    def test_a_changed_draft_is_published_as_created_by_the_publisher(
        self, ws: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        created = _draft(ws, tmp_path)
        monkeypatch.setattr("csp.workflow.clean.run_clean_agent", agent(_generalize_host))
        result = _cli(ws, "craft", "clean", created["craft_uri"], "--store", _target(ws))
        assert result.exit_code == 0, result.output
        staged = json.loads(result.stdout)
        assert staged["changed_files"] == ["CRAFT.md"]
        fields, _ = _fields(Path(staged["craft_path"]))
        assert [event["action"] for event in fields["provenance"]] == ["created"]
        assert fields["provenance"][0]["by"] == USER
        assert staged["revision"] != created["revision"]

    def test_public_destination_drops_internal_evidence(
        self, ws: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import csp.workflow.clean as clean

        created = _draft(ws, tmp_path)
        resolve = clean._resolve_destinations

        def public(stores, workspace):  # noqa: ANN001, ANN202
            return [
                item.model_copy(update={"store_audience": StoreAudience(scope="public")})
                for item in resolve(stores, workspace)
            ]

        monkeypatch.setattr(clean, "_resolve_destinations", public)
        monkeypatch.setattr(clean, "run_clean_agent", agent())
        result = _cli(ws, "craft", "clean", created["craft_uri"], "--store", _target(ws))
        assert result.exit_code == 0, result.output
        fields, _ = _fields(Path(json.loads(result.stdout)["craft_path"]))
        assert fields["evidence"] == [FIELDS["evidence"][0]]

    @pytest.mark.parametrize(
        ("host", "seen", "scope"),
        [("build.corp.example", "build.corp.example", "personal"), ("build.acme.internal", "⟦csp-host-1⟧", "public")],
    )
    def test_new_preference_value_is_saved_locally(
        self, ws: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host: str, seen: str, scope: str
    ) -> None:
        """A redacted value the agent moves to a preference is saved as the real value, whatever the audience."""
        created = _draft(ws, tmp_path, body=BODY.replace("build.corp.example", host))
        _scoped(monkeypatch, scope)

        def tokenize(craft_path: Path, preferences: Path) -> None:
            fields, body = _fields(craft_path)
            fields["preferences"] = [{"key": "build_host", "acquire": "Ask the user for their build server hostname"}]
            body = body.replace(seen, "{{csp_pref.build_host}}")
            (craft_path / "CRAFT.md").write_text(f"---\n{yaml.safe_dump(fields, sort_keys=False)}---\n{body}")
            write_preferences_file(preferences, created["index"]["id"], {"build_host": seen})

        monkeypatch.setattr("csp.workflow.clean.run_clean_agent", agent(tokenize))
        result = _cli(ws, "craft", "clean", created["craft_uri"], "--store", _target(ws))
        assert result.exit_code == 0, result.output
        state = Workspace(root=ws).vault.craft_state_fs_provider()
        assert state.read_preferences(CraftUri.parse(created["craft_uri"])) == {"build_host": host}
        assert host not in (Path(json.loads(result.stdout)["craft_path"]) / "CRAFT.md").read_text()

    def test_only_unpinned_drafts_are_prepared(self, ws: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        created = _draft(ws, tmp_path)
        monkeypatch.setattr("csp.workflow.clean.run_clean_agent", agent())
        pinned = f"{created['craft_uri']}@{created['revision']}"
        result = _cli(ws, "craft", "clean", pinned, "--store", _target(ws))
        assert result.exit_code == 1
        assert "unpinned" in result.output

    def test_duplicate_destinations_prepare_once(self, ws: Path, tmp_path: Path, monkeypatch) -> None:
        created = _draft(ws, tmp_path)
        monkeypatch.setattr("csp.workflow.clean.run_clean_agent", agent())
        result = _cli(ws, "craft", "clean", created["craft_uri"], "--store", _target(ws), "--store", _target(ws))
        assert result.exit_code == 0, result.output
        assert len(json.loads(result.stdout)["destinations"]) == 1

    def test_failed_cleanup_does_not_hide_a_successful_publication(
        self, ws: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from csp.workspace.providers.craft_scratch_fs import CraftScratchFileSystemProvider

        created = _draft(ws, tmp_path)
        monkeypatch.setattr("csp.workflow.clean.run_clean_agent", agent())
        monkeypatch.setattr("csp.workflow.security_auditor.run_audit_agent", _audit)
        staged = json.loads(_cli(ws, "craft", "clean", created["craft_uri"], "--store", _target(ws)).stdout)
        assert _cli(ws, "craft", "audit", staged["craft_path"]).exit_code == 0

        def fail(self, copy):  # noqa: ANN001, ANN202
            raise OSError("disk is busy")

        monkeypatch.setattr(CraftScratchFileSystemProvider, "clear", fail)
        result = _cli(
            ws, "craft", "publish", staged["craft_path"], *_approval(staged["craft_path"]), "--store", _target(ws)
        )
        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout)["revision"] == staged["revision"]
        assert "could not be saved: disk is busy" in result.output


class TestPreparedCopies:
    @pytest.mark.parametrize("change", ["provenance", "name", "manifest"])
    def test_forbidden_agent_changes_remove_the_working_copy(
        self, ws: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
    ) -> None:
        created = _draft(ws, tmp_path)

        def tamper(craft_path: Path, _preferences: Path) -> None:
            if change == "manifest":
                (craft_path / "craft_manifest.json").write_text("{}")
                return
            fields, body = _fields(craft_path)
            if change == "provenance":
                fields["provenance"][0]["by"] = USER
            else:
                fields["name"] = "renamed"
            (craft_path / "CRAFT.md").write_text(f"---\n{yaml.safe_dump(fields, sort_keys=False)}---\n{body}")

        monkeypatch.setattr("csp.workflow.clean.run_clean_agent", agent(tamper))
        result = _cli(ws, "craft", "clean", created["craft_uri"], "--store", _target(ws))
        assert result.exit_code == 1, result.output
        assert _craft_runs(ws) == []

    def test_working_copy_publishes_only_to_its_prepared_store(
        self, ws: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        created = _draft(ws, tmp_path)
        monkeypatch.setattr("csp.workflow.clean.run_clean_agent", agent())
        monkeypatch.setattr("csp.workflow.security_auditor.run_audit_agent", _audit)
        path = json.loads(_cli(ws, "craft", "clean", created["craft_uri"], "--store", _target(ws)).stdout)["craft_path"]
        assert _cli(ws, "craft", "audit", path).exit_code == 0
        other = "csp+" + (ws.parent / "stores" / "other").as_uri()
        _register(ws, StoreUri(other))
        result = _cli(ws, "craft", "publish", path, *_approval(path), "--store", other)
        assert result.exit_code == 1, result.output
        assert "was prepared for" in result.output
        assert Path(path).exists()

    def test_working_copy_updates_only_its_prepared_store(
        self, ws: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        created = _draft(ws, tmp_path)
        monkeypatch.setattr("csp.workflow.clean.run_clean_agent", agent())
        monkeypatch.setattr("csp.workflow.security_auditor.run_audit_agent", _audit)
        path = json.loads(_cli(ws, "craft", "clean", created["craft_uri"], "--store", _target(ws)).stdout)["craft_path"]
        assert _cli(ws, "craft", "audit", path).exit_code == 0
        other = "csp+" + (ws.parent / "stores" / "other").as_uri()
        _register(ws, StoreUri(other))
        result = _cli(
            ws,
            "craft",
            "update",
            f"{other}#{created['index']['id']}",
            "--path",
            path,
            *_approval(path),
            "--expected-index-digest",
            "sha256:" + "0" * 64,
        )
        assert result.exit_code == 1, result.output
        assert "was prepared for" in result.output
        assert Path(path).exists()

    def test_store_craft_is_copied_cleaned_audited_and_published_with_its_source(
        self, ws: Path, published: tuple[str, str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        source, digest = published

        result = _cli(ws, "craft", "clean", source, "--store", _other(ws))

        assert result.exit_code == 0, f"{result.output} {result.exception}"
        staged = json.loads(result.stdout)
        assert staged["source_uri"] == f"{source}@{digest}"
        assert staged.get("draft_uri") is None
        assert staged.get("draft_index_digest") is None
        fields, _ = _fields(Path(staged["craft_path"]))
        assert staged["changed_files"] == []
        assert staged["revision"] == digest
        assert fields["provenance"][-1]["at"] == "2026-01-02T00:00:00.000Z"
        assert _cli(ws, "craft", "audit", staged["craft_path"]).exit_code == 0
        canonical = CraftUri.parse(source)
        alias = _target(ws).removesuffix("team") + "Team"
        _resolve_alias(monkeypatch, alias, canonical.store)
        copied = _cli(
            ws,
            "craft",
            "publish",
            staged["craft_path"],
            *_approval(staged["craft_path"]),
            "--store",
            _other(ws),
            "--source",
            str(CraftUri(StoreUri(alias), canonical.id, digest)),
        )
        assert copied.exit_code == 0, copied.output
        published_copy = json.loads(copied.stdout)
        assert published_copy["revision"] == staged["revision"]
        record = published_copy["index"]["revisions"][staged["revision"]]
        assert record["source"] == f"{source}@{digest}"
        assert not Path(staged["craft_path"]).parent.exists()

    def test_a_changed_store_craft_copy_records_the_publisher(
        self, ws: Path, published: tuple[str, str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        source, digest = published
        monkeypatch.setattr("csp.workflow.clean.run_clean_agent", agent(_generalize_host))
        result = _cli(ws, "craft", "clean", source, "--store", _other(ws))
        assert result.exit_code == 0, f"{result.output} {result.exception}"
        staged = json.loads(result.stdout)
        assert staged["changed_files"] == ["CRAFT.md"]
        fields, _ = _fields(Path(staged["craft_path"]))
        assert fields["provenance"][-1]["action"] == "revised"
        assert fields["provenance"][-1]["parent"] == digest
        assert staged["revision"] != digest

    def test_a_pinned_source_is_copied_at_that_revision(self, ws: Path, published: tuple[str, str]) -> None:
        source, digest = published
        result = _cli(ws, "craft", "clean", f"{source}@{digest}", "--store", _other(ws))
        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout)["source_uri"] == f"{source}@{digest}"

    @staticmethod
    def _publish_and_revoke_second_revision(ws: Path, source: str, digest: str) -> str:
        """Publish a second revision as the default, revoke it, and return its digest."""
        uri = CraftUri.parse(source)
        backend = BackendFactory().file(roots=(ws.parent / "stores",), user_uri=USER)
        client = Client(backend, MemoryIndexState())
        first = client.fetch(CraftUri(uri.store, uri.id, digest))
        fields = first.revision.metadata.document()
        fields["provenance"].append(
            {
                "action": "revised",
                "at": "2026-01-03T00:00:00.000Z",
                "by": USER,
                "parent": digest,
                "environment": {"csp.client.name": "cli", "csp.client.version": __version__},
            }
        )
        notes = File("references/notes.md", b"Related notes.\n")
        files = build_authored_revision(
            RevisionFiles((File("CRAFT.md", join_craft_document(fields, BODY + "\nSecond revision.\n")), notes))
        ).files
        assert client.updater is not None
        result = client.updater.update(uri, files, first.latest_index.digest)
        revoked = _cli(
            ws,
            "craft",
            "revisions",
            "revoke",
            f"{source}@{result.revision}",
            "--expected-index-digest",
            result.index.digest,
            "--reason",
            "Wrong steps",
        )
        assert revoked.exit_code == 0, revoked.output
        return result.revision

    def test_copying_a_craft_with_a_revoked_default_shows_older_usable_revision_to_copy(
        self, ws: Path, published: tuple[str, str]
    ) -> None:
        source, digest = published
        second = self._publish_and_revoke_second_revision(ws, source, digest)

        result = _cli(ws, "craft", "clean", source, "--store", _other(ws))

        assert result.exit_code == 1
        payload = json.loads(result.stdout)
        assert payload["error"]["code"] == "Revoked"
        assert payload["error"]["default_revision_digest"] == second
        assert _craft_runs(ws) == []

    def test_a_copy_needs_a_different_destination(self, ws: Path, published: tuple[str, str]) -> None:
        source, _ = published
        result = _cli(ws, "craft", "clean", source, "--store", _target(ws))
        assert result.exit_code == 1
        assert "other than the source store" in result.output

    def test_publish_refuses_a_different_source_for_a_copy(self, ws: Path, published: tuple[str, str]) -> None:
        source, _ = published
        staged = json.loads(_cli(ws, "craft", "clean", source, "--store", _other(ws)).stdout)
        assert _cli(ws, "craft", "audit", staged["craft_path"]).exit_code == 0
        wrong = f"{source}@sha256:" + "0" * 64
        result = _cli(
            ws,
            "craft",
            "publish",
            staged["craft_path"],
            *_approval(staged["craft_path"]),
            "--store",
            _other(ws),
            "--source",
            wrong,
        )
        assert result.exit_code == 1
        assert "was copied from" in result.output
        assert Path(staged["craft_path"]).exists()


@pytest.mark.parametrize("change", ["guidelines", "audience", "review"])
def test_changed_sharing_conditions_block_publication(ws, tmp_path, monkeypatch, change):
    """An exact content audit cannot authorize a changed destination context."""
    created = _draft(ws, tmp_path)
    monkeypatch.setattr("csp.workflow.clean.run_clean_agent", agent())
    monkeypatch.setattr("csp.workflow.security_auditor.run_audit_agent", _audit)
    prepared = _cli(ws, "craft", "clean", created["craft_uri"], "--store", _target(ws))
    assert prepared.exit_code == 0, prepared.output
    path = Path(json.loads(prepared.stdout)["craft_path"])
    assert _cli(ws, "craft", "audit", str(path)).exit_code == 0
    target = ws.parent / "stores" / "team" / ".csp_store"
    if change == "guidelines":
        metadata = target / "csp_store.json"
        document = json.loads(metadata.read_text())
        document["guidelines"] = "Deployment techniques only"
        metadata.write_text(json.dumps(document))
    elif change == "audience":
        target.parent.chmod(0o770)
        target.chmod(0o770)
    else:
        (path.parent / "preparation.json").unlink()
    result = _cli(ws, "craft", "publish", str(path), *_approval(str(path)), "--store", _target(ws))
    assert result.exit_code == 1
    assert "clean" in result.output
    assert path.exists()
    assert not (target / "crafts").exists()


def test_questions_block_publication_until_cleaning_receives_answers(ws, tmp_path, monkeypatch):
    """User context resolves a question without turning an audit into sharing permission."""
    created = _draft(ws, tmp_path)
    contexts = []

    def ask(path, destinations, preferences, context, *, workspace=None):
        contexts.append(context)
        questions = [] if context else ["May this project example reach these readers?"]
        return CleanAgentResponse(success=True, craft_path=str(path), questions=questions)

    monkeypatch.setattr("csp.workflow.clean.run_clean_agent", ask)
    monkeypatch.setattr("csp.workflow.security_auditor.run_audit_agent", _audit)
    prepared = _cli(ws, "craft", "clean", created["craft_uri"], "--store", _target(ws))
    document = json.loads(prepared.stdout)
    assert document["questions"]
    path = document["craft_path"]
    assert _cli(ws, "craft", "audit", path).exit_code == 0
    refused = _cli(ws, "craft", "publish", path, *_approval(path), "--store", _target(ws))
    assert refused.exit_code == 1
    assert "questions remain unresolved" in refused.output
    answered = _cli(
        ws, "craft", "clean", created["craft_uri"], "--store", _target(ws), "--context", "Use a generic example"
    )
    assert answered.exit_code == 0, answered.output
    assert not json.loads(answered.stdout)["questions"]
    assert contexts == ["", "Use a generic example"]
    assert not Path(path).exists()
    path = json.loads(answered.stdout)["craft_path"]
    assert _cli(ws, "craft", "audit", path).exit_code == 0
    published = _cli(ws, "craft", "publish", path, *_approval(path), "--store", _target(ws))
    assert published.exit_code == 0, published.output


@pytest.mark.parametrize(
    ("scopes", "expected"),
    [
        (("personal", "organization"), 2),
        (("organization", "public"), 1),
        (("organization", "shared"), 1),
        ((None, "personal"), 1),
    ],
)
def test_one_copy_is_filtered_for_every_destination(ws, tmp_path, monkeypatch, scopes, expected):
    import csp.workflow.clean as clean

    created = _draft(ws, tmp_path)
    resolve = clean._resolve_destinations
    calls = []

    def observed(stores, workspace):
        return [
            item.model_copy(update={"store_audience": None if scope is None else StoreAudience(scope=scope)})
            for item, scope in zip(resolve(stores, workspace), scopes, strict=True)
        ]

    def prepare(path, destinations, preferences, context, *, workspace=None):
        calls.append([item.store_uri for item in destinations])
        return CleanAgentResponse(success=True, craft_path=str(path))

    monkeypatch.setattr(clean, "_resolve_destinations", observed)
    monkeypatch.setattr(clean, "run_clean_agent", prepare)
    result = _cli(ws, "craft", "clean", created["craft_uri"], "--store", _target(ws), "--store", _other(ws))
    assert result.exit_code == 0, result.output
    prepared = json.loads(result.stdout)
    assert len(_fields(Path(prepared["craft_path"]))[0]["evidence"]) == expected
    assert calls == [[_target(ws), _other(ws)]]
    assert len(prepared["destinations"]) == 2


@pytest.mark.parametrize("retryable", [False, True])
def test_partial_publication_keeps_the_approved_copy_and_per_store_progress(ws, tmp_path, monkeypatch, retryable):
    from csp_sdk.errors import PermissionDeniedError, UnavailableError
    from csp_sdk.model.identity import CraftUri

    from csp.workflow import publication
    from csp.workspace.backend_connection import connect_store

    created = _draft(ws, tmp_path)
    monkeypatch.setattr("csp.workflow.clean.run_clean_agent", agent())
    monkeypatch.setattr("csp.workflow.security_auditor.run_audit_agent", _audit)
    prepared = _cli(ws, "craft", "clean", created["craft_uri"], "--store", _target(ws), "--store", _other(ws))
    assert prepared.exit_code == 0, prepared.output
    snapshot = json.loads(prepared.stdout)
    path = Path(snapshot["craft_path"])
    approved = read_revision(path)
    assert _cli(ws, "craft", "audit", str(path)).exit_code == 0
    first = _cli(ws, "craft", "publish", str(path), *_approval(str(path)), "--store", _target(ws))
    assert first.exit_code == 0, first.output
    assert path.exists()
    assert json.loads(first.stdout)["revision"] == approved.digest
    duplicate = _cli(ws, "craft", "publish", str(path), *_approval(str(path)), "--store", _target(ws))
    assert duplicate.exit_code == 1
    assert "already published" in duplicate.output

    publish = publication.publish_revision

    def fail(*args, **kwargs):
        kwargs["before_write"]()
        if retryable:
            raise UnavailableError("connection closed after sending")
        raise PermissionDeniedError("write denied")

    monkeypatch.setattr(publication, "publish_revision", fail)
    second = _cli(ws, "craft", "publish", str(path), *_approval(str(path)), "--store", _other(ws))
    assert second.exit_code == 1
    assert path.exists()
    workspace = Workspace(root=ws)
    record = workspace.craft_scratch_fs_provider().preparation_for(path)
    assert record.outcomes[_target(ws)] == "published"
    assert record.outcomes.get(_other(ws)) == ("unknown" if retryable else None)
    assert read_revision(path).files == approved.files
    monkeypatch.setattr(publication, "publish_revision", publish)
    if retryable:
        reclean = _cli(ws, "craft", "clean", created["craft_uri"], "--store", _other(ws))
        assert reclean.exit_code == 1
        assert "pending publication" in reclean.output
        assert path.exists()
    resumed = _cli(ws, "craft", "publish", str(path), *_approval(str(path)), "--store", _other(ws))
    assert resumed.exit_code == 0, resumed.output
    assert json.loads(resumed.stdout)["revision"] == approved.digest
    assert not path.exists()
    for uri in [_target(ws), _other(ws)]:
        with connect_store(workspace, StoreUri(uri)) as client:
            published = client.fetch(CraftUri(StoreUri(uri), approved.metadata.id)).for_use()
            assert {file.path: file for file in published.files.files} == {
                file.path: file for file in approved.files.files
            }


def _stored(store: Path) -> dict[str, bytes]:
    return {str(path.relative_to(store)): path.read_bytes() for path in sorted(store.rglob("*")) if path.is_file()}


@pytest.mark.parametrize(("conditions_changed", "committed"), [(False, True), (True, True), (True, False)])
def test_recovering_a_pending_publication(ws, tmp_path, monkeypatch, conditions_changed, committed):
    from csp_sdk.client.client import PublisherClient
    from csp_sdk.errors import TransportError

    from csp.ops.results import RETRY_NOTE

    created = _draft(ws, tmp_path)
    monkeypatch.setattr("csp.workflow.clean.run_clean_agent", agent())
    monkeypatch.setattr("csp.workflow.security_auditor.run_audit_agent", _audit)
    prepared = _cli(ws, "craft", "clean", created["craft_uri"], "--store", _target(ws), "--store", _other(ws))
    assert prepared.exit_code == 0, prepared.output
    snapshot = json.loads(prepared.stdout)
    path = snapshot["craft_path"]
    assert _cli(ws, "craft", "audit", path).exit_code == 0
    assert _cli(ws, "craft", "publish", path, *_approval(path), "--store", _target(ws)).exit_code == 0
    publish = PublisherClient.publish
    sent = []

    def lose_acknowledgement(self, *args, **kwargs):
        sent.append(args[0])
        if committed:
            publish(self, *args, **kwargs)
        raise TransportError("acknowledgement was lost")

    monkeypatch.setattr(PublisherClient, "publish", lose_acknowledgement)
    failed = _cli(ws, "craft", "publish", path, *_approval(path), "--store", _other(ws))
    assert failed.exit_code == 1
    value = json.loads(failed.stdout)
    assert value["error"]["code"] == "TransportError"
    (note,) = value["notes"]
    assert note.endswith(RETRY_NOTE)
    assert f"(digest {snapshot['revision']})" in note
    record = Workspace(root=ws).craft_scratch_fs_provider().preparation_for(Path(path))
    assert record.outcomes == {_target(ws): "published", _other(ws): "unknown"}
    other = ws.parent / "stores" / "other"
    if conditions_changed:
        metadata = other / ".csp_store" / "csp_store.json"
        document = json.loads(metadata.read_text())
        document["guidelines"] = "Deployment techniques only"
        metadata.write_text(json.dumps(document))
    stored = _stored(other)

    def counted(self, *args, **kwargs):
        sent.append(args[0])
        return publish(self, *args, **kwargs)

    monkeypatch.setattr(PublisherClient, "publish", counted)
    alias = _other(ws).removesuffix("other") + "Other"
    _resolve_alias(monkeypatch, alias, StoreUri(_other(ws)))
    resent = _cli(ws, "craft", "publish", path, *_approval(path), "--store", alias)
    assert _stored(other) == stored
    assert len(sent) == (1 if conditions_changed else 2)
    assert sent[0].store == StoreUri(_other(ws))
    assert all(uri == sent[0] for uri in sent)
    if committed:
        assert resent.exit_code == 0, resent.output
        assert json.loads(resent.stdout)["revision"] == snapshot["revision"]
        assert not Path(path).exists()
        return

    assert resent.exit_code == 1
    assert "could not be confirmed" in resent.output
    assert "--replace-pending" in resent.output
    args = ("craft", "clean", created["craft_uri"], "--store", _other(ws))
    reclean = _cli(ws, *args)
    assert reclean.exit_code == 1
    assert "pending publication" in reclean.output
    assert read_revision(Path(path)).digest == snapshot["revision"]

    monkeypatch.setattr("csp.workflow.clean.run_clean_agent", agent(_append_review_note))
    replaced = _cli(ws, *args, "--replace-pending")
    assert replaced.exit_code == 0, replaced.output
    fresh = json.loads(replaced.stdout)
    assert fresh["revision"] != snapshot["revision"]
    assert _stored(other) == stored
    stale = _cli(
        ws,
        "craft",
        "publish",
        fresh["craft_path"],
        "--approved-revision",
        snapshot["revision"],
        "--store",
        _other(ws),
    )
    assert stale.exit_code == 1
    assert "differs from the approved revision" in stale.output
    assert _cli(ws, "craft", "audit", fresh["craft_path"]).exit_code == 0
    fresh_path = fresh["craft_path"]
    published = _cli(ws, "craft", "publish", fresh_path, *_approval(fresh_path), "--store", _other(ws))
    assert published.exit_code == 0, published.output
    assert json.loads(published.stdout)["revision"] == fresh["revision"]


def _plain(root: Path, *args: str):  # noqa: ANN202
    """Run the CLI with no identity override, so each store's own identity is used."""
    return runner.invoke(app, ["--workspace", str(root), "--output", "json", *args])


def _recorded(store: Path) -> str:
    return "".join(path.read_text(encoding="utf-8", errors="ignore") for path in store.rglob("*.json"))


class TestStoreIdentity:
    def test_a_file_store_flow_needs_no_override(
        self, ws: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        set_value(Workspace(root=ws), "user_ids", f"{ws.parent / 'stores' / 'team'}={USER}")
        monkeypatch.setattr("csp.workflow.clean.run_clean_agent", agent())
        monkeypatch.setattr("csp.workflow.security_auditor.run_audit_agent", _audit)
        created = _draft(ws, tmp_path)

        cleaned = _plain(ws, "craft", "clean", created["craft_uri"], "--store", _target(ws))
        assert cleaned.exit_code == 0, cleaned.output
        staged = json.loads(cleaned.stdout)
        assert [event["by"] for event in _fields(Path(staged["craft_path"]))[0]["provenance"]] == [USER]
        assert _plain(ws, "craft", "audit", staged["craft_path"]).exit_code == 0
        published = _plain(
            ws, "craft", "publish", staged["craft_path"], *_approval(staged["craft_path"]), "--store", _target(ws)
        )
        assert published.exit_code == 0, published.output

        assert USER in _recorded(ws.parent / "stores" / "team")

    def test_an_unconfigured_store_fails_before_the_agent_runs(
        self, ws: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def forbidden(*args: object, **kwargs: object) -> None:
            pytest.fail("the clean agent ran for a store with no identity")

        config = yaml.safe_load(config_file(ws, "servers.yml").read_text())
        server = Workspace(root=ws).rpc_servers()["local"]
        config["servers"]["local"]["command"] = server.file_command(None)
        write_config(ws, "servers.yml", yaml.safe_dump(config))
        monkeypatch.setattr("csp.workflow.clean.run_clean_agent", forbidden)
        created = _draft(ws, tmp_path)

        result = _plain(ws, "craft", "clean", created["craft_uri"], "--store", _target(ws))

        assert result.exit_code == 1
        assert "csp config set user_ids" in result.output

    def _two_identities(self, ws: Path, other_identity: str) -> Path:
        stores = ws.parent / "stores"
        config = yaml.safe_load((config_file(ws, "servers.yml")).read_text())
        write_config(ws, "servers.yml", yaml.safe_dump(config))
        set_value(Workspace(root=ws), "user_ids", f"{stores / 'team'}={USER}")
        set_value(Workspace(root=ws), "user_ids", f"{stores / 'other'}={other_identity}")
        _register(ws, StoreUri(_other(ws)))
        return stores

    def test_a_draft_is_not_cleaned_once_for_destinations_with_different_identities(
        self, ws: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._two_identities(ws, "github.com/bob")

        def forbidden(*args: object, **kwargs: object) -> None:
            pytest.fail("the clean agent ran for destinations that need different copies")

        monkeypatch.setattr("csp.workflow.clean.run_clean_agent", forbidden)
        created = _draft(ws, tmp_path)

        result = _plain(ws, "craft", "clean", created["craft_uri"], "--store", _target(ws), "--store", _other(ws))

        assert result.exit_code == 1
        message = json.loads(result.stdout)["error"]
        assert "github.com/alice" in message and "github.com/bob" in message
        assert "clean the draft for one destination at a time" in message
        assert _craft_runs(ws) == []

    def test_one_draft_is_cleaned_separately_and_published_as_each_stores_identity(
        self, ws: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        stores = self._two_identities(ws, "github.com/bob")
        monkeypatch.setattr("csp.workflow.clean.run_clean_agent", agent())
        monkeypatch.setattr("csp.workflow.security_auditor.run_audit_agent", _audit)
        created = _draft(ws, tmp_path)

        revisions = {}
        for store, author in ((_target(ws), USER), (_other(ws), "github.com/bob")):
            cleaned = _plain(ws, "craft", "clean", created["craft_uri"], "--store", store)
            assert cleaned.exit_code == 0, cleaned.output
            staged = json.loads(cleaned.stdout)
            assert [e["by"] for e in _fields(Path(staged["craft_path"]))[0]["provenance"]] == [author]
            assert _plain(ws, "craft", "audit", staged["craft_path"]).exit_code == 0
            result = _plain(
                ws, "craft", "publish", staged["craft_path"], *_approval(staged["craft_path"]), "--store", store
            )
            assert result.exit_code == 0, result.output
            revisions[store] = staged["revision"]

        assert revisions[_target(ws)] != revisions[_other(ws)]
        assert USER in _recorded(stores / "team")
        assert "github.com/bob" in _recorded(stores / "other")
        assert "github.com/bob" not in _recorded(stores / "team")

    def test_destinations_with_one_identity_share_one_cleaned_copy(
        self, ws: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._two_identities(ws, USER)
        monkeypatch.setattr("csp.workflow.clean.run_clean_agent", agent())
        monkeypatch.setattr("csp.workflow.security_auditor.run_audit_agent", _audit)
        created = _draft(ws, tmp_path)

        cleaned = _plain(ws, "craft", "clean", created["craft_uri"], "--store", _target(ws), "--store", _other(ws))

        assert cleaned.exit_code == 0, cleaned.output
        staged = json.loads(cleaned.stdout)
        assert [e["by"] for e in _fields(Path(staged["craft_path"]))[0]["provenance"]] == [USER]
        assert _plain(ws, "craft", "audit", staged["craft_path"]).exit_code == 0
        for store in (_target(ws), _other(ws)):
            result = _plain(
                ws, "craft", "publish", staged["craft_path"], *_approval(staged["craft_path"]), "--store", store
            )
            assert result.exit_code == 0, result.output


def _draft_with_unknown_field(ws: Path, tmp_path: Path) -> tuple[dict, str]:
    folder = tmp_path / "authored"
    (folder / "references").mkdir(parents=True)
    fields = {**FIELDS, "x-team": {"owner": "ops"}, "tags": ["retries"]}
    (folder / "CRAFT.md").write_text(f"---\n{yaml.safe_dump(fields, sort_keys=False)}---\n{BODY}", encoding="utf-8")
    (folder / "references" / "notes.md").write_text("Related notes.\n", encoding="utf-8")
    result = _cli(ws, "craft", "create", str(folder))
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout), result.stderr


def test_unknown_fields_are_hidden_from_cleaning_and_saved_back(ws, tmp_path, monkeypatch):
    created, created_warning = _draft_with_unknown_field(ws, tmp_path)
    assert "1 unknown metadata field saved unchanged in the draft store" in created_warning
    seen = []

    def edit(craft_path: Path, preferences: Path) -> None:
        fields, body = _fields(craft_path)
        seen.append(list(fields))
        fields["description"] = "Bounded exponential backoff for transient API failures."
        (craft_path / "CRAFT.md").write_text(f"---\n{yaml.safe_dump(fields, sort_keys=False)}---\n{body}")
        _generalize_host(craft_path, preferences)

    monkeypatch.setattr("csp.workflow.clean.run_clean_agent", agent(edit))
    monkeypatch.setattr("csp.workflow.security_auditor.run_audit_agent", _audit)
    cleaned = _cli(ws, "craft", "clean", created["craft_uri"], "--store", _target(ws))
    assert cleaned.exit_code == 0, cleaned.output
    staged = json.loads(cleaned.stdout)
    assert "x-team" not in seen[0]
    assert staged["warnings"] == [
        "1 unknown metadata field kept unchanged; the clean agent did not see them and their audience cannot be checked"
    ]
    fields, _ = _fields(Path(staged["craft_path"]))
    assert fields["x-team"] == {"owner": "ops"}
    assert fields["description"].startswith("Bounded")

    assert _cli(ws, "craft", "audit", staged["craft_path"]).exit_code == 0
    published = _cli(
        ws, "craft", "publish", staged["craft_path"], *_approval(staged["craft_path"]), "--store", _target(ws)
    )
    assert published.exit_code == 0, published.output
    assert json.loads(published.stdout)["revision"] == staged["revision"]
    assert f"1 unknown metadata field published unchanged to {_target(ws)}" in published.stderr


def test_clean_agent_cannot_add_unknown_fields(ws, tmp_path, monkeypatch):
    created = _draft(ws, tmp_path)

    def add(craft_path: Path, _preferences: Path) -> None:
        fields, body = _fields(craft_path)
        fields["x-note"] = "added"
        (craft_path / "CRAFT.md").write_text(f"---\n{yaml.safe_dump(fields, sort_keys=False)}---\n{body}")

    monkeypatch.setattr("csp.workflow.clean.run_clean_agent", agent(add))
    result = _cli(ws, "craft", "clean", created["craft_uri"], "--store", _target(ws))
    assert result.exit_code == 1, result.output
    assert "added unknown metadata fields" in result.output
    assert _craft_runs(ws) == []


class TestRevision:
    """csp craft clean --path --base: your edit of a published craft is staged as its next revision."""

    @staticmethod
    def _fetch(ws: Path, uri: str, digest: str, tmp_path: Path, name: str = "edit") -> tuple[Path, str]:
        shown = _cli(ws, "craft", "show", uri, "--file", "references/notes.md")
        assert shown.exit_code == 0, shown.output
        craft_id = uri.rsplit("#", 1)[1]
        folder = tmp_path / name
        shutil.copytree(ws / ".cache" / "crafts" / craft_id / "revisions" / digest.removeprefix("sha256:"), folder)
        return folder, json.loads(shown.stdout)["index_digest"]

    @staticmethod
    def _edit(folder: Path, text: str = "Edited notes.\n") -> None:
        (folder / "references" / "notes.md").write_text(text, encoding="utf-8")

    def _clean(self, ws: Path, folder: Path, uri: str, digest: str, *extra: str):  # noqa: ANN202
        return _cli(
            ws,
            "craft",
            "clean",
            "--path",
            str(folder),
            "--base",
            f"{uri}@{digest}",
            *(extra or ("--store", _target(ws))),
        )

    def test_edited_craft_is_cleaned_audited_and_updated_in_its_own_store(
        self, ws: Path, tmp_path: Path, published: tuple[str, str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        uri, digest = published
        folder, index_digest = self._fetch(ws, uri, digest, tmp_path)
        self._edit(folder)
        monkeypatch.setattr("csp.workflow.clean.run_clean_agent", agent())
        monkeypatch.setattr("csp.workflow.security_auditor.run_audit_agent", _audit)

        result = self._clean(ws, folder, uri, digest)

        assert result.exit_code == 0, f"{result.output} {result.exception}"
        staged = json.loads(result.stdout)
        assert staged["changed_files"] == ["references/notes.md"]
        assert "source_uri" not in staged
        assert [item["store_uri"] for item in staged["destinations"]] == [_target(ws)]
        path = Path(staged["craft_path"])
        assert (path / "references" / "notes.md").read_text() == "Edited notes.\n"
        fields, _ = _fields(path)
        assert [event["action"] for event in fields["provenance"]] == ["created", "revised", "revised"]
        assert fields["provenance"][-1]["parent"] == digest
        assert fields["provenance"][-1]["by"] == USER

        assert _cli(ws, "craft", "audit", str(path)).exit_code == 0
        updated = _cli(
            ws,
            "craft",
            "update",
            uri,
            "--path",
            str(path),
            *_approval(str(path)),
            "--expected-index-digest",
            index_digest,
        )
        assert updated.exit_code == 0, updated.output
        assert json.loads(updated.stdout)["revision"] == staged["revision"]
        assert staged["revision"] != digest

    def test_store_revised_since_the_fetch_is_not_overwritten(
        self, ws: Path, tmp_path: Path, published: tuple[str, str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        uri, digest = published
        mine, index_digest = self._fetch(ws, uri, digest, tmp_path, "mine")
        theirs, _ = self._fetch(ws, uri, digest, tmp_path, "theirs")
        self._edit(mine, "My notes.\n")
        self._edit(theirs, "Their notes.\n")
        monkeypatch.setattr("csp.workflow.clean.run_clean_agent", agent())
        monkeypatch.setattr("csp.workflow.security_auditor.run_audit_agent", _audit)
        first = json.loads(self._clean(ws, theirs, uri, digest).stdout)
        assert _cli(ws, "craft", "audit", first["craft_path"]).exit_code == 0
        published_first = _cli(
            ws,
            "craft",
            "update",
            uri,
            "--path",
            first["craft_path"],
            *_approval(first["craft_path"]),
            "--expected-index-digest",
            index_digest,
        )
        assert published_first.exit_code == 0, published_first.output
        second = json.loads(self._clean(ws, mine, uri, digest).stdout)
        assert _cli(ws, "craft", "audit", second["craft_path"]).exit_code == 0

        result = _cli(
            ws,
            "craft",
            "update",
            uri,
            "--path",
            second["craft_path"],
            *_approval(second["craft_path"]),
            "--expected-index-digest",
            index_digest,
        )

        assert result.exit_code == 1

    def test_whole_craft_is_cleaned_for_a_public_destination_when_only_a_supporting_file_changed(
        self, ws: Path, tmp_path: Path, published: tuple[str, str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import csp.workflow.clean as clean

        uri, digest = published
        folder, _ = self._fetch(ws, uri, digest, tmp_path)
        self._edit(folder)
        resolve = clean._resolve_destinations

        def public(stores, workspace):  # noqa: ANN001, ANN202
            return [
                item.model_copy(update={"store_audience": StoreAudience(scope="public")})
                for item in resolve(stores, workspace)
            ]

        monkeypatch.setattr(clean, "_resolve_destinations", public)
        monkeypatch.setattr(clean, "run_clean_agent", agent(_generalize_host))

        result = self._clean(ws, folder, uri, digest)

        assert result.exit_code == 0, result.output
        staged = json.loads(result.stdout)
        _, body = _fields(Path(staged["craft_path"]))
        assert "build.corp.example" not in body
        assert "your build server" in body
        assert staged["changed_files"] == ["CRAFT.md", "references/notes.md"]

    def test_unknown_field_added_in_the_edit_is_refused(
        self, ws: Path, tmp_path: Path, published: tuple[str, str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        uri, digest = published
        folder, _ = self._fetch(ws, uri, digest, tmp_path)
        fields, body = _fields(folder)
        fields["x-team"] = {"owner": "ops"}
        (folder / "CRAFT.md").write_text(f"---\n{yaml.safe_dump(fields, sort_keys=False)}---\n{body}")
        monkeypatch.setattr("csp.workflow.clean.run_clean_agent", agent())

        result = self._clean(ws, folder, uri, digest)

        assert result.exit_code == 1
        assert "changes unknown metadata field" in result.output

    @staticmethod
    def _publish_with_unknown_field(ws: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[str, str]:
        created, _ = _draft_with_unknown_field(ws, tmp_path)
        monkeypatch.setattr("csp.workflow.clean.run_clean_agent", agent())
        monkeypatch.setattr("csp.workflow.security_auditor.run_audit_agent", _audit)
        staged = json.loads(_cli(ws, "craft", "clean", created["craft_uri"], "--store", _target(ws)).stdout)
        assert _cli(ws, "craft", "audit", staged["craft_path"]).exit_code == 0
        digest = json.loads(
            _cli(
                ws, "craft", "publish", staged["craft_path"], *_approval(staged["craft_path"]), "--store", _target(ws)
            ).stdout
        )["revision"]
        return f"{_target(ws)}#{created['index']['id']}", digest

    def test_unknown_field_removed_in_the_edit_is_restored_from_the_base(
        self, ws: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        uri, digest = self._publish_with_unknown_field(ws, tmp_path, monkeypatch)
        folder, _ = self._fetch(ws, uri, digest, tmp_path)
        fields, body = _fields(folder)
        assert "x-team" in fields
        del fields["x-team"]
        (folder / "CRAFT.md").write_text(f"---\n{yaml.safe_dump(fields, sort_keys=False)}---\n{body}")
        self._edit(folder)

        result = self._clean(ws, folder, uri, digest)

        assert result.exit_code == 0, result.output
        staged = json.loads(result.stdout)
        assert _fields(Path(staged["craft_path"]))[0]["x-team"] == {"owner": "ops"}

    def test_staged_copy_holds_known_fields_and_clean_restores_the_rest(
        self, ws: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        uri, digest = self._publish_with_unknown_field(ws, tmp_path, monkeypatch)
        shown = json.loads(_cli(ws, "craft", "show", uri, "--file", "references/notes.md").stdout)

        staged = _cli(ws, "craft", "stage", f"{uri}@{digest}")

        assert staged.exit_code == 0, staged.output
        report = json.loads(staged.stdout)
        assert report["base"] == f"{uri}@{digest}"
        assert report["index_digest"] == shown["index_digest"]
        assert report["index"] == shown["index"]
        assert "1 unknown metadata field held back" in staged.stderr
        folder = Path(report["craft_path"])
        assert folder.is_relative_to((ws / ".scratch" / "crafts").resolve())
        assert "x-team" not in _fields(folder)[0]
        assert not (folder / "craft_manifest.json").exists()
        assert (folder / "references" / "notes.md").read_text() == "Related notes.\n"

        self._edit(folder)
        cleaned = self._clean(ws, folder, uri, digest)

        assert cleaned.exit_code == 0, cleaned.output
        path = Path(json.loads(cleaned.stdout)["craft_path"])
        assert _fields(path)[0]["x-team"] == {"owner": "ops"}
        assert _cli(ws, "craft", "audit", str(path)).exit_code == 0
        updated = _cli(
            ws,
            "craft",
            "update",
            uri,
            "--path",
            str(path),
            *_approval(str(path)),
            "--expected-index-digest",
            report["index_digest"],
        )
        assert updated.exit_code == 0, updated.output

    def test_successful_update_retires_its_working_copy_so_the_next_stage_starts_from_the_new_revision(
        self, ws: Path, tmp_path: Path, published: tuple[str, str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        uri, digest = published
        monkeypatch.setattr("csp.workflow.clean.run_clean_agent", agent())
        monkeypatch.setattr("csp.workflow.security_auditor.run_audit_agent", _audit)
        report = json.loads(_cli(ws, "craft", "stage", f"{uri}@{digest}").stdout)
        folder = Path(report["craft_path"])
        self._edit(folder)
        staged = json.loads(self._clean(ws, folder, uri, digest).stdout)
        assert _cli(ws, "craft", "audit", staged["craft_path"]).exit_code == 0

        updated = _cli(
            ws,
            "craft",
            "update",
            uri,
            "--path",
            staged["craft_path"],
            *_approval(staged["craft_path"]),
            "--expected-index-digest",
            report["index_digest"],
        )

        assert updated.exit_code == 0, updated.output
        assert "removed the outdated working copy" in updated.stderr
        assert not folder.exists()
        restaged = _cli(ws, "craft", "stage", f"{uri}@{staged['revision']}")
        assert restaged.exit_code == 0, restaged.output
        assert json.loads(restaged.stdout)["base"] == f"{uri}@{staged['revision']}"

    def test_failed_update_keeps_the_working_copy(
        self, ws: Path, tmp_path: Path, published: tuple[str, str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        uri, digest = published
        monkeypatch.setattr("csp.workflow.clean.run_clean_agent", agent())
        monkeypatch.setattr("csp.workflow.security_auditor.run_audit_agent", _audit)
        report = json.loads(_cli(ws, "craft", "stage", f"{uri}@{digest}").stdout)
        folder = Path(report["craft_path"])
        self._edit(folder)
        staged = json.loads(self._clean(ws, folder, uri, digest).stdout)
        assert _cli(ws, "craft", "audit", staged["craft_path"]).exit_code == 0

        updated = _cli(
            ws,
            "craft",
            "update",
            uri,
            "--path",
            staged["craft_path"],
            *_approval(staged["craft_path"]),
            "--expected-index-digest",
            "sha256:" + "0" * 64,
        )

        assert updated.exit_code != 0
        assert (folder / "references" / "notes.md").read_text() == "Edited notes.\n"

    def test_staging_again_keeps_an_edited_copy_until_it_is_replaced(
        self, ws: Path, tmp_path: Path, published: tuple[str, str]
    ) -> None:
        uri, digest = published
        first = _cli(ws, "craft", "stage", f"{uri}@{digest}")
        assert first.exit_code == 0, first.output
        folder = Path(json.loads(first.stdout)["craft_path"])
        self._edit(folder)

        again = _cli(ws, "craft", "stage", f"{uri}@{digest}")

        assert again.exit_code == 1
        assert "already exists" in again.output
        assert f"staged from {uri}@{digest}" in again.output
        assert (folder / "references" / "notes.md").read_text() == "Edited notes.\n"

        replaced = _cli(ws, "craft", "stage", f"{uri}@{digest}", "--replace")

        assert replaced.exit_code == 0, replaced.output
        fresh = Path(json.loads(replaced.stdout)["craft_path"])
        assert fresh != folder and not folder.exists()
        assert (fresh / "references" / "notes.md").read_text() == "Related notes.\n"

    def test_cleaning_a_staged_copy_prepares_it_in_its_own_run(
        self, ws: Path, tmp_path: Path, published: tuple[str, str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        uri, digest = published
        folder = Path(json.loads(_cli(ws, "craft", "stage", f"{uri}@{digest}").stdout)["craft_path"])
        self._edit(folder)
        monkeypatch.setattr("csp.workflow.clean.run_clean_agent", agent())

        result = self._clean(ws, folder, uri, digest)

        assert result.exit_code == 0, f"{result.output} {result.exception}"
        assert Path(json.loads(result.stdout)["craft_path"]) == folder
        assert (folder.parent / "base").is_file() and (folder.parent / "preparation.json").is_file()
        assert (folder / "references" / "notes.md").read_text() == "Edited notes.\n"
        assert len(_craft_runs(ws)) == 1

    def test_cleaning_again_after_a_further_edit_records_one_revised_event(
        self, ws: Path, tmp_path: Path, published: tuple[str, str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        uri, digest = published
        report = json.loads(_cli(ws, "craft", "stage", f"{uri}@{digest}").stdout)
        folder = Path(report["craft_path"])
        monkeypatch.setattr("csp.workflow.clean.run_clean_agent", agent())
        monkeypatch.setattr("csp.workflow.security_auditor.run_audit_agent", _audit)
        self._edit(folder)
        first = json.loads(self._clean(ws, folder, uri, digest).stdout)
        self._edit(Path(first["craft_path"]), "Edited notes, then edited again.\n")

        result = self._clean(ws, folder, uri, digest)

        assert result.exit_code == 0, f"{result.output} {result.exception}"
        second = json.loads(result.stdout)
        assert second["changed_files"] == ["references/notes.md"]
        path = Path(second["craft_path"])
        fields, _ = _fields(path)
        assert [event["action"] for event in fields["provenance"]] == ["created", "revised", "revised"]
        assert fields["provenance"][-1]["parent"] == digest
        assert _cli(ws, "craft", "audit", str(path)).exit_code == 0
        updated = _cli(
            ws,
            "craft",
            "update",
            uri,
            "--path",
            str(path),
            *_approval(str(path)),
            "--expected-index-digest",
            report["index_digest"],
        )
        assert updated.exit_code == 0, updated.output

    def test_cleaning_again_after_reverting_every_edit_is_refused(
        self, ws: Path, tmp_path: Path, published: tuple[str, str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        uri, digest = published
        folder = Path(json.loads(_cli(ws, "craft", "stage", f"{uri}@{digest}").stdout)["craft_path"])
        monkeypatch.setattr("csp.workflow.clean.run_clean_agent", agent())
        self._edit(folder)
        first = json.loads(self._clean(ws, folder, uri, digest).stdout)
        self._edit(Path(first["craft_path"]), "Related notes.\n")

        result = self._clean(ws, folder, uri, digest)

        assert result.exit_code == 1
        assert "no changes" in result.output

    def test_a_failed_clean_gives_back_the_staged_copy_as_edited(
        self, ws: Path, tmp_path: Path, published: tuple[str, str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        uri, digest = published
        folder = Path(json.loads(_cli(ws, "craft", "stage", f"{uri}@{digest}").stdout)["craft_path"])
        self._edit(folder)

        def failing(path, destinations, preferences, context, *, workspace=None):  # noqa: ANN001, ANN202
            (Path(path) / "references" / "notes.md").write_text("half cleaned\n")
            raise RuntimeError("agent failed")

        monkeypatch.setattr("csp.workflow.clean.run_clean_agent", failing)

        result = self._clean(ws, folder, uri, digest)

        assert result.exit_code == 1
        assert (folder / "references" / "notes.md").read_text() == "Edited notes.\n"
        assert (folder.parent / "base").is_file() and not (folder.parent / "preparation.json").exists()
        assert len(_craft_runs(ws)) == 1

    def test_stage_needs_a_pinned_revision(self, tmp_path: Path) -> None:
        craft_id = new_craft_id()
        for store in (StoreUri.from_path(tmp_path / "store"), Workspace(root=tmp_path).draft_store_fs_provider().uri()):
            unpinned = _cli(tmp_path, "craft", "stage", f"{store}#{craft_id}")
            assert unpinned.exit_code == 1
            assert "pinned CraftUri" in unpinned.output

    def test_staged_draft_is_edited_cleaned_and_updated_without_an_agent(
        self, ws: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        created = _draft(ws, tmp_path)
        drafts = str(Workspace(root=ws).draft_store_fs_provider().uri())

        def unused(*_args, **_kwargs):  # noqa: ANN002, ANN003, ANN202
            raise AssertionError("a draft edit runs no agent")

        monkeypatch.setattr("csp.workflow.clean.run_clean_agent", unused)
        monkeypatch.setattr("csp.workflow.security_auditor.run_audit_agent", unused)

        staged = _cli(ws, "craft", "stage", f"{created['craft_uri']}@{created['revision']}")

        assert staged.exit_code == 0, staged.output
        report = json.loads(staged.stdout)
        assert report["base"] == f"{created['craft_uri']}@{created['revision']}"
        assert report["index_digest"] == created["index_digest"]
        folder = Path(report["craft_path"])
        assert not (folder / "craft_manifest.json").exists()
        assert (folder / "references" / "notes.md").read_text() == "Related notes.\n"

        self._edit(folder)
        cleaned = _cli(ws, "craft", "clean", "--path", str(folder), "--base", report["base"], "--store", drafts)
        assert cleaned.exit_code == 0, f"{cleaned.output} {cleaned.exception}"
        prepared = json.loads(cleaned.stdout)
        updated = _cli(
            ws,
            "craft",
            "update",
            created["craft_uri"],
            "--path",
            prepared["craft_path"],
            "--approved-revision",
            prepared["revision"],
            "--expected-index-digest",
            report["index_digest"],
        )

        assert updated.exit_code == 0, updated.output
        assert json.loads(updated.stdout)["index"]["default_revision_digest"] == prepared["revision"]
        assert not folder.exists()
        restaged = _cli(ws, "craft", "stage", f"{created['craft_uri']}@{prepared['revision']}")
        assert restaged.exit_code == 0, restaged.output
        assert (Path(json.loads(restaged.stdout)["craft_path"]) / "references" / "notes.md").read_text() == (
            "Edited notes.\n"
        )

    def test_a_discarded_draft_is_not_staged(self, ws: Path, tmp_path: Path) -> None:
        created = _draft(ws, tmp_path)
        _discard(ws, created)

        result = _cli(ws, "craft", "stage", f"{created['craft_uri']}@{created['revision']}")

        assert result.exit_code == 1
        assert "was discarded" in result.output

    def test_a_draft_discarded_while_it_is_fetched_is_not_staged(
        self, ws: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from csp.ops import verified_fetch as module
        from csp.workflow.publication import deprecate

        created = _draft(ws, tmp_path)
        fetch = module.verified_fetch

        def discard_before_the_content(*args, files=None, **kwargs):  # noqa: ANN002, ANN003, ANN202
            if files is not None:
                deprecate(
                    Workspace(root=ws),
                    created["craft_uri"],
                    expected_index_digest=created["index_digest"],
                    reason="Not useful",
                )
            return fetch(*args, files=files, **kwargs)

        monkeypatch.setattr(module, "verified_fetch", discard_before_the_content)

        result = _cli(ws, "craft", "stage", f"{created['craft_uri']}@{created['revision']}")

        assert result.exit_code == 1
        assert "was discarded" in result.output
        assert _craft_runs(ws) == []

    def test_a_revoked_draft_revision_is_not_staged(self, ws: Path, tmp_path: Path) -> None:
        created = _draft(ws, tmp_path)
        pinned = f"{created['craft_uri']}@{created['revision']}"
        revoked = _cli(
            ws,
            "craft",
            "revisions",
            "revoke",
            pinned,
            "--expected-index-digest",
            created["index_digest"],
            "--reason",
            "Wrong steps",
        )
        assert revoked.exit_code == 0, revoked.output

        result = _cli(ws, "craft", "stage", pinned)

        assert result.exit_code == 1
        assert "revoked" in result.output.lower()
        assert _craft_runs(ws) == []

    def test_edit_of_a_craft_in_another_store_records_its_source(
        self, ws: Path, tmp_path: Path, published: tuple[str, str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        uri, digest = published
        folder, _ = self._fetch(ws, uri, digest, tmp_path)
        self._edit(folder)
        monkeypatch.setattr("csp.workflow.clean.run_clean_agent", agent())

        result = self._clean(ws, folder, uri, digest, "--store", _other(ws))

        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout)["source_uri"] == f"{uri}@{digest}"

    def test_folder_without_changes_is_refused(
        self, ws: Path, tmp_path: Path, published: tuple[str, str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        uri, digest = published
        folder, _ = self._fetch(ws, uri, digest, tmp_path)
        monkeypatch.setattr("csp.workflow.clean.run_clean_agent", agent())

        result = self._clean(ws, folder, uri, digest)

        assert result.exit_code == 1
        assert "no changes" in result.output

    def test_folder_of_another_craft_is_refused(
        self, ws: Path, tmp_path: Path, published: tuple[str, str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        uri, digest = published
        folder, _ = self._fetch(ws, uri, digest, tmp_path)
        craft_id = uri.rsplit("#", 1)[1]
        other_id = craft_id[:-1] + ("a" if craft_id[-1] != "a" else "b")
        document = folder / "CRAFT.md"
        document.write_text(document.read_text().replace(craft_id, other_id))
        monkeypatch.setattr("csp.workflow.clean.run_clean_agent", agent())

        result = self._clean(ws, folder, uri, digest)

        assert result.exit_code == 1
        assert f"not {craft_id}" in result.output

    def test_base_must_be_pinned(self, tmp_path: Path) -> None:
        store = str(StoreUri.from_path(tmp_path / "store"))
        base = f"{store}#{new_craft_id()}"
        result = _cli(tmp_path, "craft", "clean", "--path", str(tmp_path / "copy"), "--base", base, "--store", store)

        assert result.exit_code == 1
        assert "the base of an edited folder must be a pinned CraftUri" in result.output

    def test_an_edit_of_its_own_store_is_cleaned_for_that_store_alone(
        self, ws: Path, tmp_path: Path, published: tuple[str, str]
    ) -> None:
        uri, digest = published
        folder, _ = self._fetch(ws, uri, digest, tmp_path)
        self._edit(folder)

        result = self._clean(ws, folder, uri, digest, "--store", _target(ws), "--store", _other(ws))

        assert result.exit_code == 1
        assert "that store alone" in result.output

    @pytest.mark.parametrize(
        ("arguments", "message"),
        [
            (["--path", "folder"], "--path and --base go together"),
            (["--base", "uri@sha256:x"], "give a CraftUri, or --path with --base"),
            (["uri", "--path", "folder", "--base", "uri@sha256:x"], "give a CraftUri, or --path with --base"),
            ([], "give a CraftUri, or --path with --base"),
        ],
    )
    def test_path_and_base_go_together_in_place_of_a_craft_uri(
        self, tmp_path: Path, arguments: list[str], message: str
    ) -> None:
        result = _cli(tmp_path, "craft", "clean", *arguments, "--store", str(StoreUri.from_path(tmp_path / "store")))

        assert result.exit_code == 2
        assert message in result.output

    @staticmethod
    def _draft_copy(ws: Path, tmp_path: Path) -> tuple[dict, Path, str]:
        created = _draft(ws, tmp_path)
        folder = tmp_path / "draft-edit"
        for name, content in _draft_files(ws, created).items():
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / name).write_bytes(content)
        return created, folder, str(Workspace(root=ws).draft_store_fs_provider().uri())

    def test_edited_draft_is_cleaned_without_the_agent_and_updated_without_an_audit(
        self, ws: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        created, folder, drafts = self._draft_copy(ws, tmp_path)
        self._edit(folder)

        def unused(*_args, **_kwargs):  # noqa: ANN002, ANN003, ANN202
            raise AssertionError("a draft edit runs no agent")

        monkeypatch.setattr("csp.workflow.clean.run_clean_agent", unused)
        monkeypatch.setattr("csp.workflow.security_auditor.run_audit_agent", unused)

        result = self._clean(ws, folder, created["craft_uri"], created["revision"], "--store", drafts)

        assert result.exit_code == 0, f"{result.output} {result.exception}"
        staged = json.loads(result.stdout)
        assert staged["changed_files"] == ["references/notes.md"]
        assert [item["store_uri"] for item in staged["destinations"]] == [drafts]
        assert "draft_uri" not in staged and "source_uri" not in staged
        path = Path(staged["craft_path"])
        fields, _ = _fields(path)
        assert [event["action"] for event in fields["provenance"]] == ["created", "revised"]
        assert fields["provenance"][-1]["parent"] == created["revision"]
        assert fields["provenance"][-1]["by"] == fields["provenance"][0]["by"]

        updated = _cli(
            ws,
            "craft",
            "update",
            created["craft_uri"],
            "--path",
            str(path),
            "--approved-revision",
            staged["revision"],
            "--expected-index-digest",
            created["index_digest"],
        )

        assert updated.exit_code == 0, updated.output
        report = json.loads(updated.stdout)
        assert report["revision"] == staged["revision"]
        assert report["index"]["default_revision_digest"] == staged["revision"]

    def test_publishing_an_edited_draft_keeps_one_created_event_by_the_publisher(
        self, ws: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        created, folder, drafts = self._draft_copy(ws, tmp_path)
        self._edit(folder)
        monkeypatch.setattr("csp.workflow.clean.run_clean_agent", agent())
        edit = self._clean(ws, folder, created["craft_uri"], created["revision"], "--store", drafts)
        assert edit.exit_code == 0, edit.output
        staged = json.loads(edit.stdout)
        events = _fields(Path(staged["craft_path"]))[0]["provenance"]
        assert [event["action"] for event in events] == ["created", "revised"]
        updated = _cli(
            ws,
            "craft",
            "update",
            created["craft_uri"],
            "--path",
            staged["craft_path"],
            "--approved-revision",
            staged["revision"],
            "--expected-index-digest",
            created["index_digest"],
        )
        assert updated.exit_code == 0, updated.output

        cleaned = _cli(ws, "craft", "clean", created["craft_uri"], "--store", _target(ws))

        assert cleaned.exit_code == 0, cleaned.output
        shared = json.loads(cleaned.stdout)
        path = Path(shared["craft_path"])
        assert shared["changed_files"] == []
        assert shared["revision"] != staged["revision"]
        assert _fields(path)[0]["provenance"] == [{**events[0], "by": USER}]
        assert (path / "references" / "notes.md").read_text(encoding="utf-8") == "Edited notes.\n"

    def test_edited_draft_is_cleaned_for_the_draft_store_alone(
        self, ws: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        created, folder, drafts = self._draft_copy(ws, tmp_path)
        self._edit(folder)
        monkeypatch.setattr("csp.workflow.clean.run_clean_agent", agent())

        for stores in (("--store", _target(ws)), ("--store", drafts, "--store", _target(ws))):
            result = self._clean(ws, folder, created["craft_uri"], created["revision"], *stores)

            assert result.exit_code == 1
            assert "cleaned for the draft store alone" in result.output

    def test_only_an_edited_draft_is_cleaned_for_the_draft_store(
        self, ws: Path, tmp_path: Path, published: tuple[str, str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        uri, digest = published
        folder, _ = self._fetch(ws, uri, digest, tmp_path)
        self._edit(folder)
        drafts = str(Workspace(root=ws).draft_store_fs_provider().uri())
        created = _draft(ws, tmp_path / "second")
        monkeypatch.setattr("csp.workflow.clean.run_clean_agent", agent())

        edited = self._clean(ws, folder, uri, digest, "--store", drafts)
        whole = _cli(ws, "craft", "clean", created["craft_uri"], "--store", drafts)

        for result in (edited, whole):
            assert result.exit_code == 1
            assert "only an edited copy of a draft is cleaned for the draft store" in result.output

    def test_copying_a_craft_to_its_own_store_is_still_refused(self, ws: Path, published: tuple[str, str]) -> None:
        result = _cli(ws, "craft", "clean", published[0], "--store", _target(ws))

        assert result.exit_code == 1
        assert "other than the source store" in result.output


class TestRefusedShowStillReportsPublication:
    """A revoked or audit-blocked craft is refused, but its lifecycle can still change."""

    def test_a_revoked_default_revision_can_be_restored(self, ws: Path, published: tuple[str, str]) -> None:
        uri, digest = published
        before = json.loads(_cli(ws, "craft", "show", uri, "--file", "references/notes.md").stdout)
        revoked = _cli(
            ws,
            "craft",
            "revisions",
            "revoke",
            f"{uri}@{digest}",
            "--expected-index-digest",
            before["index_digest"],
            "--reason",
            "Leaked a host name",
        )
        assert revoked.exit_code == 0, revoked.output

        refused = _cli(ws, "craft", "show", uri, "--file", "references/notes.md")

        assert refused.exit_code == 1
        failure = json.loads(refused.stdout)["errors"][0]["error"]
        assert failure["code"] == "Revoked"
        assert failure["default_revision_digest"] == digest
        assert failure["resource"] == {"kind": "revision"}

        inventory = _cli(ws, "craft", "list", uri.split("#")[0], "--all-pages")
        assert inventory.exit_code == 0, inventory.output
        entry = next(entry for entry in json.loads(inventory.stdout)["crafts"] if entry["uri"] == uri)
        assert entry["revision"]["digest"] == digest
        assert entry["default_revision_revoked"] is True

        pinned = _cli(ws, "craft", "show", f"{uri}@{digest}", "--preview", "--file", "CRAFT.md")
        assert pinned.exit_code == 1
        report = json.loads(pinned.stdout)
        assert report["error"]["code"] == "Revoked"
        assert report["index_digest"] == json.loads(revoked.stdout)["index_digest"]
        assert report["index"]["revisions"][digest]["revoked"] is not None
        cleared = _cli(
            ws,
            "craft",
            "revisions",
            "unrevoke",
            f"{uri}@{digest}",
            "--expected-index-digest",
            report["index_digest"],
            "--reason",
            "Review complete",
        )
        assert cleared.exit_code == 0, cleared.output
        assert _cli(ws, "craft", "show", uri, "--file", "references/notes.md").exit_code == 0

    def test_an_audit_blocked_craft_can_be_deprecated(
        self, ws: Path, published: tuple[str, str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from csp.workflow.audit import AuditRequiredError

        def blocked(_ws, _report) -> None:  # noqa: ANN001
            raise AuditRequiredError("blocked")

        uri, _ = published
        monkeypatch.setattr("csp.workflow.audit.require_audited_fetch", blocked)

        refused = _cli(ws, "craft", "show", uri, "--file", "references/notes.md")

        assert refused.exit_code == 1
        report = json.loads(refused.stdout)
        assert report["error"] == "audit_blocked"
        deprecated = _cli(
            ws, "craft", "deprecate", uri, "--expected-index-digest", report["index_digest"], "--reason", "Unsafe"
        )
        assert deprecated.exit_code == 0, deprecated.output


def _planted_draft(ws: Path, tmp_path: Path) -> dict:
    """A draft with secrets and private values in its body, a supporting file and a saved preference."""
    acquire = "Ask the user for their build server hostname"
    created = _draft(
        ws,
        tmp_path,
        body=(
            "Open jira.acme.internal and mail jane.doe@acme.com from {{csp_pref.build_host}}.\n"
            f"export GITHUB_TOKEN={PLANTED_TOKEN}\n"
            "Run /Users/jdoe/bin/deploy with password=Hunter2024!\n"
        ),
        notes="Escalate to jane.doe@acme.com.\n",
        preferences=[{"key": "build_host", "acquire": acquire}],
    )
    Workspace(root=ws).vault.craft_state_fs_provider().write_preferences(
        CraftUri.parse(created["craft_uri"]), {"build_host": "ci.acme.internal"}, confirmed={"build_host": acquire}
    )
    return created


def _scoped(monkeypatch: pytest.MonkeyPatch, scope: str) -> None:
    import csp.workflow.clean as clean

    resolve = clean._resolve_destinations
    monkeypatch.setattr(
        clean,
        "_resolve_destinations",
        lambda stores, workspace: [
            item.model_copy(update={"store_audience": StoreAudience(scope=scope)})
            for item in resolve(stores, workspace)
        ],
    )


def _generalize_secrets(craft_path: Path, _preferences: Path) -> None:
    for path in craft_path.rglob("*"):
        if path.is_file():
            path.write_text(re.sub(r"⟦csp-(?:token|credential|user)-\d+⟧", "YOUR_VALUE", path.read_text()))


def _invent_placeholder(craft_path: Path, preferences: Path) -> None:
    _generalize_secrets(craft_path, preferences)
    document = craft_path / "CRAFT.md"
    document.write_text(document.read_text() + "See ⟦csp-host-9⟧.\n")


class TestRedactionBeforeCleaning:
    PLANTED = (
        PLANTED_TOKEN,
        "Hunter2024!",
        "jdoe",
        "jira.acme.internal",
        "jane.doe@acme.com",
        "ci.acme.internal",
    )

    def test_the_agent_reads_placeholders_and_kept_values_come_back(
        self, ws: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        created = _planted_draft(ws, tmp_path)
        _scoped(monkeypatch, "organization")
        read: list[str] = []

        def isolated(_operation: str, *, add_dirs: list[str], prompt: str, **_: object) -> dict:
            read.append(prompt)
            read.extend(path.read_text() for folder in add_dirs for path in Path(folder).rglob("*") if path.is_file())
            _generalize_secrets(Path(add_dirs[0]), Path(add_dirs[1]))
            return {"success": True, "craft_path": add_dirs[0]}

        monkeypatch.setattr("csp.workflow.clean.run_isolated", isolated)
        result = _cli(
            ws, "craft", "clean", created["craft_uri"], "--store", _target(ws), "--context", "jira.acme.internal"
        )
        assert result.exit_code == 0, result.output
        assert "⟦csp-host-1⟧" in "".join(read)
        assert [value for value in self.PLANTED if value in "".join(read)] == []
        craft_path = Path(json.loads(result.stdout)["craft_path"])
        assert "Open jira.acme.internal and mail jane.doe@acme.com" in (craft_path / "CRAFT.md").read_text()
        assert (craft_path / "references" / "notes.md").read_text() == "Escalate to jane.doe@acme.com.\n"

    @pytest.mark.parametrize(
        ("scope", "edit", "message"),
        [
            ("public", _generalize_secrets, "redacted host value"),
            ("organization", None, "redacted token value"),
            ("organization", _invent_placeholder, "changed or invented"),
        ],
    )
    def test_a_placeholder_that_cannot_be_restored_removes_the_working_copy(
        self,
        ws: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        scope: str,
        edit: Callable[[Path, Path], None] | None,
        message: str,
    ) -> None:
        created = _planted_draft(ws, tmp_path)
        _scoped(monkeypatch, scope)
        monkeypatch.setattr("csp.workflow.clean.run_clean_agent", agent(edit))
        result = _cli(ws, "craft", "clean", created["craft_uri"], "--store", _target(ws))
        assert result.exit_code == 1, result.output
        assert message in result.output
        assert [value for value in self.PLANTED if value in result.output] == []
        assert _craft_runs(ws) == []


def _capture_audit(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record every audit agent prompt and clear the craft, so only the CLI's own findings remain."""
    prompts: list[str] = []

    def isolated(_operation: str, *, prompt: str, **_: object) -> dict:
        prompts.append(prompt)
        return {"cleared": True, "findings": [], "message": ""}

    monkeypatch.setattr("csp.workflow.security_auditor.run_isolated", isolated)
    return prompts


def _findings(result) -> list[tuple[str, str, str, str]]:  # noqa: ANN001
    return [
        (item["auditor"], item["file"], item["severity"], item["category"])
        for item in json.loads(result.stdout)["findings"]
    ]


class TestRedactionBeforeAuditing:
    PLANTED = TestRedactionBeforeCleaning.PLANTED

    def test_a_cleaned_copy_is_redacted_again_before_the_audit_agent_reads_it(
        self, ws: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        created = _planted_draft(ws, tmp_path)
        _scoped(monkeypatch, "organization")
        monkeypatch.setattr("csp.workflow.clean.run_clean_agent", agent(_generalize_secrets))
        cleaned = _cli(ws, "craft", "clean", created["craft_uri"], "--store", _target(ws))
        assert cleaned.exit_code == 0, cleaned.output
        craft_path = Path(json.loads(cleaned.stdout)["craft_path"])
        assert "jira.acme.internal" in (craft_path / "CRAFT.md").read_text()
        prompts = _capture_audit(monkeypatch)

        result = _cli(ws, "craft", "audit", str(craft_path))

        assert result.exit_code == 0, result.output
        assert [value for value in self.PLANTED if value in "".join(prompts)] == []
        assert "⟦csp-host-1⟧" in "".join(prompts)
        report = json.loads(result.stdout)
        assert report["cleared"] is True
        assert report["findings"] == []
        assert report["destinations"] == [_target(ws)]

    def test_a_raw_draft_is_audited_for_local_use_without_its_values(
        self, ws: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        created = _planted_draft(ws, tmp_path)
        prompts = _capture_audit(monkeypatch)

        result = _cli(ws, "craft", "audit", created["craft_uri"])

        assert result.exit_code == 0, result.output
        assert [value for value in self.PLANTED if value in "".join(prompts)] == []
        report = json.loads(result.stdout)
        assert report["cleared"] is True
        assert report["destinations"] == []
        assert _findings(result) == [
            ("security", "CRAFT.md", "warning", "secret"),
            ("security", "CRAFT.md", "warning", "secret"),
        ]
        assert [value for value in self.PLANTED if value in result.stdout] == []

    def test_a_fetched_craft_with_an_example_token_is_released(self, ws: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        token = "AKIA" + "IOSFODNN7EXAMPLE"
        body = f"# Rotate keys\n\nAn access key looks like `{token}`.\n"
        target = StoreUri(_target(ws))
        uri = CraftUri(target, new_craft_id())
        environment = {"csp.client.name": "cli", "csp.client.version": __version__}
        draft = complete_authored_revision(
            RevisionFiles((File("CRAFT.md", join_craft_document(FIELDS, body)),)),
            identity=uri.id,
            by=str(Workspace(root=ws).identity.draft()),
            at="2026-01-01T00:00:00.000Z",
            environment=environment,
        )
        fields = draft.metadata.document()
        fields["provenance"].append(
            {
                "action": "revised",
                "at": "2026-01-02T00:00:00.000Z",
                "by": USER,
                "parent": draft.digest,
                "environment": environment,
            }
        )
        files = build_authored_revision(RevisionFiles((File("CRAFT.md", join_craft_document(fields, body)),))).files
        backend = BackendFactory().file(roots=(ws.parent / "stores",), user_uri=USER)
        publisher = Client(backend, MemoryIndexState()).publisher
        assert publisher is not None
        publisher.publish(uri, files)
        prompts = _capture_audit(monkeypatch)

        result = _cli(ws, "craft", "audit", str(uri))

        assert result.exit_code == 0, result.output
        assert token not in "".join(prompts)
        assert json.loads(result.stdout)["cleared"] is True
        assert _findings(result) == [("security", "CRAFT.md", "warning", "secret")]
        assert token not in result.stdout
