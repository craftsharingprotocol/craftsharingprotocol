"""Provider for Claude Code's settings.json file."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from csp.workspace.providers._io import write_text_atomic


def load_claude_settings(path: Path) -> dict[str, Any]:
    """Return parsed Claude settings JSON, or {} if absent or invalid."""
    try:
        parsed = json.loads(path.read_text())
        return parsed if isinstance(parsed, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _load_strict(path: Path) -> dict[str, Any]:
    """Return parsed Claude settings JSON for mutation, or {} if absent.

    Unlike :func:`load_claude_settings`, this is strict: malformed JSON or a
    non-object root raises rather than silently discarding the user's
    existing configuration.
    """
    try:
        raw = path.read_text()
    except FileNotFoundError:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid JSON in {path}: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ValueError(f"invalid Claude settings in {path}: expected a JSON object")
    return parsed


def ensure_workspace_permissions(path: Path, workspace_path: str) -> bool:
    """Persist Claude sandbox and tool grants for one CSP workspace atomically."""
    if not workspace_path.strip():
        raise ValueError("workspace path must not be empty")
    settings = _load_strict(path)
    sandbox = settings.setdefault("sandbox", {})
    if not isinstance(sandbox, dict):
        raise ValueError(f"invalid Claude settings in {path}: sandbox must be an object")
    filesystem = sandbox.setdefault("filesystem", {})
    if not isinstance(filesystem, dict):
        raise ValueError(f"invalid Claude settings in {path}: sandbox.filesystem must be an object")
    allowed_write = filesystem.setdefault("allowWrite", [])
    if not isinstance(allowed_write, list) or not all(isinstance(item, str) for item in allowed_write):
        raise ValueError(f"invalid Claude settings in {path}: sandbox.filesystem.allowWrite must be a string array")
    permissions = settings.setdefault("permissions", {})
    if not isinstance(permissions, dict):
        raise ValueError(f"invalid Claude settings in {path}: permissions must be an object")
    allow = permissions.setdefault("allow", [])
    if not isinstance(allow, list) or not all(isinstance(item, str) for item in allow):
        raise ValueError(f"invalid Claude settings in {path}: permissions.allow must be a string array")

    changed = False
    for entries, required in (
        (allowed_write, [workspace_path]),
        (
            allow,
            [
                f"{prefix}({_tool_rule_anchor(workspace_path)}/**)"
                for prefix in dict.fromkeys(_WORKSPACE_TOOL_RULES.values())
            ],
        ),
    ):
        for entry in required:
            if entry not in entries:
                entries.append(entry)
                changed = True
    if changed:
        path.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(path, json.dumps(settings, indent=2) + "\n")
    return changed


# Native CSP subagents inherit session permissions and cannot request approval.
# Claude's Read(path) covers reading tools; Edit(path) covers writing tools.
_WORKSPACE_TOOL_RULES = {"Read": "Read", "Write": "Edit", "Glob": "Read"}
REQUIRED_WORKSPACE_TOOLS = tuple(_WORKSPACE_TOOL_RULES)


def _tool_rule_anchor(path: str) -> str:
    """Spell *path* as a Read or Edit rule: ``//`` marks a filesystem-absolute path, ``~/`` the home directory."""
    return f"/{path}" if path.startswith("/") else path


def _tool_rule_path(pattern: str) -> str | None:
    """Return the standard path a Read or Edit rule pattern names, or None when it is not absolute.

    A single leading ``/`` anchors at the settings source, so it names no fixed directory.
    """
    if pattern == "~" or pattern.startswith("~/"):
        return pattern
    if pattern.startswith("//"):
        return pattern[1:]
    return None


def _covers_workspace(grant: str, workspace_path: str) -> bool:
    def absolute(value: str) -> Path:
        if value == "~" or value.startswith("~/"):
            return (Path.home() / value[2:]).resolve()
        return Path(value).resolve()

    if not grant or (not grant.startswith("~/") and grant != "~" and not Path(grant).is_absolute()):
        return False
    if any(char in grant for char in "*?["):
        return False
    return absolute(workspace_path).is_relative_to(absolute(grant))


def _tool_rule_covers_workspace(entry: str, prefix: str, workspace_path: str) -> bool:
    if not (entry.startswith(f"{prefix}(") and entry.endswith("/**)")):
        return False
    path = _tool_rule_path(entry[len(prefix) + 1 : -1])
    if path is None:
        return False
    return _covers_workspace(path.removesuffix("/**") or "/", workspace_path)


def missing_workspace_permissions(path: Path, workspace_path: str) -> list[str]:
    """Return missing Claude grants for the selected workspace, without writing settings."""
    settings = load_claude_settings(path)
    permissions = settings.get("permissions")
    allow = permissions.get("allow") if isinstance(permissions, dict) else None
    entries = [entry for entry in allow if isinstance(entry, str)] if isinstance(allow, list) else []
    missing = [
        tool
        for tool, prefix in _WORKSPACE_TOOL_RULES.items()
        if not any(entry == tool or _tool_rule_covers_workspace(entry, prefix, workspace_path) for entry in entries)
    ]
    sandbox = settings.get("sandbox")
    filesystem = sandbox.get("filesystem") if isinstance(sandbox, dict) else None
    allowed_write = filesystem.get("allowWrite") if isinstance(filesystem, dict) else None
    if not isinstance(allowed_write, list) or not any(
        isinstance(entry, str) and _covers_workspace(entry, workspace_path) for entry in allowed_write
    ):
        missing.append("sandbox.filesystem.allowWrite")
    return missing
