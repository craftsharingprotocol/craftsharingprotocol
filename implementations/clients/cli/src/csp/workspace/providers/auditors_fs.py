"""AuditorsFileSystemProvider: file-system access layer for auditors.yml."""

import os
from pathlib import Path

import yaml
from csp_sdk.model.errors import InvalidDataError

from csp.formats.auditors import AUDITORS_FILE, AuditorRegistry, parse_registry
from csp.workspace.providers._io import create_text_exclusive, resolve_dir, write_text_atomic


class AuditorsFileSystemProvider:
    """File-system access layer for ``<config>/auditors.yml``.

    A missing, empty, or malformed registry is an error. There is no default pipeline.
    """

    def __init__(self, root: Path) -> None:
        self._path = resolve_dir(root) / AUDITORS_FILE

    @property
    def path(self) -> Path:
        """Return the registry's absolute path. Relative auditor commands resolve against its directory."""
        return self._path

    def load(self) -> AuditorRegistry:
        """Load and validate the registry."""
        try:
            raw = self._path.read_bytes()
        except FileNotFoundError:
            raise ValueError(f"auditor registry not found: {self._path}") from None
        try:
            return parse_registry(raw)
        except InvalidDataError as exc:
            raise ValueError(f"invalid auditor registry {self._path}: {exc}") from exc

    def init(self, default: AuditorRegistry) -> bool:
        """Create the registry from *default* when absent. An existing registry is validated and kept."""
        if not self._path.exists() and not self._path.is_symlink():
            self._path.parent.mkdir(parents=True, exist_ok=True)
            text = yaml.safe_dump(default.model_dump(mode="json", by_alias=True), sort_keys=False)
            if create_text_exclusive(self._path, text):
                return True
        self.load()
        return False

    def rebind(self, default: AuditorRegistry) -> bool:
        """Point a generated auditor command at this installation's interpreter when the one it names is gone.

        Only an auditor that *default* also names, whose command has the generated shape (an interpreter, then
        the same arguments), is considered. A command whose interpreter still runs, or that was written by hand
        in another shape, is left as it is. Only the interpreter's scalar is rewritten, so the rest of the file,
        comments included, is kept. Returns whether anything changed.
        """
        current = self.load()
        text = self._path.read_text(encoding="utf-8")
        edits: list[tuple[int, int, str]] = []
        for name, wanted in default.auditors.items():
            existing = current.auditors.get(name)
            if existing is None:
                continue
            old, new = list(existing.command), list(wanted.command)
            if len(old) != len(new) or old[1:] != new[1:] or old[0] == new[0] or os.access(old[0], os.X_OK):
                continue
            node = _interpreter_node(text, name)
            if node is None:
                raise ValueError(f"cannot update the interpreter of auditor {name!r} in {self._path}; edit it by hand")
            edits.append((node.start_mark.index, node.end_mark.index, _scalar(new[0])))
        for start, end, scalar in sorted(edits, reverse=True):
            text = text[:start] + scalar + text[end:]
        if edits:
            write_text_atomic(self._path, text)
            self.load()
        return bool(edits)


def _interpreter_node(text: str, auditor: str) -> yaml.ScalarNode | None:
    """The YAML node holding the first element of *auditor*'s command, or ``None`` when it is not a plain scalar."""
    root = yaml.compose(text)
    if not isinstance(root, yaml.MappingNode):
        return None
    for key, value in root.value:
        if key.value == "auditors" and isinstance(value, yaml.MappingNode):
            for name, registration in value.value:
                if name.value == auditor and isinstance(registration, yaml.MappingNode):
                    for field, command in registration.value:
                        if field.value == "command" and isinstance(command, yaml.SequenceNode) and command.value:
                            first = command.value[0]
                            return first if isinstance(first, yaml.ScalarNode) else None
    return None


def _scalar(value: str) -> str:
    """*value* encoded as one YAML scalar."""
    return yaml.safe_dump(value, width=2**30).removesuffix("\n...\n").removesuffix("\n")
