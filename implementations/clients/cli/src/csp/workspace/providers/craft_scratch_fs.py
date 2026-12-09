"""Craft working copies and their publication preparation, in one scratch run per operation.

A run is ``.scratch/crafts/<run>/`` and holds the folders of the crafts it works on:

    <craft-id>/base              the pinned revision an editable copy was staged from
    <craft-id>/preparation.json  what a cleaned copy was prepared for, and what happened to each destination
    <craft-id>/craft/            the files, and nothing else

Only ``craft/`` is submitted. Nothing here is a craft loading or discovery source.
"""

from __future__ import annotations

import fcntl
import os
import shutil
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from csp_sdk.model.errors import CspError
from csp_sdk.model.identity import CraftUri, StoreUri
from csp_sdk.model.identity import craft_id as validate_craft_id
from csp_sdk.model.revision import File
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator, model_validator

from csp.formats.sharing import Digest, SharingConditions
from csp.workspace.providers._io import write_text_atomic
from csp.workspace.providers.scratch_fs import ScratchFileSystemProvider, ScratchKind, ScratchRun

CRAFT_DIR = "craft"
BASE_FILE = "base"
PREPARATION_FILE = "preparation.json"


class WorkingCopyExistsError(ValueError):
    """A working copy of the craft holds edits that staging would discard."""


class Preparation(BaseModel):
    """One snapshot reviewed for every selected destination."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    destinations: dict[str, SharingConditions] = Field(min_length=1)
    source_uri: str | None = None
    revision: Digest | None = Field(default=None, validation_alias=AliasChoices("revision", "craft_digest"))
    questions: list[str] = Field(default_factory=list)
    outcomes: dict[str, Literal["published", "unknown"]] = Field(default_factory=dict)

    @field_validator("destinations")
    @classmethod
    def valid_destinations(cls, value: dict[str, SharingConditions]) -> dict[str, SharingConditions]:
        for uri in value:
            StoreUri(uri)
        return value

    @field_validator("source_uri")
    @classmethod
    def pinned_source(cls, value: str | None) -> str | None:
        if value is not None and CraftUri.parse(value).digest is None:
            raise ValueError("the preparation source must be pinned")
        return value

    @model_validator(mode="after")
    def known_outcomes(self) -> Preparation:
        if not self.outcomes.keys() <= self.destinations.keys():
            raise ValueError("publication outcomes must name selected destinations")
        return self


def _valid(craft_id: str) -> str:
    try:
        return validate_craft_id(craft_id)
    except CspError as exc:
        raise ValueError(f"invalid craft id: {craft_id!r}") from exc


@dataclass(frozen=True)
class CraftCopy:
    """One craft's folder inside a run."""

    run: ScratchRun
    craft_id: str

    @property
    def entry(self) -> Path:
        return self.run.path / self.craft_id

    @property
    def path(self) -> Path:
        return self.entry / CRAFT_DIR


