"""Persistent freshness state survives restarts and rejected writes."""

from pathlib import Path

import pytest
from helpers import ID, LATER, STAMP, STORE, response

from csp_sdk.client.state import FileIndexState
from csp_sdk.model.documents import dump
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.identity import StoreUri


class TestFileIndexState:
    """Retain accepted indices without sharing observations between stores."""

    def test_restart_preserves_index_and_store_isolation(self, tmp_path: Path) -> None:
        """A fresh state instance reloads only the selected store's index."""
        index = response().index
        FileIndexState(tmp_path).accept(STORE, index)

        restored = FileIndexState(tmp_path)
        assert restored.get(STORE, ID) == index
        assert restored.get(StoreUri("csp+https://github.com/other/store"), ID) is None

    def test_rollback_preserves_newer_persisted_index(self, tmp_path: Path) -> None:
        """Reject an older observation without changing persisted freshness."""
        newer = response(stamp=LATER).index
        FileIndexState(tmp_path).accept(STORE, newer)

        with pytest.raises(InvalidDataError):
            FileIndexState(tmp_path).accept(STORE, response(stamp=STAMP).index)

        assert FileIndexState(tmp_path).get(STORE, ID) == newer

    def test_legacy_aliases_fail_without_replacing_persisted_state(self, tmp_path: Path) -> None:
        """Reject invalid persisted state on read and before writing a replacement."""
        newer = response(stamp=LATER).index
        state = FileIndexState(tmp_path)
        state.accept(STORE, newer)
        path = next(tmp_path.rglob("*.json"))
        legacy = dump({**newer.document(), "aliases": ["previous-name"]})
        path.write_bytes(legacy)

        restored = FileIndexState(tmp_path)
        with pytest.raises(InvalidDataError, match="aliases"):
            restored.get(STORE, ID)
        with pytest.raises(InvalidDataError, match="aliases"):
            restored.accept(STORE, response(stamp=STAMP).index)
        assert path.read_bytes() == legacy
