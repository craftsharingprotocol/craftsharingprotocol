"""Locked workspace access and explicit, recoverable, backed-up format upgrades."""

from __future__ import annotations

import fcntl
import os
import shlex
import stat
import tempfile
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from csp.workspace.migrations import (
    BASELINE_FILES,
    CURRENT_WORKSPACE_VERSION,
    WORKSPACE_MIGRATIONS,
    WorkspaceMigration,
    validate_baseline,
)
from csp.workspace.vault import resolve_vault_root


class _OriginalFile(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    path: str
    present: bool
    mode: int = Field(ge=0, le=0o7777)


class _Recovery(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    format_version: Literal[1]
    source_version: int = Field(ge=1)
    target_version: int = Field(ge=2)
    files: list[_OriginalFile]


WorkspaceCondition = Literal[
    "older_format",
    "newer_format",
    "malformed_version",
    "interrupted_upgrade",
    "invalid_recovery",
    "unsupported_upgrade",
    "workspace_busy",
]


@dataclass(frozen=True)
class NextStep:
    """One action that resolves a refusal; *command* is argv for the same workspace, when there is one."""

    action: str
    description: str
    command: tuple[str, ...] | None = None


class WorkspaceVersionError(ValueError):
    """The workspace cannot be used as it stands, refused before any work started.

    ``condition`` is stable for programs. The message carries the same guidance for people.
    """

    def __init__(  # noqa: PLR0913  Each field is part of the structured refusal.
        self,
        condition: WorkspaceCondition,
        summary: str,
        *,
        workspace: Path,
        supported_version: int,
        recorded_version: int | None = None,
        retryable: bool = False,
        next_steps: tuple[NextStep, ...] = (),
    ) -> None:
        self.condition = condition
        self.summary = summary
        self.workspace = workspace
        self.supported_version = supported_version
        self.recorded_version = recorded_version
        self.retryable = retryable
        self.next_steps = next_steps
        lines = [summary, "No work was started and nothing in the workspace changed.", f"Workspace: {workspace}"]
        for step in next_steps:
            lines.append(f"- {step.description}" + (f" Run: {shlex.join(step.command)}" if step.command else ""))
        super().__init__("\n".join(lines))

    def document(self) -> dict[str, object]:
        """Return the machine-readable refusal that JSON and MCP output print."""
        return {
            "condition": self.condition,
            "message": self.summary,
            "workspace": str(self.workspace),
            "recorded_version": self.recorded_version,
            "supported_version": self.supported_version,
            "work_started": False,
            "retryable": self.retryable,
            "next_steps": [
                {"action": step.action, "description": step.description}
                | ({"command": list(step.command)} if step.command else {})
                for step in self.next_steps
            ],
        }


@dataclass(frozen=True)
class UpgradeStep:
    """One registered conversion: what it does and the files it may replace or remove."""

    source: int
    target: int
    paths: tuple[str, ...]
    description: str


@dataclass(frozen=True)
class RecoveryPlan:
    """How an interrupted upgrade is undone before the conversions run again."""

    backup: str
    restores_version: int
    files: tuple[str, ...]


@dataclass(frozen=True)
class UpgradePlan:
    """What an upgrade would do, or did, to reach the CLI's workspace format.

    ``workspace_version`` is the format the conversions start from: after recovery,
    when an interrupted upgrade must be undone first.
    """

    workspace: str
    workspace_version: int
    target_version: int
    steps: tuple[UpgradeStep, ...]
    interrupted: bool
    backup_dir: str
    recovery: RecoveryPlan | None


_held: ContextVar[frozenset[Path]] = ContextVar("workspace_access", default=frozenset())


def _sync(directory: Path) -> None:
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write(path: Path, data: bytes, mode: int = 0o600) -> None:
    if not path.parent.exists():
        _mkdir(path.parent)
    fd, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            os.fchmod(stream.fileno(), mode)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        _sync(path.parent)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _mkdir(path: Path) -> None:
    if not path.exists():
        _mkdir(path.parent)
        path.mkdir(mode=0o700)
        _sync(path.parent)


class WorkspaceUpgradeFileSystemProvider:
    """Hold shared access for normal work; take exclusive access only for an explicit upgrade."""

    def __init__(
        self,
        root: Path,
        *,
        current_version: int | None = None,
        migrations: Mapping[int, WorkspaceMigration] | None = None,
    ) -> None:
        self.root = root.expanduser().resolve()
        self.current_version = CURRENT_WORKSPACE_VERSION if current_version is None else current_version
        self.migrations = WORKSPACE_MIGRATIONS if migrations is None else migrations

    def _path(self, name: str) -> Path:
        relative = Path(name)
        if (
            relative.is_absolute()
            or not relative.parts
            or relative.as_posix() != name
            or any(part in (".", "..") for part in relative.parts)
        ):
            raise ValueError(f"Unsafe workspace migration path: {name}")
        path = self.root
        for part in relative.parts:
            path = path / part
            if path.is_symlink():
                raise ValueError(f"Workspace migration refuses symlink: {path}")
        return path

    def _version(self) -> int | None:
        path = self._path(".workspace-version")
        if not path.exists():
            return None
        raw = path.read_text().strip()
        if not raw.isascii() or not raw.isdecimal() or int(raw) < 1:
            raise self._error(
                "malformed_version",
                f"Invalid workspace version in {path}: {raw!r}.",
                NextStep(
                    "diagnose",
                    f"Inspect {path}. CSP writes one positive integer there. Find out what changed it,"
                    " such as another tool or a partial copy of the workspace. Do not edit the version"
                    " to force compatibility.",
                ),
            )
        version = int(raw)
        if version > self.current_version:
            raise self._error(
                "newer_format",
                f"Workspace format {version} requires a newer CSP CLI. This CLI supports format"
                f" {self.current_version}.",
                NextStep(
                    "use_newer_cli",
                    f"Run the original command with a CSP CLI that supports workspace format {version}."
                    " This CLI cannot use or convert the workspace. Do not edit the version.",
                ),
                recorded=version,
            )
        return version

    def _effective_version(self) -> int:
        version = self._version()
        return self._unstamped_version() if version is None else version

    def _refuse_incompatible(self) -> None:
        if self._path(".workspace-upgrade").exists():
            self.plan()
            raise self._error(
                "interrupted_upgrade",
                "A workspace upgrade was interrupted before it finished.",
                self._step("preview", "Preview the recovery and the conversions. This changes nothing.", check=True),
                self._step(
                    "recover",
                    "Restore the files the interrupted upgrade replaced from its retained backup,"
                    " then run the conversions again.",
                ),
                NextStep("retry", "Retry the original command after the upgrade succeeds."),
                recorded=self._version(),
            )
        version = self._effective_version()
        if version < self.current_version:
            self.plan()
            raise self._error(
                "older_format",
                f"Workspace format {version} is older than this CSP CLI, which uses format {self.current_version}.",
                self._step("preview", "Preview what the upgrade changes. This changes nothing.", check=True),
                self._step("upgrade", "Convert the workspace, keeping backups of the files it changes."),
                NextStep("retry", "Retry the original command after the upgrade succeeds."),
                recorded=version,
            )

    def _step(self, action: str, description: str, *, check: bool = False) -> NextStep:
        command = ("csp", "--workspace", str(self.root), "workspace", "upgrade", *(("--check",) if check else ()))
        return NextStep(action, description, command)

    def _error(
        self,
        condition: WorkspaceCondition,
        summary: str,
        *steps: NextStep,
        recorded: int | None = None,
        retryable: bool = False,
    ) -> WorkspaceVersionError:
        return WorkspaceVersionError(
            condition,
            summary,
            workspace=self.root,
            supported_version=self.current_version,
            recorded_version=recorded,
            retryable=retryable,
            next_steps=steps,
        )

    @contextmanager
    def access(self) -> Iterator[None]:
        """Hold shared access for one operation; refuse, never upgrade. Nested access reuses the lock.

        A missing stamp is recorded under the exclusive lock and the format is checked
        again under the shared lock, so CLIs of different versions cannot both start
        on a workspace that neither has stamped.
        """
        if self.root in _held.get():
            yield
            return
        self.root.mkdir(parents=True, exist_ok=True)
        with self._lock() as fd:
            fcntl.flock(fd, fcntl.LOCK_SH)
            self._refuse_incompatible()
            while self._version() is None:
                fcntl.flock(fd, fcntl.LOCK_UN)
                fcntl.flock(fd, fcntl.LOCK_EX)
                self._refuse_incompatible()
                if self._version() is None:
                    if resolve_vault_root(self.root).exists():
                        validate_baseline({name: self._read(name) for name in BASELINE_FILES})
                    _write(self._path(".workspace-version"), f"{self.current_version}\n".encode())
                fcntl.flock(fd, fcntl.LOCK_UN)
                fcntl.flock(fd, fcntl.LOCK_SH)
                self._refuse_incompatible()
            token = _held.set(_held.get() | {self.root})
            try:
                yield
            finally:
                _held.reset(token)

    @contextmanager
    def inspect(self) -> Iterator[None]:
        """Hold shared access to an existing workspace and refuse incompatible state, writing nothing."""
        if self.root in _held.get() or not self.root.is_dir():
            yield
            return
        with self._lock() as fd:
            fcntl.flock(fd, fcntl.LOCK_SH)
            self._refuse_incompatible()
            token = _held.set(_held.get() | {self.root})
            try:
                yield
            finally:
                _held.reset(token)

    def plan(self) -> UpgradePlan:
        """Describe the recovery and conversions an upgrade would run, without writing anything.

        Raises the structured refusal an upgrade would hit, before anything changes.
        """
        pending = self._path(".workspace-upgrade")
        recovery = None
        if pending.exists():
            identifier, manifest = self._recovery(pending)
            version = manifest.source_version
            recovery = RecoveryPlan(
                str(self.root / ".backups" / "workspace" / identifier),
                version,
                tuple(entry.path for entry in manifest.files),
            )
        else:
            version = self._effective_version()
        steps = []
        for source in range(version, self.current_version):
            migration = self.migrations.get(source)
            if migration is None:
                raise self._error(
                    "unsupported_upgrade",
                    f"No workspace migration from format {source} is included in this CSP CLI.",
                    NextStep(
                        "use_supported_cli",
                        f"Upgrade with a CSP CLI that includes conversions from workspace format {source}.",
                    ),
                    recorded=version,
                )
            if len(set(migration.paths)) != len(migration.paths):
                raise ValueError("Workspace migration paths must be unique")
            for name in migration.paths:
                self._migration_path(name)
            steps.append(UpgradeStep(source, source + 1, migration.paths, migration.description))
        backups = str(self.root / ".backups" / "workspace")
        return UpgradePlan(
            str(self.root), version, self.current_version, tuple(steps), recovery is not None, backups, recovery
        )

    def upgrade(self) -> UpgradePlan:
        """Restore any interrupted upgrade, then run every pending conversion; refuse while in use."""
        self.root.mkdir(parents=True, exist_ok=True)
        with self._lock() as fd:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise self._error(
                    "workspace_busy",
                    "Another CSP operation is using this workspace, such as a running command or an MCP tool call."
                    " The upgrade did not start.",
                    self._step("retry", "Retry the upgrade after that operation finishes."),
                    NextStep(
                        "identify_client",
                        "If the workspace stays busy, find which CSP client holds it before restarting anything.",
                    ),
                    retryable=True,
                ) from exc
            plan = self.plan()
            pending = self._path(".workspace-upgrade")
            if pending.exists():
                self._restore(pending)
            if self._version() is None:
                _write(self._path(".workspace-version"), f"{plan.workspace_version}\n".encode())
            for step in plan.steps:
                self._apply(step.source, self.migrations[step.source], pending)
            return plan

    @contextmanager
    def _lock(self) -> Iterator[int]:
        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            yield fd
        finally:
            os.close(fd)

    def _unstamped_version(self) -> int:
        """An existing vault without a stamp predates it, so it is the baseline format."""
        return 1 if resolve_vault_root(self.root).exists() else self.current_version

    def _migration_path(self, name: str) -> Path:
        parts = Path(name).parts
        if (
            len(parts) < 3
            or parts[0] != "vault"
            or parts[1] not in ("config", "data")
            or (parts[1] == "data" and parts[2] == "drafts")
        ):
            raise ValueError(f"Not a CLI configuration migration path: {name}")
        return self._path(name)

    def _read(self, name: str) -> bytes | None:
        path = self._path(name)
        if path.exists() and not path.is_file():
            raise ValueError(f"Workspace migration requires a regular file: {path}")
        return path.read_bytes() if path.exists() else None

    def _apply(self, source: int, migration: WorkspaceMigration, pending: Path) -> None:
        names = migration.paths
        if len(set(names)) != len(names):
            raise ValueError("Workspace migration paths must be unique")
        for name in names:
            self._migration_path(name)
        before = {name: self._read(name) for name in names}
        after = dict(migration.convert(dict(before)))
        if after.keys() != before.keys() or any(
            value is not None and not isinstance(value, bytes) for value in after.values()
        ):
            raise ValueError("Workspace migration must return validated bytes or None for every declared path")
        backup = self._path(f".backups/workspace/{uuid4().hex}")
        _mkdir(backup)
        entries = []
        for index, name in enumerate(names):
            path = self._path(name)
            mode = stat.S_IMODE(path.stat().st_mode) if before[name] is not None else 0o600
            entries.append(_OriginalFile(path=name, present=before[name] is not None, mode=mode))
            original, replacement = before[name], after[name]
            if original is not None:
                _write(backup / f"{index}.before", original)
            if replacement is not None:
                _write(backup / f"{index}.after", replacement)
        manifest = _Recovery(format_version=1, source_version=source, target_version=source + 1, files=entries)
        _write(backup / "manifest.json", manifest.model_dump_json(by_alias=True).encode())
        _write(pending, backup.name.encode())
        try:
            for entry in entries:
                self._replace(entry.path, after[entry.path], entry.mode)
            _write(self._path(".workspace-version"), f"{source + 1}\n".encode())
            pending.unlink()
            _sync(self.root)
        except Exception:
            if pending.exists():
                self._restore(pending)
            raise

    def _replace(self, name: str, content: bytes | None, mode: int) -> None:
        path = self._path(name)
        if content is not None:
            _write(path, content, mode)
        elif path.exists():
            path.unlink()
            _sync(path.parent)

    def _recovery(self, pending: Path) -> tuple[str, _Recovery]:
        """Validate an interrupted upgrade's record and backup without changing anything."""
        identifier = pending.read_text()
        if len(identifier) != 32 or any(char not in "0123456789abcdef" for char in identifier):
            raise self._invalid_recovery(
                f"The interrupted upgrade record {pending} is not a valid recovery identifier."
            )
        backup = f".backups/workspace/{identifier}"
        try:
            manifest = _Recovery.model_validate_json(self._path(f"{backup}/manifest.json").read_bytes())
        except (OSError, ValueError) as exc:
            raise self._invalid_recovery(f"The interrupted upgrade's backup manifest cannot be read: {exc}") from exc
        if manifest.target_version != manifest.source_version + 1:
            raise self._invalid_recovery(
                f"The interrupted upgrade's manifest records format {manifest.source_version} to"
                f" {manifest.target_version}, which is not one step."
            )
        if manifest.target_version > self.current_version:
            raise self._error(
                "newer_format",
                f"The interrupted upgrade targets workspace format {manifest.target_version}, which requires a newer"
                f" CSP CLI. This CLI supports format {self.current_version} and cannot recover it.",
                NextStep(
                    "use_newer_cli",
                    f"Recover with a CSP CLI that supports workspace format {manifest.target_version}, by running"
                    " the upgrade with that CLI. Do not delete the recovery record or edit the version.",
                    ("csp", "--workspace", str(self.root), "workspace", "upgrade"),
                ),
                recorded=manifest.target_version,
            )
        version = self._version()
        if version not in (manifest.source_version, manifest.target_version):
            raise self._invalid_recovery(
                f"Workspace version {version} does not match the interrupted upgrade from format"
                f" {manifest.source_version} to {manifest.target_version}."
            )
        names = [entry.path for entry in manifest.files]
        if len(names) != len(set(names)):
            raise self._invalid_recovery("The interrupted upgrade's manifest lists a file more than once.")
        for index, entry in enumerate(manifest.files):
            try:
                self._migration_path(entry.path)
            except ValueError as exc:
                raise self._invalid_recovery(f"The interrupted upgrade's manifest names an unsafe path: {exc}") from exc
            if entry.present and not self._path(f"{backup}/{index}.before").is_file():
                raise self._invalid_recovery(f"The backup of {entry.path} is missing from {self.root / backup}.")
        return identifier, manifest

    def _invalid_recovery(self, summary: str) -> WorkspaceVersionError:
        return self._error(
            "invalid_recovery",
            summary,
            NextStep(
                "diagnose",
                f"Inspect {self.root / '.workspace-upgrade'} and the backup it names under"
                f" {self.root / '.backups' / 'workspace'}. Find out what changed them. Do not delete the record"
                " or edit the version to force compatibility.",
            ),
            recorded=None,
        )

    def _restore(self, pending: Path) -> None:
        identifier, manifest = self._recovery(pending)
        originals = [
            self._path(f".backups/workspace/{identifier}/{index}.before").read_bytes() if entry.present else None
            for index, entry in enumerate(manifest.files)
        ]
        for entry, content in zip(manifest.files, originals, strict=True):
            self._replace(entry.path, content, entry.mode)
        _write(self._path(".workspace-version"), f"{manifest.source_version}\n".encode())
        pending.unlink()
        _sync(self.root)
