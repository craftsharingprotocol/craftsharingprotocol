"""Shared CLI integration inputs and fixtures."""

import json
from pathlib import Path

import pytest
import yaml
from csp_sdk.model.identity import CraftUri, StoreUri
from csp_sdk.model.index import encode_index
from csp_sdk.model.revision import File, RevisionFiles, build_revision
from typer.testing import CliRunner

from csp.cli import app
from csp.workspace import Workspace

runner = CliRunner()


REFERENCE = Path(__file__).parents[4] / "sdk/tests/fixtures/reference-revision/CRAFT.md"


ID = "craft_4z3gq4mysx9j79mr9dby5grfgq"


STAMP = "2026-09-21T13:07:00.000Z"


@pytest.fixture
def draft(tmp_path):
    directory = tmp_path / "draft"
    directory.mkdir()
    (directory / "CRAFT.md").write_bytes(REFERENCE.read_bytes())
    return directory


def write_document(path, body="Retry carefully.", **updates):
    data = yaml.safe_load(REFERENCE.read_text().split("---")[1])
    data.update(updates)
    path.write_text("---\n" + yaml.safe_dump(data) + "---\n" + body)
    return data


def invoke(target, mode="json"):
    return runner.invoke(app, ["--output", mode, "validate", str(target)])


def records(result):
    assert result.exception is None or result.exit_code == 1, f"{result.output}\n{result.exception}"
    return [json.loads(line) for line in result.stdout.splitlines()]


@pytest.fixture
def scoped_preferences_path(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    monkeypatch.setenv("CSP_WORKSPACE", str(workspace))

    def scoped(store):
        path = Workspace(root=workspace).vault.craft_state_fs_provider().preferences_path(CraftUri(store, ID))
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    return scoped


def store_files(root, *, preference_keys=(None, None)):
    store = StoreUri(("csp+" + root.as_uri()))
    base = root / ".csp_store"
    base.mkdir(parents=True)
    metadata = {
        "csp_spec": "0.19.0",
        "uri": str(store),
        "name": "team",
        "description": "Team crafts",
        "guidelines": "Reviewed content",
        "tags": [],
        "curator": {"uri": "github.com/alice"},
    }
    (base / "csp_store.json").write_text(json.dumps(metadata))
    revisions = []
    for body, key in zip([b"First revision", b"Second revision"], preference_keys, strict=True):
        raw = REFERENCE.read_bytes()
        if key is not None:
            data = yaml.safe_load(raw.decode().split("---")[1])
            data["preferences"] = [{"key": key, "acquire": "Ask for the value"}]
            raw = b"---\n" + yaml.safe_dump(data).encode() + b"---\n"
        document = File("CRAFT.md", raw + body)
        supporting = File("references/check.txt", b"Evidence")
        revision = build_revision(
            RevisionFiles((document, supporting)),
            media_types={document.path: "text/markdown", supporting.path: "text/plain"},
        )
        directory = base / "crafts" / ID / "revisions" / revision.digest.removeprefix("sha256:")
        for file in revision.files.files:
            path = directory / file.path
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(file.content)
        revisions.append(revision)
    index = encode_index(
        {
            "csp_spec": "0.19.0",
            "id": ID,
            "default_revision_digest": revisions[1].digest,
            "updated_at": STAMP,
            "revisions": {
                revision.digest: {
                    "published_at": STAMP,
                    "by": "github.com/alice",
                    "revoked": {"at": STAMP, "by": "github.com/alice", "reason": "Do not use"},
                }
                for revision in revisions
            },
        },
        store,
    )
    (base / "crafts" / ID / "craft_index.json").write_bytes(index.raw)
    return store, revisions


@pytest.fixture
def stored(tmp_path):
    root = tmp_path / "store with spaces"
    store, revisions = store_files(root)
    return root, store, revisions
