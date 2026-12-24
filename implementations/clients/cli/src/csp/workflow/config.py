"""Validated local configuration updates."""

from __future__ import annotations

import json
from typing import Any

from pydantic import ValidationError

from csp.ops.config import resolve_key
from csp.store_uri import normalize_store_path
from csp.workspace import CspConfig, Workspace
from csp.workspace.providers.draft_store_fs import uri_problem

_MAP_KEY = "user_ids"
_SETTABLE_KEYS = frozenset(
    {
        "plugin.craft_hint.enabled",
        "plugin.craft_hint_reminder.enabled",
        "plugin.craft_used_notice.enabled",
        "plugin.workspace_permissions.enabled",
        "draft_store.store_uri",
        "draft_store.user_uri",
    }
)


def _directory_entry(value: str) -> tuple[str, str | None]:
    """Split ``<directory>=<identity>`` on its last ``=``, returning the canonical directory and the identity.

    The identity is ``None`` for ``null``, which removes the entry. A directory may contain ``=``, and an
    identity that is not valid after the split is rejected by the config model.
    """
    directory, separator, identity = value.rpartition("=")
    if not separator or not directory or not identity:
        raise ValueError(f"invalid value for {_MAP_KEY!r}: expected <directory>=<identity>, or <directory>=null")
    try:
        name = normalize_store_path(directory)
    except ValueError as exc:
        raise ValueError(f"invalid value for {_MAP_KEY!r}: {exc}. Use `csp config set-user-id` for a host.") from exc
    return name, None if identity == "null" else identity


def set_value(ws: Workspace, key: str, value: str) -> str:
    """Validate and persist one declared setting, or one directory entry of ``user_ids``.

    ``user_ids`` takes ``<directory>=<identity>``, which binds an identity to the stores at or beneath that
    directory. ``<directory>=null`` removes it.
    """
    if key == _MAP_KEY:
        name, bound = _directory_entry(value)
        return _update_value(ws, key, None, reset=False, name=name, bound=bound)
    try:
        parsed: Any = json.loads(value)
    except json.JSONDecodeError:
        parsed = value
    return _update_value(ws, key, parsed, reset=False)


def reset_value(ws: Workspace, key: str) -> str:
    """Remove one declared value so its schema fallback applies."""
    if key == _MAP_KEY:
        raise ValueError(f"{_MAP_KEY!r} cannot be reset; remove one entry with <directory>=null")
    return _update_value(ws, key, None, reset=True)


def set_telemetry_enabled(ws: Workspace, *, enabled: bool, acknowledge: bool = False) -> None:
    """Save telemetry consent while coordinating with delivery and event recording.

    *acknowledge* records the current notice version as the one the user chose against.
    """
    from csp.ops.analytics.notice import NOTICE_VERSION

    events = ws.events
    with events.send_lock(blocking=True), events.consent_lock():
        provider = ws.config_fs_provider()
        config = provider.load()
        if not enabled or not (provider.exists() and config.telemetry.enabled):
            events.discard_queue()
        update = {"enabled": enabled, **({"notice": NOTICE_VERSION} if acknowledge else {})}
        telemetry = config.telemetry.model_copy(update=update)
        provider.save(config.model_copy(update={"telemetry": telemetry}))


def _update_value(
    ws: Workspace, key: str, parsed: Any, *, reset: bool, name: str = "", bound: str | None = None
) -> str:
    if key in {"telemetry.enabled"}:
        raise ValueError("Use `csp telemetry enable` or `csp telemetry disable` to change telemetry.")
    if key != _MAP_KEY and key not in _SETTABLE_KEYS:
        valid = ", ".join(sorted(_SETTABLE_KEYS))
        raise ValueError(f"unsupported config key {key!r}; supported keys: {valid}, {_MAP_KEY}")

    if key == "draft_store.store_uri" and parsed is not None and (problem := uri_problem(str(parsed))):
        raise ValueError(f"invalid value for {key!r}: {problem}")

    with ws.events.consent_lock():
        provider = ws.config_fs_provider()
        data = provider.load().model_dump(by_alias=True)
        if key == _MAP_KEY:
            entries = {k: v for k, v in data["user_ids"].items() if k != name}
            if bound is not None:
                entries[name] = bound
            data["user_ids"] = entries
        else:
            node: dict[str, Any] = data
            for part in key.split(".")[:-1]:
                node = node[part]
            leaf = key.rsplit(".", 1)[-1]
            if reset:
                node.pop(leaf, None)
            else:
                node[leaf] = parsed

        try:
            config = CspConfig.model_validate(data)
        except ValidationError as exc:
            detail = exc.errors()[0]["msg"]
            raise ValueError(f"invalid value for {key!r}: {detail}") from exc

        provider.save(config)
        if key == _MAP_KEY:
            return str(config.user_ids.get(name, ""))
        return resolve_key(config.model_dump(by_alias=True), key) or ""