class CraftScratchFileSystemProvider:
    """Stage editable copies of published revisions and prepare cleaned copies for publication."""

    def __init__(self, scratch: ScratchFileSystemProvider) -> None:
        self._scratch = scratch

    # -- editable copies ---------------------------------------------------------------------

    def check_free(self, craft_id: str) -> None:
        """Raise ``WorkingCopyExistsError`` when the craft already has an editable copy."""
        for copy in self._copies(craft_id):
            if (copy.entry / BASE_FILE).is_file():
                raise self._exists(copy)

    def stage(self, craft_id: str, base: str, files: Iterable[File], *, replace: bool = False) -> CraftCopy:
        """Write *files* as an editable copy staged from the pinned *base*, in a run of its own.

        An existing copy is kept unless *replace* is set. The new copy is complete before an old one is
        removed, so a failed write never loses earlier edits. A copy another process staged meanwhile is
        never overwritten without *replace*.
        """
        copy = self._new_copy(craft_id)
        try:
            self._write_files(copy.path, files)
            write_text_atomic(copy.entry / BASE_FILE, base + "\n")
            with self._craft_lock(craft_id):
                existing = [
                    other
                    for other in self._copies(craft_id)
                    if other.run.id != copy.run.id and (other.entry / BASE_FILE).is_file()
                ]
                if existing and not replace:
                    raise self._exists(existing[0])
                for other in existing:
                    self._remove(other)
        except BaseException:
            self._remove(copy)
            raise
        return copy

    def retire(self, craft_id: str, base_digest: str) -> Path | None:
        """Remove the craft's editable copy staged from the revision *base_digest*.

        Return the removed folder, or ``None`` when there is no such copy.
        """
        with self._craft_lock(craft_id):
            for copy in self._copies(craft_id):
                staged_from = self._base(copy)
                if staged_from is not None and CraftUri.parse(staged_from).digest == base_digest:
                    self._remove(copy)
                    return copy.path
        return None

    # -- prepared copies ---------------------------------------------------------------------

    def prepare(
        self,
        craft_id: str,
        files: Iterable[File],
        preparation: Preparation,
        *,
        run: ScratchRun | None = None,
        replace_pending: bool = False,
    ) -> CraftCopy:
        """Write *files* as the craft's prepared copy, with its record.

        With *run*, the editable copy of that run is replaced by the prepared one and keeps its ``base``.
        Otherwise a new run holds it. Earlier prepared copies of the craft are replaced, unless one has an
        unknown publication outcome and *replace_pending* is not set.
        """
        with self._craft_lock(craft_id):
            copies = self._copies(craft_id)
            if not replace_pending and any(self._pending(copy) for copy in copies):
                raise ValueError(
                    "There is a pending publication. Retry the same publish first. "
                    "After reviewing each destination, use --replace-pending to replace the copy and its record"
                )
            if run is None:
                target = self._new_copy(craft_id)
            else:
                target = CraftCopy(run, craft_id)
                if not target.entry.is_dir():
                    raise ValueError(f"run {run.id} holds no working copy of {craft_id}")
            try:
                self._record(target, preparation)
                self._replace_files(target, files)
            except OSError:
                if run is None:
                    self._remove(target)
                else:
                    (target.entry / PREPARATION_FILE).unlink(missing_ok=True)
                raise
            for copy in copies:
                if copy.run.id != target.run.id and (copy.entry / PREPARATION_FILE).is_file():
                    self._remove(copy)
            return target

    def record(self, copy: CraftCopy, preparation: Preparation) -> None:
        self._record(copy, preparation)

    def preparation_for(self, path: Path) -> Preparation | None:
        """The preparation of the copy at *path*, ``None`` for an editable or unrelated folder."""
        copy = self.copy_at(path)
        if copy is None:
            return None
        record = copy.entry / PREPARATION_FILE
        if not record.is_file():
            if (copy.entry / BASE_FILE).is_file():
                return None
            raise ValueError("preparation record is missing; clean the craft again and review it")
        try:
            return Preparation.model_validate_json(record.read_bytes())
        except ValueError as exc:
            raise ValueError("preparation record is invalid; clean the craft again and review it") from exc

    def outcome(self, path: Path, store: StoreUri, value: Literal["published", "unknown"] | None) -> Preparation:
        """Record what happened when publishing the copy at *path* to *store*."""
        copy = self.copy_at(path)
        preparation = self.preparation_for(path)
        if copy is None or preparation is None or str(store) not in preparation.destinations:
            raise ValueError("publication outcome requires a prepared destination")
        outcomes = dict(preparation.outcomes)
        if value is None:
            outcomes.pop(str(store), None)
        else:
            outcomes[str(store)] = value
        preparation = preparation.model_copy(update={"outcomes": outcomes})
        self._record(copy, preparation)
        return preparation

    @contextmanager
    def lock(self, path: Path) -> Iterator[None]:
        """Serialize replacing a prepared copy with recording its publication outcome."""
        copy = self.copy_at(path)
        if copy is None:
            yield
            return
        with self._craft_lock(copy.craft_id):
            yield

    # -- any copy ----------------------------------------------------------------------------

    def copy_at(self, path: Path) -> CraftCopy | None:
        """The copy whose ``craft`` folder is *path*, or ``None`` when *path* is not one."""
        resolved = path.resolve()
        entry = resolved.parent
        run_dir = entry.parent
        try:
            validate_craft_id(entry.name)
        except CspError:
            return None
        if resolved.name != CRAFT_DIR or run_dir.parent != self._scratch.kind_dir(ScratchKind.CRAFTS).resolve():
            return None
        for run in self._scratch.runs(ScratchKind.CRAFTS):
            if run.path.resolve() == run_dir:
                copy = CraftCopy(run, entry.name)
                return copy if copy.entry.is_dir() and not copy.entry.is_symlink() else None
        return None

    def read_file(self, copy: CraftCopy, path: str) -> bytes:
        return (copy.path / path).read_bytes()

    def write_file(self, copy: CraftCopy, path: str, content: bytes) -> None:
        with self._scratch.use(ScratchKind.CRAFTS, copy.run.id):
            (copy.path / path).write_bytes(content)

    def restore_files(self, copy: CraftCopy, files: Iterable[File]) -> None:
        """Put *files* back as the copy's files and forget its preparation. It leaves an editable copy."""
        self._replace_files(copy, files)
        self.discard_preparation(copy)

    def discard_preparation(self, copy: CraftCopy) -> None:
        """Forget that the copy was prepared, and keep its files as an editable copy."""
        (copy.entry / PREPARATION_FILE).unlink(missing_ok=True)

    def clear(self, copy: CraftCopy) -> None:
        """Remove the copy, and its run once nothing else is left in it."""
        self._remove(copy)

    # -- internals ---------------------------------------------------------------------------

    def _new_copy(self, craft_id: str) -> CraftCopy:
        _valid(craft_id)
        run = self._scratch.allocate(ScratchKind.CRAFTS)
        (run.path / craft_id).mkdir(mode=0o700)
        return CraftCopy(run, craft_id)

    def _copies(self, craft_id: str) -> list[CraftCopy]:
        _valid(craft_id)
        copies = (CraftCopy(run, craft_id) for run in self._scratch.runs(ScratchKind.CRAFTS))
        return [copy for copy in copies if copy.entry.is_dir() and not copy.entry.is_symlink()]

    def _base(self, copy: CraftCopy) -> str | None:
        base = copy.entry / BASE_FILE
        return base.read_text(encoding="utf-8").strip() if base.is_file() else None

    def _exists(self, copy: CraftCopy) -> WorkingCopyExistsError:
        return WorkingCopyExistsError(
            f"a working copy of {copy.craft_id} already exists at {copy.path}, staged from "
            f"{self._base(copy) or 'unknown'}. Edit it, or stage again with --replace to discard it"
        )

    def _pending(self, copy: CraftCopy) -> bool:
        record = copy.entry / PREPARATION_FILE
        if not record.is_file():
            return False
        return "unknown" in Preparation.model_validate_json(record.read_bytes()).outcomes.values()

    def _record(self, copy: CraftCopy, preparation: Preparation) -> None:
        with self._scratch.use(ScratchKind.CRAFTS, copy.run.id):
            write_text_atomic(copy.entry / PREPARATION_FILE, preparation.model_dump_json(by_alias=True))

    def _replace_files(self, copy: CraftCopy, files: Iterable[File]) -> None:
        with self._scratch.use(ScratchKind.CRAFTS, copy.run.id):
            fresh = copy.entry / f".{CRAFT_DIR}.new"
            shutil.rmtree(fresh, ignore_errors=True)
            try:
                self._write_files(fresh, files)
                previous = copy.entry / f".{CRAFT_DIR}.old"
                replacing = copy.path.exists()
                if replacing:
                    os.replace(copy.path, previous)
                try:
                    os.replace(fresh, copy.path)
                except OSError:
                    if replacing:
                        os.replace(previous, copy.path)
                    raise
                shutil.rmtree(previous, ignore_errors=True)
            finally:
                shutil.rmtree(fresh, ignore_errors=True)

    @staticmethod
    def _write_files(directory: Path, files: Iterable[File]) -> None:
        directory.mkdir(mode=0o700, parents=True)
        for file in files:
            path = directory / file.path
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            path.write_bytes(file.content)
            if file.executable:
                path.chmod(path.stat().st_mode | 0o111)

    def _remove(self, copy: CraftCopy) -> None:
        self._scratch.discard_entry(copy.entry)

    @contextmanager
    def _craft_lock(self, craft_id: str) -> Iterator[None]:
        _valid(craft_id)
        path = self._scratch.kind_dir(ScratchKind.CRAFTS) / f".{craft_id}.lock"
        with path.open("a", encoding="utf-8") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield
