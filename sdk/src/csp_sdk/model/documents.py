"""Strict document parsing with bounded size and nesting."""

import json
from collections.abc import Hashable, Iterable
from typing import Any, Never

import rfc8785
import yaml

from csp_sdk.model.errors import InvalidDataError

MAX_FILE_BYTES = 16_777_216
MAX_DOCUMENT_BYTES = 1_048_576


def _unique(pairs: Iterable[tuple[object, object]]) -> dict[Any, Any]:
    result = {}
    for key, value in pairs:
        if not isinstance(key, str) or key in result:
            raise ValueError(f"non-string or duplicate key: {key!r}")
        result[key] = value
    return result


class _Yaml(yaml.SafeLoader):
    def compose_node(self, parent: yaml.Node | None, index: int) -> yaml.Node | None:
        event = self.peek_event()
        if isinstance(event, yaml.AliasEvent) or getattr(event, "anchor", None):
            raise ValueError("anchors and aliases are not supported")
        return super().compose_node(parent, index)

    # Preserve PyYAML's signature while always constructing children eagerly.
    def construct_mapping(
        self,
        node: yaml.Node,
        deep: bool = False,  # noqa: ARG002, FBT001, FBT002
    ) -> dict[Hashable, Any]:
        if not isinstance(node, yaml.MappingNode):
            raise yaml.constructor.ConstructorError(None, None, "expected a mapping node", node.start_mark)
        return _unique(
            (self.construct_object(k, deep=True), self.construct_object(v, deep=True)) for k, v in node.value
        )


def _constant(value: str) -> Never:
    raise ValueError(f"non-finite JSON constant: {value}")


def load(raw: bytes, path: str, *, yaml_document: bool = False, limit: int = MAX_DOCUMENT_BYTES) -> dict[str, Any]:
    """Parse a bounded object document, rejecting duplicate keys and unsafe YAML constructs."""
    if len(raw) > limit or raw.startswith(b"\xef\xbb\xbf"):
        raise InvalidDataError(path, "document exceeds limit or contains a BOM", code="invalid_document")
    try:
        text = raw.decode("utf-8")
        value = (
            yaml.load(text, Loader=_Yaml)  # noqa: S506
            if yaml_document
            else json.loads(text, object_pairs_hook=_unique, parse_constant=_constant)
        )
    except (ValueError, RecursionError, yaml.YAMLError) as exc:
        raise InvalidDataError(path, str(exc), code="invalid_document") from exc
    if not isinstance(value, dict):
        cause = TypeError("expected an object")
        raise InvalidDataError(path, str(cause), code="invalid_document") from cause
    return value


def dump(value: dict) -> bytes:
    """Encode a document as deterministic UTF-8 JSON without nonfinite numbers."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def canonical_json(value: dict | str | float | bool | None) -> bytes:  # noqa: FBT001
    """Serialize a JSON value for protocol digests using RFC 8785."""
    try:
        return rfc8785.dumps(value)
    except (rfc8785.CanonicalizationError, UnicodeEncodeError) as exc:
        raise InvalidDataError("document", "cannot represent document as canonical JSON") from exc
