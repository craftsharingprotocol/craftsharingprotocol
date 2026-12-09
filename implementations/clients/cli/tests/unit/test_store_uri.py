"""CLI store URI parsing."""

from csp.formats.store import StoreRegistration
from csp.store_uri import parse_store_input

# ---------------------------------------------------------------------------
# StoreUri.parse / __str__
# ---------------------------------------------------------------------------


def test_store_uri_property() -> None:
    store = StoreRegistration(parse_store_input("alice/work-crafts"))
    assert str(store.uri) == "csp+https://github.com/alice/work-crafts"


def test_store_uri_preserves_path_case_before_resolve() -> None:
    requested = parse_store_input("csp+https://github.com/Alice/Repo")
    assert requested != parse_store_input("csp+https://github.com/alice/repo")
    assert str(requested) == "csp+https://github.com/Alice/Repo"
