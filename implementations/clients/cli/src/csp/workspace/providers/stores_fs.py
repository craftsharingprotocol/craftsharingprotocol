"""StoresFileSystemProvider: file-system access layer for stores.yml."""

from collections.abc import Iterable
from pathlib import Path
from typing import Any

from csp_sdk.model.identity import StoreUri, exact_store

from csp.formats.store import StoreRegistration
from csp.io import dump_yaml_model
from csp.workspace.providers._io import read_yaml, resolve_dir, write_text_atomic
from csp.workspace.store_registry import StoreEntry, StoresConfig

STORES_YML_FILE = "stores.yml"


class StoresFileSystemProvider:
    """File-system access layer for stores.yml in the private repo.

    Public API uses local ``StoreRegistration`` values with SDK addresses.
    ``StoresConfig`` and ``StoreEntry`` stay internal.
    """

    def __init__(self, private_dir: Path) -> None:
        self._path = resolve_dir(private_dir) / STORES_YML_FILE

    def exists(self) -> bool:
        """Return ``True`` if ``stores.yml`` is present."""
        return self._path.exists()

    def _load(self, *, strict: bool = False) -> StoresConfig:
        """Load stores.yml. Returns empty config if absent or malformed. Provider-internal."""
        if not self._path.exists():
            return StoresConfig.parse({"stores": {}})
        raw = read_yaml(self._path)
        if strict and not isinstance(raw, dict):
            raise ValueError(f"{self._path} must contain a YAML mapping; repair it before changing stores")
        if raw is None:
            raw = {}
        if not isinstance(raw, dict):
            # Malformed (non-mapping) content: return an empty config in memory only.
            # Self-healing here would silently overwrite the real, if broken, content
            # with an empty registry -- never write back for a shape this broken.
            return StoresConfig.parse({})
        config = StoresConfig.parse(raw)
        return config

    def validate(self) -> None:
        """Parse stores.yml; raise on any schema or format error."""
        self._load()

    def init(self) -> None:
        """Create stores.yml with an empty entry map if absent."""
        if not self._path.exists():
            self._save(StoresConfig(stores={}))

    def _save(self, config: StoresConfig) -> None:
        """Persist stores.yml to disk."""
        config = StoresConfig.model_validate(config.model_dump(by_alias=True))
        self._path.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(self._path, dump_yaml_model(config))

    # ------------------------------------------------------------------
    # Wire ↔ business object translation (provider-private)
    # ------------------------------------------------------------------

    @staticmethod
    def _to_registration(key: str, entry: StoreEntry) -> StoreRegistration:
        return StoreRegistration(**entry.model_dump(exclude={"user_uri"}), uri=StoreUri(key), user_uri=entry.user_uri)

    def registrations(self) -> tuple[StoreRegistration, ...]:
        """Read local settings for every known store."""
        return tuple(self._to_registration(key, entry) for key, entry in self._load(strict=True).stores.items())

    def configure(self, registration: StoreRegistration, *, resolved_from: StoreUri | None = None) -> None:
        """Save selection settings for one store."""
        cfg = self._load(strict=True)
        key = str(exact_store(registration.uri))
        alternate_key = str(exact_store(resolved_from)) if resolved_from is not None else key
        previous = cfg.stores.get(key)
        alternate = cfg.stores.get(alternate_key)
        if previous is not None and alternate is not None and alternate != previous:
            raise ValueError(f"Conflicting store settings for {resolved_from} and {key}")
        previous = previous or alternate
        data: dict[str, Any] = previous.model_dump(by_alias=True) if previous else {}
        data.update(
            alias=registration.alias,
            source=registration.source,
            trusted=registration.trusted,
            destination=registration.destination,
            user_uri=registration.user_uri,
            default_destination=registration.default_destination,
        )
        entry = StoreEntry.model_validate(data)
        cfg.stores = {
            other: value.model_copy(update={"default_destination": False})
            if registration.default_destination
            else value
            for other, value in cfg.stores.items()
            if other not in {key, alternate_key}
        }
        cfg.stores[key] = entry
        self._save(cfg)

    def delete(self, registration: StoreRegistration) -> None:
        """Delete one known store's entry from the registry, whatever its settings."""
        cfg = self._load(strict=True)
        key = str(exact_store(registration.uri))
        if key not in cfg.stores:
            raise ValueError(f"Unknown store {str(registration.uri)!r}")
        del cfg.stores[key]
        self._save(cfg)

    @staticmethod
    def _preserve_selection(existing: StoreEntry | None, entry: StoreEntry) -> StoreEntry:
        if existing is None:
            return entry
        return entry.model_copy(
            update={
                "alias": entry.alias if entry.alias is not None else existing.alias,
                "source": existing.source,
                "trusted": existing.trusted,
                "destination": existing.destination,
                "default_destination": existing.default_destination,
                "user_uri": existing.user_uri,
            }
        )

    # ------------------------------------------------------------------
    # Store-shaped write API
    # ------------------------------------------------------------------

    def upsert(self, store: StoreRegistration) -> None:
        """Add or replace a single store. Reads, mutates, writes the file.

        For loops over multiple stores, use :meth:`upsert_all` instead — each
        ``upsert`` call re-reads and re-writes the whole registry, so calling
        it in a tight loop is O(N²) in the number of stores.
        """
        self.upsert_all((store,))

    def upsert_all(self, stores: Iterable[StoreRegistration]) -> None:
        """Add or replace multiple stores in a single file write."""
        cfg = self._load()
        for store in stores:
            key = str(exact_store(store.uri))
            entry = StoreEntry.model_validate(store, from_attributes=True)
            cfg.stores[key] = self._preserve_selection(cfg.stores.pop(key, None), entry)
        self._save(cfg)
