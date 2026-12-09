"""CspConfigFileSystemProvider: file-system access layer for config.yml."""

from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from csp.workspace import CspConfig
from csp.workspace.providers._io import read_yaml, resolve_dir, write_text_atomic

CONFIG_YML_FILE = "config.yml"

_HEADER = (
    "# CSP local configuration. All keys optional; absent means defaults apply.\n"
    "# Edit by hand, or via `csp config get [KEY]` / `csp config set KEY VALUE`.\n"
    "# Run `csp config --help` for the full list of subcommands.\n"
)


def _summarise_validation_error(exc: ValidationError) -> str:
    """Render a ValidationError as one line naming the offending key path.

    The key path is the actionable part: a user who is told
    ``plugin.craft_hint`` knows which line to edit, where "1 validation
    error for CspConfig" tells them nothing. Reports the first error and counts
    the rest rather than listing all of them, so the message stays one line.
    """
    errors = exc.errors()
    if not errors:
        return "config.yml did not validate"
    first = errors[0]
    location = ".".join(str(part) for part in first["loc"]) or "<root>"
    summary = f"{location}: {first.get('msg', 'invalid value')}"
    remaining = len(errors) - 1
    return f"{summary} (and {remaining} more)" if remaining else summary


class CspConfigFileSystemProvider:
    """File-system access layer for ``~/.csp/vault/config/config.yml``.

    Keeps protocol internals out of the service layer.
    """

    def __init__(self, root: Path) -> None:
        self._path = resolve_dir(root) / CONFIG_YML_FILE

    def exists(self) -> bool:
        """Return ``True`` if ``config.yml`` is present."""
        return self._path.exists()

    @property
    def path(self) -> Path:
        """Absolute path to ``config.yml``, for messages that name the file."""
        return self._path

    def _read(self) -> dict[str, Any]:
        if not self._path.exists():
            return {}
        data = read_yaml(self._path)
        return data if isinstance(data, dict) else {}

    def _validate(self, data: dict[str, Any]) -> CspConfig:
        return CspConfig.model_validate(data)

    def load(self) -> CspConfig:
        """Load ``config.yml``. Returns defaults if absent or empty."""
        return self._validate(self._read())

    def load_error(self) -> str | None:
        """Return why a present ``config.yml`` cannot be loaded, or None if it loads.

        A present-but-invalid config.yml is the one failure nothing downstream can
        see. Every caller of :meth:`load` catches ``(OSError, ValueError)`` and
        degrades to defaults, which is the right behaviour for them but means the
        system cannot tell "the user configured nothing" from "the user's settings
        were discarded". Telemetry resolution fails closed on the same exception,
        so an invalid file also silently opts the install out. This is the single
        place that difference is recoverable.

        Returns a one-line summary, not the raw exception: pydantic renders a
        multi-line report with a docs URL per error, which is too much for a
        status row or a stderr warning.
        """
        if not self._path.exists():
            return None
        try:
            self._validate(self._read())
        except ValidationError as exc:
            return _summarise_validation_error(exc)
        except (OSError, ValueError) as exc:
            return str(exc).strip().splitlines()[0] if str(exc).strip() else exc.__class__.__name__
        return None

    def save(self, config: CspConfig) -> None:
        """Persist *config* to ``config.yml``, removing deprecated keys.

        Model-managed keys are written from *config*
        (dropping empty/default values so an unset config produces no key).
        Unknown keys already in the file are preserved. Once config.yml exists,
        it keeps existing (even empty) rather than being deleted: some settings
        (e.g. telemetry) resolve their default differently depending on whether
        the file exists at all, so an explicit set that happens to match the
        schema default must not make the file disappear and silently revert.
        """
        data: dict[str, Any] = {}
        if self._path.exists():
            loaded = read_yaml(self._path)
            if isinstance(loaded, dict):
                data = loaded
        data.pop("published-stores", None)

        # Re-write only the keys this model owns; leave any unknown keys intact.
        managed = config.model_dump(by_alias=True, exclude_defaults=True, exclude_none=True)
        for alias in CspConfig.model_fields:
            data.pop(alias, None)
        data.update(managed)

        body = yaml.safe_dump(data, sort_keys=False) if data else ""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(self._path, _HEADER + ("\n" + body if body else ""))

    def init(self) -> None:
        """Create ``config.yml`` with defaults if absent. No-op if present.

        Establishes the "config.yml exists" signal that telemetry_enabled()
        and resolve_env() key their default-on fallback on, independent of
        whether any store's identity setup happens to touch this file.
        """
        if not self._path.exists():
            self.save(CspConfig())
