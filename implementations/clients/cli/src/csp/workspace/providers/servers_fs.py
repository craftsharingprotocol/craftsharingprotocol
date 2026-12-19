"""ServersFileSystemProvider: file-system access layer for servers.yml."""

from pathlib import Path

import yaml

from csp.formats.servers import ServerDef, ServersConfig
from csp.workspace.providers._io import read_yaml, resolve_dir, write_text_atomic

SERVERS_YML_FILE = "servers.yml"


class ServersFileSystemProvider:
    """File-system access layer for ``<config>/servers.yml``.

    Absent or empty files load as an empty config. Malformed content raises
    instead of being overwritten.
    """

    def __init__(self, root: Path) -> None:
        self._path = resolve_dir(root) / SERVERS_YML_FILE

    def exists(self) -> bool:
        """Return ``True`` if ``servers.yml`` is present."""
        return self._path.exists()

    @property
    def path(self) -> Path:
        """Return the registry's absolute path."""
        return self._path

    def load(self) -> ServersConfig:
        """Load servers.yml. Returns an empty config when the file is absent."""
        return ServersConfig.parse(self._read())

    def _read(self) -> dict:
        if not self._path.exists():
            return {}
        raw = read_yaml(self._path)
        if raw is None:
            return {}
        if not isinstance(raw, dict):
            raise ValueError(f"{self._path} must contain a mapping of servers")
        return raw

    def add(self, name: str, entry: ServerDef) -> bool:
        """Add a registration atomically; preserve existing entries and refuse replacement."""
        raw = self._read()
        config = ServersConfig.parse(raw)
        existing = config.servers.get(name)
        if existing is not None:
            if existing != entry:
                options = "every --root and the --user-uri" if name == "file" else "every --host"
                raise ValueError(
                    f"server {name!r} already differs in {self._path}. To change it, review that entry, "
                    f"run `csp servers remove {name}`, then run `csp servers add {name}` again with {options}."
                )
            return False
        raw.setdefault("schema_version", config.schema_version)
        raw.setdefault("servers", {})[name] = entry.model_dump(by_alias=True, exclude_none=True)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(self._path, yaml.safe_dump(raw, sort_keys=False))
        return True

    def remove(self, name: str) -> None:
        """Delete one registration atomically and preserve every other entry."""
        raw = self._read()
        config = ServersConfig.parse(raw)
        if name not in config.servers:
            raise ValueError(f"Unknown server {name!r} in {self._path}")
        del raw["servers"][name]
        write_text_atomic(self._path, yaml.safe_dump(raw, sort_keys=False))
