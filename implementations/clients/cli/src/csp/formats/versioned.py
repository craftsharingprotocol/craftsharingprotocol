"""Base classes for versioned CSP protocol documents."""

from __future__ import annotations

from typing import Any, Callable, ClassVar

from pydantic import BaseModel
from typing_extensions import Self

SCHEMA_VERSION_KEY = "schema_version"
_RETIRED_SCHEMA_VERSION_KEY = "schema-version"


class VersionedModel(BaseModel):
    """Base for all versioned, file-persisted CSP protocol models."""

    _CURRENT_VERSION: ClassVar[int]
    _MIGRATIONS_FROM_VERSION: ClassVar[dict[int, tuple[type["VersionedModel"], Callable[["VersionedModel"], dict]]]]

    @classmethod
    def __pydantic_init_subclass__(cls, **kwargs: object) -> None:
        super().__pydantic_init_subclass__(**kwargs)
        if "schema_version" not in cls.model_fields:
            raise TypeError(f"{cls.__name__} must declare a schema_version field")
        if not hasattr(cls, "_CURRENT_VERSION"):
            raise TypeError(f"{cls.__name__} must declare _CURRENT_VERSION")
        if not hasattr(cls, "_MIGRATIONS_FROM_VERSION"):
            raise TypeError(f"{cls.__name__} must declare _MIGRATIONS_FROM_VERSION")

    @classmethod
    def _migrate(cls, data: dict[str, Any]) -> dict[str, Any]:
        """Run any pending migrations. Old files without schema_version default to the
        oldest version this class knows how to migrate from (current, for a class with
        no registered migrations), never straight to current -- a legacy file that
        predates schema_version stamping must still pass through every migration that
        would otherwise reshape it, or it fails strict validation at the current shape.

        Raises ``ValueError`` (not ``KeyError``/``TypeError``) for a missing, non-numeric,
        or unmigratable ``schema_version`` so callers catching ``ValueError`` see a clean
        error instead of a raw traceback on a hand-edited file.
        """
        if _RETIRED_SCHEMA_VERSION_KEY in data:
            raise ValueError(
                f"{_RETIRED_SCHEMA_VERSION_KEY} is unsupported by this CLI. "
                "Use a supported file or initialize a separate workspace."
            )
        oldest_known = min(cls._MIGRATIONS_FROM_VERSION, default=cls._CURRENT_VERSION)
        version = data.get(SCHEMA_VERSION_KEY, oldest_known)

        if not isinstance(version, int):
            raise ValueError(f"{SCHEMA_VERSION_KEY} must be an integer, got {version!r}")

        if version > cls._CURRENT_VERSION:
            raise ValueError(
                f"schema_version {version} is newer than this CLI understands "
                f"({cls._CURRENT_VERSION}). Upgrade the CSP CLI."
            )

        while version < cls._CURRENT_VERSION:
            migration = cls._MIGRATIONS_FROM_VERSION.get(version)
            if migration is None:
                raise ValueError(
                    f"schema_version {version} is unsupported by this CLI. "
                    "Use a supported file or initialize a separate workspace."
                )
            model_cls, migrate_fn = migration
            typed = model_cls.model_validate(data)
            data = migrate_fn(typed)
            version = data[SCHEMA_VERSION_KEY]

        return data

    @classmethod
    def parse(cls, data: dict[str, Any]) -> Self:
        """Migrate *data* to the current schema version and validate into this model."""
        return cls.model_validate(cls._migrate(data))

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, self.__class__):
            return NotImplemented
        return self.__dict__ == other.__dict__ and self.__pydantic_extra__ == other.__pydantic_extra__


class WorkspaceConfigModel(BaseModel):
    """Validate one current workspace file; conversions belong to the workspace gate."""

    @classmethod
    def parse(cls, data: dict[str, Any]) -> Self:
        if _RETIRED_SCHEMA_VERSION_KEY in data:
            raise ValueError(f"{_RETIRED_SCHEMA_VERSION_KEY} is unsupported by this CLI")
        version = data.get(SCHEMA_VERSION_KEY, cls.model_fields[SCHEMA_VERSION_KEY].default)
        current = cls.model_fields[SCHEMA_VERSION_KEY].default
        if type(version) is not int:
            raise ValueError(f"{SCHEMA_VERSION_KEY} must be an integer, got {version!r}")
        if version != current:
            raise ValueError(f"schema_version {version} is unsupported by this CLI; use a supported workspace")
        return cls.model_validate(data)
