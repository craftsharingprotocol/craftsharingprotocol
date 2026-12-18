"""csp craft create: an authored folder becomes a craft in the draft store, through the file backend."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml
from csp_sdk.client.client import PublisherClient
from csp_sdk.errors import UnavailableError
from csp_sdk.model.craft_document import split_craft_document
from typer.testing import CliRunner

from csp import __version__
from csp.cli import app
from csp.clock import SystemClock
from csp.workflow import publication
from csp.workflow.config import set_value
from csp.workflow.create import CREATE_RECOVERY
from csp.workspace import Workspace
from csp.workspace.backend_connection import connect_store
from tests.config_helpers import write_config

runner = CliRunner()
FIELDS = {
    "name": "api-clients__retry-with-backoff",
    "description": "Exponential backoff with jitter for transient API failures.",
    "kinds": ["procedure"],
    "applicability_contexts": ["An API client receives HTTP 429 and must keep request traffic bounded."],
}
BODY = "# Retry with backoff\n\nSee [notes](references/notes.md).\n"


@pytest.fixture
def ws(draft_workspace: Path) -> Path:
    return draft_workspace


def _authored(directory: Path, fields: dict | None = None, **extra: str) -> Path:
    directory.mkdir()
    header = yaml.safe_dump(FIELDS if fields is None else fields, sort_keys=False)
    (directory / "CRAFT.md").write_text(f"---\n{header}---\n{BODY}", encoding="utf-8")
    (directory / "references").mkdir()
    (directory / "references" / "notes.md").write_text("Related notes.\n", encoding="utf-8")
    for path, content in extra.items():
        (directory / path).parent.mkdir(exist_ok=True)
        (directory / path).write_text(content, encoding="utf-8")
    return directory


def _create(ws: Path, folder: Path):  # noqa: ANN202
    return runner.invoke(
        app,
        ["--workspace", str(ws), "--user-uri", "github.com/alice", "--output", "json", "craft", "create", str(folder)],
    )


def _crafts(ws: Path) -> Path:
    return ws / "vault" / "data" / "drafts" / "store" / ".csp_store" / "crafts"


def _error(result) -> dict:  # noqa: ANN001
    assert result.exit_code == 1, result.output
    return json.loads(result.stdout)["error"]


def _lose_acknowledgements(monkeypatch: pytest.MonkeyPatch) -> Callable[..., object]:
    """Let the real publish commit, then fail as if its acknowledgement never arrived."""
    real = PublisherClient.publish

    def lose(self: PublisherClient, *args: object, **kwargs: object) -> object:
        real(self, *args, **kwargs)
        raise UnavailableError("connection lost after commit")

    monkeypatch.setattr(PublisherClient, "publish", lose)
    return real


class TestCraftCreationRejection:
    @pytest.fixture
    def ws(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        def forbidden(*args: object, **kwargs: object) -> None:
            pytest.fail("Invalid authored input attempted backend access")

        monkeypatch.setattr(publication, "connect_store", forbidden)
        Workspace(root=tmp_path / ".csp").identity.choose_draft()
        return tmp_path / ".csp"

    @pytest.mark.parametrize(
        ("change", "reason", "detail", "submitted"),
        [
            (
                {"fields": {"id": "craft_4z3gq4mysx9j79mr9dby5grfgq", **FIELDS}},
                "invalid_document",
                "CRAFT.md: must not set id; they are assigned when a craft is created",
                "craft_4z3gq4mysx9j79mr9dby5grfgq",
            ),
            ({"extra": {"craft_manifest.json": "{}"}}, "invalid_data", None, None),
            ({"extra": {"preferences.yml": "api_base_url: https://example.test\n"}}, "invalid_data", None, None),
            (
                {"fields": {**FIELDS, "name": "Bad_Name"}},
                "invalid_data",
                "name: must fully match [a-z]",
                "Bad_Name",
            ),
            (
                {"fields": {key: value for key, value in FIELDS.items() if key != "description"}},
                "invalid_data",
                None,
                None,
            ),
            ({"fields": {**FIELDS, "kinds": []}}, "invalid_data", None, None),
        ],
        ids=["minted-field", "manifest", "root-preferences-file", "invalid-name", "missing-description", "empty-kinds"],
    )
    def test_invalid_authored_folders_fail_before_writing(
        self, ws: Path, tmp_path: Path, change: dict, reason: str, detail: str | None, submitted: str | None
    ) -> None:
        folder = _authored(tmp_path / "authored", change.get("fields"), **change.get("extra", {}))
        result = _create(ws, folder)
        assert result.exit_code == 1
        error = json.loads(result.stdout)["error"]
        assert error["code"] == "InvalidSubmission"
        assert error["reason"] == reason
        if detail is not None:
            assert detail in error["message"]
        if submitted is not None:
            assert submitted not in error["message"]
        assert error["action"] == "fix_request"
        assert "outcome" not in error
        assert not _crafts(ws).exists()

    def test_a_symlinked_folder_is_rejected(self, ws: Path, tmp_path: Path) -> None:
        link = tmp_path / "link"
        link.symlink_to(_authored(tmp_path / "authored"))
        result = _create(ws, link)
        assert result.exit_code == 1
        assert "real directory" in result.output
        assert not _crafts(ws).exists()

    def test_a_symlink_inside_the_folder_is_rejected(self, ws: Path, tmp_path: Path) -> None:
        folder = _authored(tmp_path / "authored")
        (folder / "references" / "alias.md").symlink_to(folder / "references" / "notes.md")
        result = _create(ws, folder)
        assert result.exit_code == 1
        assert "unsupported craft file: references/alias.md" in result.output
        assert not _crafts(ws).exists()

    def test_a_folder_without_craft_md_is_rejected(self, ws: Path, tmp_path: Path) -> None:
        folder = _authored(tmp_path / "authored")
        (folder / "CRAFT.md").unlink()
        result = _create(ws, folder)
        assert result.exit_code == 1
        error = json.loads(result.stdout)["error"]
        assert error["code"] == "InvalidSubmission"
        assert error["reason"] == "missing_file"
        assert not _crafts(ws).exists()


class TestCraftCreation:
    def test_create_publishes_the_completed_craft_to_the_draft_store(self, ws: Path, tmp_path: Path) -> None:
        folder = _authored(tmp_path / "authored", **{"references/notes.txt": "Notes\r\n"})
        (folder / "references" / "tool").write_bytes(b"\x00\xff")
        (folder / "references" / "tool").chmod(0o755)
        before = {path: path.read_bytes() for path in folder.rglob("*") if path.is_file()}

        result = _create(ws, folder)

        assert result.exit_code == 0, f"{result.output} {result.exception}"
        value = json.loads(result.stdout)
        store, craft_id = value["craft_uri"].split("#")
        assert store == ("csp+" + (ws / "vault" / "data" / "drafts" / "store").resolve().as_uri())
        assert value["index"]["id"] == craft_id
        assert "name" not in value["index"]
        revision = _crafts(ws) / craft_id / "revisions" / value["revision"].removeprefix("sha256:")
        header, body, _ = split_craft_document((revision / "CRAFT.md").read_bytes())
        document = yaml.safe_load(header)
        creator = Workspace(root=ws).identity.choose_draft()
        assert document["id"] == craft_id
        assert document["provenance"][0]["by"] == str(creator)
        assert document["provenance"][0]["environment"] == {"csp.client.name": "cli", "csp.client.version": __version__}
        assert body == BODY
        assert (revision / "references" / "notes.md").read_text() == "Related notes.\n"
        manifest = json.loads((revision / "craft_manifest.json").read_bytes())
        assert manifest["craft_document"]["size"] == (revision / "CRAFT.md").stat().st_size
        manifest = manifest["assets"]
        assert manifest["references/notes.txt"]["media_type"] == "text/plain"
        assert manifest["references/tool"]["media_type"] == "application/octet-stream"
        assert manifest["references/tool"]["executable"] is True
        assert (revision / "references/tool").read_bytes() == b"\x00\xff"
        assert {path: path.read_bytes() for path in folder.rglob("*") if path.is_file()} == before

    def test_distinct_drafts_can_share_the_same_name(self, ws: Path, tmp_path: Path) -> None:
        folder = _authored(tmp_path / "authored")
        first, second = _create(ws, folder), _create(ws, folder)
        assert first.exit_code == second.exit_code == 0
        assert json.loads(first.stdout)["craft_uri"] != json.loads(second.stdout)["craft_uri"]
        assert len(list(_crafts(ws).iterdir())) == 2

    def test_a_retryable_failure_names_the_craft_that_may_exist(
        self, ws: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        real = _lose_acknowledgements(monkeypatch)
        folder = _authored(tmp_path / "authored")
        result = _create(ws, folder)
        assert result.exit_code == 1
        value = json.loads(result.stdout)
        assert value["error"]["code"] == "Unavailable"
        (stored,) = _crafts(ws).iterdir()
        (revision,) = (stored / "revisions").iterdir()
        assert value["attempt"]["craft_uri"].endswith(f"#{stored.name}")
        assert value["attempt"]["revision"] == f"sha256:{revision.name}"
        (note,) = value["notes"]
        assert note == f"Attempted: {value['attempt']['craft_uri']} (digest sha256:{revision.name}). {CREATE_RECOVERY}"
        monkeypatch.setattr(PublisherClient, "publish", real)
        next_create = _create(ws, folder)
        assert next_create.exit_code == 0, next_create.output
        assert json.loads(next_create.stdout)["craft_uri"] != value["attempt"]["craft_uri"]
        assert len(list(_crafts(ws).iterdir())) == 2

    def test_resending_the_identical_create_request_changes_nothing(
        self, ws: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        sent: list[tuple[object, ...]] = []
        real = PublisherClient.publish

        def record(self: PublisherClient, *args: object, **kwargs: object) -> object:
            sent.append(args)
            return real(self, *args, **kwargs)

        monkeypatch.setattr(PublisherClient, "publish", record)
        _lose_acknowledgements(monkeypatch)
        folder = _authored(tmp_path / "authored")
        assert _create(ws, folder).exit_code == 1
        stored = {path: path.read_bytes() for path in sorted(_crafts(ws).rglob("*")) if path.is_file()}
        monkeypatch.setattr(PublisherClient, "publish", record)
        uri, files, source = sent[0]
        with connect_store(Workspace(root=ws), uri.store) as client:
            result = client.publisher.publish(uri, files, source)
        assert (result.uri, result.index.default_revision_digest) == (uri, result.revision)
        assert len(sent) == 2
        assert {path: path.read_bytes() for path in sorted(_crafts(ws).rglob("*")) if path.is_file()} == stored

    def test_a_retryable_failure_is_explained_in_plain_output(
        self, ws: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _lose_acknowledgements(monkeypatch)
        folder = _authored(tmp_path / "authored")
        result = runner.invoke(
            app, ["--workspace", str(ws), "--user-uri", "github.com/alice", "craft", "create", str(folder)]
        )
        assert result.exit_code == 1
        (stored,) = _crafts(ws).iterdir()
        assert "Attempted: csp+file://" in result.output
        assert f"#{stored.name} (digest sha256:" in result.output
        assert CREATE_RECOVERY in result.output
        assert "csp craft show " in result.output

    def test_create_works_when_the_server_entry_names_another_writer(self, ws: Path, tmp_path: Path) -> None:
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        command = [sys.executable, "-m", "csp_backend_file", "serve", "--stdio", "--root", str(elsewhere)]
        entry = {"uri_prefixes": ["csp+file://"], "command": [*command, "--user-uri", "github.com/alice"]}
        write_config(ws, "servers.yml", yaml.safe_dump({"servers": {"local": entry}}), encoding="utf-8")
        result = _create(ws, _authored(tmp_path / "authored"))
        assert result.exit_code == 0, f"{result.output} {result.exception}"
        creator = Workspace(root=ws).identity.choose_draft()
        (revision,) = json.loads(result.stdout)["index"]["revisions"].values()
        assert revision["by"] == str(creator)

    @pytest.mark.parametrize(
        ("fields", "extra", "reason"),
        [
            ({**FIELDS, "evidence": [{"summary": "Seen in a local session"}]}, {}, "audience_mismatch"),
            (FIELDS, {"config/preferences.yml": "api_base_url: https://example.test\n"}, "local_data"),
        ],
        ids=["local-evidence", "preferences-file"],
    )
    def test_local_data_is_rejected_by_the_backend(
        self, ws: Path, tmp_path: Path, fields: dict, extra: dict, reason: str
    ) -> None:
        error = _error(_create(ws, _authored(tmp_path / "authored", fields, **extra)))
        assert error["code"] == "InvalidSubmission"
        assert error["reason"] == reason
        assert not _crafts(ws).exists()

    def test_creation_time_comes_from_the_workspace_clock(
        self, ws: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        moment = datetime(2026, 11, 5, 1, 2, 3, 456789, tzinfo=UTC)
        monkeypatch.setattr(SystemClock, "now", lambda self: moment)
        value = json.loads(_create(ws, _authored(tmp_path / "authored")).stdout)
        craft_id = value["craft_uri"].split("#")[1]
        revision = _crafts(ws) / craft_id / "revisions" / value["revision"].removeprefix("sha256:")
        header, _, _ = split_craft_document((revision / "CRAFT.md").read_bytes())
        assert yaml.safe_load(header)["provenance"][0]["at"] == "2026-11-05T01:02:03.456Z"

    def test_a_missing_draft_store_is_reported_by_the_backend(self, tmp_path: Path) -> None:
        ws = tmp_path / ".csp"
        Workspace(root=ws).identity.choose_draft()
        error = _error(_create(ws, _authored(tmp_path / "authored")))
        assert error["code"] == "NotFound"
        assert not (ws / "vault" / "data" / "drafts" / "store").exists()

    def test_creating_before_a_draft_identity_is_chosen_points_at_init(self, tmp_path: Path) -> None:
        ws = tmp_path / ".csp"
        ws.mkdir()
        result = _create(ws, _authored(tmp_path / "authored"))
        assert result.exit_code == 1
        assert "csp init workspace" in result.stdout
        assert not (ws / "vault" / "data" / "drafts" / "store").exists()


def test_create_writes_the_draft_as_the_configured_draft_identity(ws: Path, tmp_path: Path) -> None:
    set_value(Workspace(root=ws), "draft_store.user_uri", "local/aaaaaaaaaaaa")

    result = _create(ws, _authored(tmp_path / "authored"))

    assert result.exit_code == 0, f"{result.output} {result.exception}"
    written = "".join(path.read_text(encoding="utf-8", errors="ignore") for path in _crafts(ws).rglob("*.json"))
    assert "local/aaaaaaaaaaaa" in written
