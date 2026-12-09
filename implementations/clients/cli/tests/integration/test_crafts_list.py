"""Craft listing pages the names and URIs in one store."""

import json
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from csp_sdk.backend import CraftListRequest
from csp_sdk.client.client import CraftListClient
from csp_sdk.model.catalog import parse_summary
from csp_sdk.model.documents import dump
from csp_sdk.model.identity import StoreUri, new_craft_id
from csp_sdk.toolbox.listing import list_page
from typer.testing import CliRunner

from csp.cli import app

STORE = "csp+demo://team/crafts"
ALIAS = "csp+demo://team/Crafts"
IDS = sorted(new_craft_id() for _ in range(3))
NAMES = ("alpha", "bravo", "charlie")
UPDATED_AT = "2026-09-21T13:07:00.000Z"


def _summary(identity: str, name: str) -> object:
    return parse_summary(
        dump(
            {
                "id": identity,
                "uri": f"{STORE}#{identity}",
                "default_revision_name": name,
                "default_revision_digest": "sha256:" + "a" * 64,
                "updated_at": UPDATED_AT,
                "description": "Line one‮not trusted",
                "authors": ["github.com/alice"],
                "kinds": ["procedure"],
                "default_revision_revoked": name == "bravo",
                **(
                    {"deprecated": {"at": "2026-09-22T13:07:00.000Z", "by": "github.com/alice", "reason": "Old"}}
                    if name == "charlie"
                    else {}
                ),
            }
        )
    )


CATALOG = tuple(_summary(identity, name) for identity, name in zip(IDS, NAMES, strict=True))


@pytest.fixture
def served(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """Serve the fixture catalog through the SDK's validating list client."""
    requests: list[object] = []

    def operation(request: object) -> object:
        requests.append(request)
        return list_page(CATALOG, request)  # type: ignore[arg-type]

    @contextmanager
    def connect(ws: object, store: StoreUri):  # noqa: ANN202 - context manager stub.
        assert str(store) in {STORE, ALIAS}
        resolver = SimpleNamespace(canonical_store=lambda _: StoreUri(STORE))
        yield SimpleNamespace(lister=CraftListClient(operation), store_resolver=resolver)

    monkeypatch.setattr("csp.workflow.craft_list.connect_store", connect)
    return requests


def _run(tmp_path: Path, *args: str, mode: str = "json", store: str = STORE) -> object:
    return CliRunner().invoke(app, ["--workspace", str(tmp_path), "--output", mode, "craft", "list", store, *args])


def test_page_and_cursor_continue_in_name_order(tmp_path: Path, served: list[object]) -> None:
    first = _run(tmp_path, "--limit", "2", store=ALIAS)
    assert first.exit_code == 0, first.output
    page = json.loads(first.stdout)
    expected = [
        {
            "uri": f"{STORE}#{identity}",
            "updated_at": UPDATED_AT,
            "revision": {"digest": "sha256:" + "a" * 64, "metadata": {"name": name, "kinds": ["procedure"]}},
            "deprecated": name == "charlie",
            "default_revision_revoked": name == "bravo",
        }
        for name, identity in zip(NAMES, IDS, strict=True)
    ]
    assert page["crafts"] == expected[:2]
    assert set(page) == {"store_uri", "crafts", "next_cursor"}
    assert page["store_uri"] == STORE
    following = _run(tmp_path, "--limit", "2", "--cursor", page["next_cursor"])
    assert following.exit_code == 0, following.output
    rest = json.loads(following.stdout)
    assert rest["crafts"] == expected[2:]
    assert "next_cursor" not in rest


def test_all_follows_every_cursor(tmp_path: Path, served: list[object]) -> None:
    result = _run(tmp_path, "--all-pages", "--limit", "1")
    assert result.exit_code == 0, result.output
    assert [craft["revision"]["metadata"]["name"] for craft in json.loads(result.stdout)["crafts"]] == list(NAMES)
    assert len(served) == len(IDS)


def test_plain_output_shows_curation_metadata(tmp_path: Path, served: list[object]) -> None:
    result = _run(tmp_path, mode="plain")
    assert result.exit_code == 0, result.output
    digest = "sha256:" + "a" * 64
    assert result.stdout.splitlines() == [
        f'{STORE}#{IDS[0]}  "alpha"  {UPDATED_AT}  procedure  {digest}',
        f'{STORE}#{IDS[1]}  "bravo"  {UPDATED_AT}  procedure  {digest}  (default revision revoked)',
        f'{STORE}#{IDS[2]}  "charlie"  {UPDATED_AT}  procedure  {digest}  (deprecated)',
    ]


def test_all_pages_rejects_a_cursor(tmp_path: Path, served: list[object]) -> None:
    result = _run(tmp_path, "--all-pages", "--cursor", "abc")
    assert result.exit_code == 2
    assert served == []


def test_invalid_cursor_is_reported(tmp_path: Path, served: list[object]) -> None:
    result = _run(tmp_path, "--cursor", "bm90LWEtY3Vyc29y")
    assert result.exit_code == 1
    assert json.loads(result.stdout)["error"]["reason"] == "invalid_cursor"


def test_expired_cursor_is_reported(tmp_path: Path, served: list[object]) -> None:
    old_page = list_page(CATALOG[:2], CraftListRequest(StoreUri(STORE), limit=1))  # type: ignore[arg-type]
    assert old_page.next_cursor is not None
    result = _run(tmp_path, "--cursor", old_page.next_cursor)
    assert result.exit_code == 1
    assert json.loads(result.stdout)["error"]["reason"] == "cursor_expired"


def test_server_without_listing_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    @contextmanager
    def connect(ws: object, store: StoreUri):  # noqa: ANN202 - context manager stub.
        yield SimpleNamespace(lister=None)

    monkeypatch.setattr("csp.workflow.craft_list.connect_store", connect)
    result = _run(tmp_path)
    assert result.exit_code == 1
    assert "crafts/list" in result.stdout
