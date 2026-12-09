"""Local-only state about a craft, kept outside its folder at ``<root>/<craft_id>/``.

``preferences.yml`` holds resolved values, ``audits/<hash>.audit.yaml`` holds one record per audited
content: every auditor's result, the reviewed files, and the policy that ran them.
"""

import fcntl
import hashlib
import stat
from collections.abc import Collection, Iterable, Mapping
from pathlib import Path

import yaml
from csp_sdk.model.documents import MAX_FILE_BYTES
from csp_sdk.model.errors import CspError, InvalidDataError
from csp_sdk.model.identity import DIGEST, CraftUri, exact_store, matches
from csp_sdk.model.identity import craft_id as validate_craft_id
from csp_sdk.model.preferences import is_resolved_value

from csp.formats.auditors import AUDIT_CONTEXTS, AuditContext, PipelineAuditRecord, parse_audit_record
from csp.formats.craft_state import PREFERENCES_FILE
from csp.formats.preferences import parse_preferences
from csp.workspace.providers._io import resolve_dir, write_text_atomic

AUDITS_DIRNAME = "audits"
AUDIT_RECORD_SUFFIX = ".audit.yaml"


def parse_saved_preferences(raw: bytes, *, keys: Iterable[str] | None = None) -> dict:
    """Read store-scoped values and check unconfirmed keys against the selected revision."""
    values = parse_preferences(raw)
    declared = set(keys) if keys is not None else None
    for key, entry in values.items():
        if isinstance(entry, (str, bool, int, float)):
            entry = values[key] = {"value": entry}
        if (
            not isinstance(entry, dict)
            or entry.keys() - {"value", "acquire"}
            or not is_resolved_value(entry.get("value"))
            or ("acquire" in entry and not isinstance(entry["acquire"], str))
        ):
            raise InvalidDataError(
                key, "expected a saved value and optional acquisition text", code="invalid_preference"
            )
        if declared is not None and key not in declared and "acquire" not in entry:
            raise InvalidDataError(key, "key has no declared preference", code="undeclared_preference")
    return values


def read_preferences_file(prefs_path: Path) -> dict:
    """Read a ``preferences.yml`` into a ``{key: value}`` dict, or ``{}`` when absent.

    Raises ``ValueError`` when the file exists but is not a valid YAML mapping.
    """
    if not prefs_path.exists():
        return {}
    try:
        data = yaml.safe_load(prefs_path.read_text())
    except yaml.YAMLError as exc:
        raise ValueError(f"{PREFERENCES_FILE} is not valid YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{PREFERENCES_FILE} must be a YAML mapping, got {type(data).__name__}")
    return data


def write_preferences_file(prefs_path: Path, label: str, data: dict) -> None:
    """Write *data* as a ``preferences.yml`` at *prefs_path* (deterministic, always valid YAML)."""
    prefs_path.parent.mkdir(parents=True, exist_ok=True)
    header = f"# Preferences for {label}.\n# This file is LOCAL ONLY and is never published.\n"
    write_text_atomic(prefs_path, header + yaml.safe_dump(data, sort_keys=False))


def _read_audit_record(path: Path) -> PipelineAuditRecord | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"{path} is not a regular file")
    with path.open("rb") as stream:
        raw = stream.read(MAX_FILE_BYTES + 1)
    try:
        return parse_audit_record(raw, str(path))
    except CspError as exc:
        raise ValueError(f"{path} is not a valid audit record: {exc}") from exc


