"""GitHub snapshot cache keys, retention limits, and private location."""

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from csp_sdk.model.documents import dump

if TYPE_CHECKING:
    from csp_backend_github.repository import Snapshot

MAX_CACHE_BYTES = 128 * 1024 * 1024
MAX_CACHE_ENTRIES = 32768
MAX_CACHE_ENTRY_BYTES = 16 * 1024 * 1024


def default_cache_dir() -> Path:
    """Locate the backend's private cache outside any store or worktree."""
    root = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
    return root / "csp" / "github-backend"


def cache_bounds(max_bytes: int, max_entries: int, max_entry_bytes: int) -> tuple[int, int, int]:
    """Require positive integer retention budgets and a separate per-object bound."""
    values = max_bytes, max_entries, max_entry_bytes
    if any(type(value) is not int or value <= 0 for value in values):
        raise ValueError("cache bounds must be positive integers")
    return values


def repository_cache_key(host: str, repo: str, kind: str, identity: str) -> str:
    """Encode a repository object or hint for the shared byte cache."""
    return json.dumps((host, repo, kind, identity))


def catalog_cache_key(host: str, snapshot: "Snapshot") -> str:
    """Bind a catalog to the authorized GitHub snapshot that supplied it."""
    return dump(
        {
            "kind": "craft_catalog",
            "version": 2,
            "host": host,
            "store": str(snapshot.store),
            "head": snapshot.head,
            "tree": snapshot.tree,
            "actor": snapshot.actor,
            "visibility": snapshot.visibility,
        }
    ).decode()


@dataclass(frozen=True)
class SnapshotCacheKey:
    """A typed key for persistable GitHub objects and hints."""

    host: str
    repo: str
    kind: Literal["snapshot", "freshness", "tree", "craft_catalog"]
    identity: str

    @classmethod
    def decode(cls, key: str) -> "SnapshotCacheKey | None":
        """Read a persistent key, ignoring objects held only in memory."""
        value = json.loads(key)
        if isinstance(value, dict):
            if value.get("kind") != "craft_catalog":
                return None
            store = value["store"]
            repo = store.split("://", 1)[1]
            if store.startswith("csp+https://"):
                repo = repo.split("/", 1)[1]
            return cls(value["host"], "repos/" + repo, "craft_catalog", value["tree"])
        host, repo, kind, identity = value
        if kind == "freshness":
            if not isinstance(identity, str) or not re.fullmatch(r"[0-9a-f]{64}", identity):
                return None
        elif kind not in {"snapshot", "tree"}:
            return None
        return cls(host, repo, kind, identity)
