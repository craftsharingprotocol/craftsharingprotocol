"""Pure in-memory serialization helpers for CSP artifacts.

YAML and JSONL serialization.
No filesystem access — all functions operate on strings and dicts only.
"""

from __future__ import annotations

import datetime
import json
from typing import Any

import yaml
from pydantic import BaseModel


def dump_yaml_model(model: BaseModel) -> str:
    return yaml.safe_dump(model.model_dump(mode="json", by_alias=True, exclude_none=True), sort_keys=False)


def parse_yaml(text: str) -> dict[str, Any]:
    data = yaml.safe_load(text) or {}
    if not isinstance(data, dict):
        raise ValueError("document must be a mapping")
    return stringify_dates(data)  # type: ignore[return-value]


def stringify_dates(obj: object) -> object:
    if isinstance(obj, datetime.datetime):
        return obj.date().isoformat()
    if isinstance(obj, datetime.date):
        return obj.isoformat()
    if isinstance(obj, dict):
        return {k: stringify_dates(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [stringify_dates(v) for v in obj]
    return obj


def parse_jsonl_line(line: str) -> dict[str, Any] | None:
    """Parse one JSONL line. Returns the dict on success, None on parse error."""
    try:
        obj = json.loads(line)
        return obj if isinstance(obj, dict) else None
    except (json.JSONDecodeError, ValueError):
        return None


def dump_jsonl_line(obj: dict[str, Any]) -> str:
    """Serialize a dict as a single JSONL line (no trailing newline)."""
    return json.dumps(obj, ensure_ascii=False)
