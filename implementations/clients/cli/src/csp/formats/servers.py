"""Workspace-local servers.yml registry models for federated search."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Literal

from csp_sdk.backend import UriPrefixAddressing
from csp_sdk.backend.addressing import SCOPE_PREFIX
from csp_sdk.model.identity import UserUri
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from csp.formats.versioned import WorkspaceConfigModel

UriPrefix = Annotated[str, Field(json_schema_extra={"allOf": [{"pattern": rf"^{SCOPE_PREFIX}(?![\s\S])"}]})]


class StdioServerDef(BaseModel):
    """One RPC backend launched locally over stdio for each query."""

    model_config = ConfigDict(
        populate_by_name=True,
        json_schema_extra={"not": {"anyOf": [{"required": [name]} for name in ("scheme", "schemes", "scope")]}},
    )

    transport: Literal["stdio"] = "stdio"
    uri_prefixes: list[UriPrefix] = Field(
        min_length=1,
        description="Trusted URI prefixes ending in '/'. Each prefix accepts its location and descendants "
        "at path boundaries.",
    )
    command: list[str] = Field(min_length=1, description="Argv used to launch the backend process")
    user_uri: UserUri | None = Field(default=None, description="Default account for stores served by this backend")
    timeout: float | None = Field(default=None, gt=0, description="Per-request timeout in seconds")
    download_origins: list[str] | None = Field(default=None, description="Trusted HTTPS file download origins")
    download_roots: list[str] | None = Field(default=None, description="Trusted absolute file download directories")

    @field_validator("download_origins")
    @classmethod
    def _valid_download_origins(cls, origins: list[str] | None) -> list[str] | None:
        from csp_sdk.client.downloads import download_origin

        return [download_origin(origin) for origin in origins] if origins is not None else None

    @field_validator("download_roots")
    @classmethod
    def _absolute_download_roots(cls, roots: list[str] | None) -> list[str] | None:
        if roots is not None and any(not Path(root).is_absolute() for root in roots):
            raise ValueError("download roots must be absolute directories")
        return roots

    @property
    def schemes(self) -> tuple[str, ...]:
        """Return every scheme the server answers for."""
        return tuple(sorted(UriPrefixAddressing(*self.uri_prefixes).schemes))

    @property
    def is_github(self) -> bool:
        """Recognize the GitHub preset for local authentication checks."""
        command = self.command[: self.command.index("serve")] if "serve" in self.command else self.command
        return any(Path(arg).name == "csp-backend-github" for arg in command) or (
            command[-2:] == ["-m", "csp_backend_github"]
        )

    @property
    def is_file(self) -> bool:
        """Recognize the file backend's serve command, including launcher wrappers."""
        if "serve" not in self.command:
            return False
        at = self.command.index("serve")
        return (
            at >= 1
            and "--stdio" in self.command[at + 1 :]
            and (
                Path(self.command[at - 1]).name == "csp-backend-file"
                or self.command[at - 2 : at] == ["-m", "csp_backend_file"]
            )
        )

    def file_command(self, actor: str | None) -> list[str]:
        """Set the single file actor for this launch."""
        start = self.command.index("serve") + 1
        options = self.command[start:]
        command = self.command[:start] + [
            arg
            for index, arg in enumerate(options)
            if arg != "--user-uri"
            and not arg.startswith("--user-uri=")
            and not (index and options[index - 1] == "--user-uri")
        ]
        return command + (["--user-uri", actor] if actor is not None else [])

    def github_account(self) -> UserUri | None:
        """Return the registration account or the account in its serve command."""
        if self.user_uri is not None:
            return self.user_uri
        return self.command_account()

    def command_account(self) -> UserUri | None:
        """Return the account selected in the serve command."""
        args = self.command[self.command.index("serve") + 1 :] if "serve" in self.command else ()
        for index in range(len(args) - 1, -1, -1):
            arg = args[index]
            if arg.startswith("--user-uri="):
                return UserUri(arg.split("=", 1)[1])
            if arg == "--user-uri" and index + 1 < len(args):
                return UserUri(args[index + 1])
        return None

    @field_validator("uri_prefixes")
    @classmethod
    def _valid_prefixes(cls, prefixes: list[str]) -> list[str]:
        return sorted(UriPrefixAddressing(*prefixes).uri_prefixes)

    @model_validator(mode="before")
    @classmethod
    def _no_legacy_fields(cls, value: object) -> object:
        if isinstance(value, dict) and {"scheme", "schemes", "scope"}.intersection(value):
            raise ValueError("backend registrations require uri_prefixes; remove scheme, schemes, and scope")
        return value


# The transport field exists so additional transports (e.g. http) can be added
# as new union members later without changing the file's top-level shape.
ServerDef = StdioServerDef


class ServersConfig(WorkspaceConfigModel):
    """Model for servers.yml, the registry of RPC backends federated search queries."""

    model_config = ConfigDict(populate_by_name=True)

    schema_version: Literal[1] = Field(
        default=1,
        alias="schema_version",
        description="servers.yml format version.",
    )

    servers: dict[str, ServerDef] = Field(
        default_factory=dict,
        description="Known RPC backends, keyed by a caller-chosen name",
    )
