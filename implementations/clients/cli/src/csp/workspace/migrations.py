"""Workspace format conversions, independent of package and protocol releases."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass

import yaml

from csp.formats.servers import ServersConfig
from csp.io import parse_yaml
from csp.workspace.config import CspConfig
from csp.workspace.store_registry import StoresConfig

CURRENT_WORKSPACE_VERSION = 1


@dataclass(frozen=True)
class WorkspaceMigration:
    """Convert and validate all declared files before returning replacement bytes.

    Paths are relative to the workspace. None represents an absent or removed file.
    Each registered conversion advances its source version by one. *description*
    tells a person or agent previewing the upgrade what the conversion changes.
    """

    paths: tuple[str, ...]
    convert: Callable[[Mapping[str, bytes | None]], Mapping[str, bytes | None]]
    description: str


WORKSPACE_MIGRATIONS: dict[int, WorkspaceMigration] = {}
BASELINE_FILES = ("vault/config/config.yml", "vault/config/servers.yml", "vault/config/stores.yml")


def validate_baseline(files: Mapping[str, bytes | None]) -> None:
    """Accept existing current-format configuration without historical conversion."""
    for name, validate in zip(
        BASELINE_FILES, (CspConfig.model_validate, ServersConfig.parse, StoresConfig.parse), strict=True
    ):
        content = files[name]
        if content is not None:
            try:
                validate(parse_yaml(content.decode()))
            except yaml.YAMLError as exc:
                raise ValueError(f"Invalid YAML in {name}: {exc}") from exc