class CraftStateFileSystemProvider:
    """File-system access to ``<root>/<craft_id>/``: preferences and audit records."""

    def __init__(self, root: Path) -> None:
        self._root = resolve_dir(root)

    @property
    def directory(self) -> Path:
        """Root directory managed by this provider. For display and logging only."""
        return self._root

    def _craft_dir(self, craft_id: str) -> Path:
        try:
            validate_craft_id(craft_id)
        except CspError as exc:
            raise ValueError(f"invalid craft id: {craft_id!r}") from exc
        return self._root / craft_id

    def _record_path(self, craft_id: str, content_hash: str, context: AuditContext) -> Path:
        try:
            matches(f"sha256:{content_hash}", DIGEST, "audit content hash")
        except CspError as exc:
            raise ValueError(str(exc)) from exc
        if context not in AUDIT_CONTEXTS:
            raise ValueError(f"unknown audit context: {context!r}")
        return self._craft_dir(craft_id) / AUDITS_DIRNAME / context / f"{content_hash}{AUDIT_RECORD_SUFFIX}"

    def _record_paths(self, craft_id: str) -> list[Path]:
        audits = self._craft_dir(craft_id) / AUDITS_DIRNAME
        return [path for context in AUDIT_CONTEXTS for path in (audits / context).glob(f"*{AUDIT_RECORD_SUFFIX}")]

    # -- preferences ------------------------------------------------------

    def preferences_path(self, uri: CraftUri) -> Path:
        """Store-scoped preference path shared by every revision of this craft."""
        store = hashlib.sha256(str(exact_store(uri.store)).encode()).hexdigest()
        return self._craft_dir(uri.id) / store / PREFERENCES_FILE

    def read_preferences_bytes(self, uri: CraftUri) -> bytes | None:
        """Read a bounded preference document for validation, or None when absent."""
        path = self.preferences_path(uri)
        try:
            info = path.lstat()
        except FileNotFoundError:
            return None
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("expected a regular preferences.yml file")
        with path.open("rb") as stream:
            return stream.read(MAX_FILE_BYTES + 1)

    def _saved_preferences(self, uri: CraftUri) -> dict:
        raw = self.read_preferences_bytes(uri)
        return {} if raw is None else parse_saved_preferences(raw)

    def read_preferences(self, uri: CraftUri, *, acquisitions: Mapping[str, str] | None = None) -> dict:
        """Return stored values, restricted to matching confirmations when acquisitions are given."""
        return {
            key: entry["value"]
            for key, entry in self._saved_preferences(uri).items()
            if acquisitions is None or key in acquisitions and entry.get("acquire") == acquisitions[key]
        }

    def write_preferences(
        self,
        uri: CraftUri,
        updates: Mapping,
        *,
        confirmed: Mapping[str, str] | None = None,
        discard: Collection[str] = (),
    ) -> set[str]:
        """Merge local values without allowing a suggestion to overwrite a confirmation."""
        path = self.preferences_path(uri)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.with_name(f".{path.name}.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                saved = self._saved_preferences(uri)
            except (ValueError, CspError):
                if confirmed is None:
                    raise
                saved = {}
            for key in discard:
                if "acquire" not in saved.get(key, {}):
                    saved.pop(key, None)
            for key, value in updates.items():
                if confirmed is not None:
                    saved[key] = {"value": value, "acquire": confirmed[key]}
                elif "acquire" not in saved.get(key, {}):
                    saved[key] = {"value": value}
            write_preferences_file(path, str(CraftUri(uri.store, uri.id)), saved)
            return {key for key, acquire in (confirmed or {}).items() if saved.get(key, {}).get("acquire") == acquire}

    # -- audit records ----------------------------------------------------

    def read_audit_record(
        self, craft_id: str, content_hash: str, *, context: AuditContext
    ) -> PipelineAuditRecord | None:
        """Return the *context* record for this content, or ``None`` when there is none.

        Raises ``ValueError`` when the record exists but is corrupt.
        """
        return _read_audit_record(self._record_path(craft_id, content_hash, context))

    def write_audit_record(
        self, craft_id: str, content_hash: str, record: PipelineAuditRecord, *, context: AuditContext
    ) -> None:
        """Replace the *context* record for this content."""
        path = self._record_path(craft_id, content_hash, context)
        text = yaml.safe_dump(record.model_dump(mode="json", by_alias=True), sort_keys=False)
        if len(text.encode("utf-8")) > MAX_FILE_BYTES:
            raise ValueError(f"audit record exceeds {MAX_FILE_BYTES} bytes")
        path.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(path, text)

    def has_audit_records(self, craft_id: str) -> bool:
        """Return whether any content of this craft has a record, under any policy."""
        return bool(self._record_paths(craft_id))
