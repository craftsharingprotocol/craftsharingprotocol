"""Pure CSP-environment assembly cores.

These functions build the environment dict from already-resolved pieces and
walk it for a key. The ws reads live in ``csp.workspace.env``,
which feeds the resolved data here.
"""

from __future__ import annotations

from typing import Any

from csp.io import dump_jsonl_line


def assemble_env(
    *,
    csp_version: str,
    workspace: str,
    plugin: dict[str, Any],
    telemetry: dict[str, Any],
    draft_store: dict[str, Any],
    paths: dict[str, str],
    plugin_root_str: str,
    plugin_version: str,
) -> dict[str, Any]:
    """Assemble the full CSP environment dict from resolved pieces."""
    return {
        "csp": {
            "version": csp_version,
            "workspace": workspace,
        },
        "telemetry": telemetry,
        "draft_store": draft_store,
        "paths": paths,
        "plugin": {
            **plugin,
            "root": plugin_root_str,
            "version": plugin_version,
        },
    }


def resolve_key(env: dict[str, Any], key: str) -> str | None:
    """Resolve a single dotted *key* from an already-assembled CSP *env* dict.

    Returns the value as a string, empty when the key is present with no value,
    or ``None`` if the key is unknown.
    """
    node: Any = env
    for part in key.split("."):
        if isinstance(node, dict) and part in node:
            node = node[part]
        else:
            return None

    if node is None:
        return ""
    if isinstance(node, dict):
        return dump_jsonl_line(node)
    return str(node)
