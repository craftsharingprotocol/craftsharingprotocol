"""Bounded parsing for the CSP Markdown entrypoint."""

import re
from collections.abc import Mapping

import yaml

from csp_sdk.model._metadata import MAX_METADATA_BYTES
from csp_sdk.model.documents import MAX_FILE_BYTES, canonical_json, load
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.version import CSP_SPEC_VERSION

CRAFT_DOCUMENT_FILENAME = "CRAFT.md"
MINTED_FIELDS = ("csp_spec", "id", "provenance")
_PLAIN_KEY = re.compile(r"[a-z][a-z0-9_.-]*")
_RESERVED_KEYS = frozenset({"false", "true", "null", "y", "n", "yes", "no", "on", "off"})
_YAML_ESCAPE = re.compile(r"[\x7f-\x9f\u2028\u2029\ufeff\ufffe\uffff]")
_MAX_SIMPLE_KEY_BYTES = 1024
_MAX_SAFE_INTEGER = (1 << 53) - 1


def split_craft_document(raw: bytes) -> tuple[bytes, str, int]:
    """Return exact YAML bytes, Markdown body, and its one-based first line."""
    if len(raw) > MAX_FILE_BYTES or raw.startswith(b"\xef\xbb\xbf"):
        raise InvalidDataError(
            CRAFT_DOCUMENT_FILENAME, "document exceeds limit or contains a BOM", code="invalid_document"
        )
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise InvalidDataError(CRAFT_DOCUMENT_FILENAME, "document must be UTF-8", code="invalid_document") from exc
    opening = re.match(r"\A---\r?\n", text)
    if opening is None:
        raise InvalidDataError(CRAFT_DOCUMENT_FILENAME, "missing YAML frontmatter", code="invalid_document")
    remaining = text[opening.end() :]
    closing = re.search(r"(?m)^---\r?\n", remaining)
    if closing is None:
        cause = ValueError("missing closing YAML frontmatter delimiter")
        raise InvalidDataError(CRAFT_DOCUMENT_FILENAME, str(cause), code="invalid_document") from cause
    header = remaining[: closing.start()].encode("utf-8")
    if len(header) > MAX_METADATA_BYTES:
        raise InvalidDataError(CRAFT_DOCUMENT_FILENAME, "frontmatter exceeds limit", code="invalid_document")
    return header, remaining[closing.end() :], header.count(b"\n") + 3


def join_craft_document(fields: Mapping[str, object], body: str) -> bytes:
    """Join editable YAML frontmatter in field order with the exact Markdown body."""
    header = yaml.safe_dump(dict(fields), allow_unicode=True, sort_keys=False)
    return f"---\n{header}---\n{body}".encode()


def encode_craft_document(fields: Mapping[str, object], body: str) -> bytes:
    """Encode published Craft frontmatter and preserve the exact Markdown body."""
    try:
        header = "\n".join(_yaml_lines(dict(fields), ""))
        return f"---\n{header}\n---\n{body}".encode()
    except (UnicodeError, RecursionError, OverflowError) as exc:
        raise InvalidDataError(CRAFT_DOCUMENT_FILENAME, "frontmatter cannot be encoded as canonical YAML") from exc


def _yaml_lines(value: object, indent: str) -> list[str]:
    if isinstance(value, dict) and value:
        if any(type(key) is not str for key in value):
            raise InvalidDataError(CRAFT_DOCUMENT_FILENAME, "frontmatter mapping keys must be strings")
        entries = (
            (key if _PLAIN_KEY.fullmatch(key) and key not in _RESERVED_KEYS else _yaml_scalar(key), value[key])
            for key in sorted(value, key=lambda key: key.encode("utf-16-be"))
        )
        items = ((_yaml_key(key, indent), item) for key, item in entries)
    elif isinstance(value, list) and value:
        items = (("-", item) for item in value)
    else:
        return [indent + _yaml_scalar(value)]
    lines = []
    for prefix, item in items:
        if isinstance(item, (dict, list)) and item:
            lines.append(indent + prefix)
            lines.extend(_yaml_lines(item, indent + "  "))
        else:
            lines.append(f"{indent}{prefix} {_yaml_scalar(item)}")
    return lines


def _yaml_key(key: str, indent: str) -> str:
    if len(key.encode()) <= _MAX_SIMPLE_KEY_BYTES:
        return key + ":"
    return f"? {key}\n{indent}:"


def _yaml_scalar(value: object) -> str:
    if isinstance(value, dict) and not value:
        return "{}"
    if isinstance(value, list) and not value:
        return "[]"
    if value is not None and not isinstance(value, (str, int, float, bool)):
        raise InvalidDataError(CRAFT_DOCUMENT_FILENAME, "frontmatter must contain JSON-compatible values")
    if type(value) is int and abs(value) > _MAX_SAFE_INTEGER:
        number = float(value)
        if number != value:
            raise InvalidDataError(CRAFT_DOCUMENT_FILENAME, "frontmatter integer cannot be represented exactly")
        value = number
    token = canonical_json(value).decode()
    if isinstance(value, str):
        return _YAML_ESCAPE.sub(lambda match: f"\\u{ord(match[0]):04x}", token)
    if type(value) is float and "." not in token:
        # Exponents need a decimal point for YAML 1.1 readers. Large integral
        # binary64 values also need it to retain their number on re-encoding.
        if "e" in token:
            return token.replace("e", ".0e")
        if abs(value) > _MAX_SAFE_INTEGER:
            return token + ".0"
    return token


def complete_craft_document(
    authored: bytes, *, identity: str, by: str, at: str, environment: Mapping[str, str]
) -> bytes:
    """Return *authored* with ``csp_spec``, *identity* and a ``created`` provenance event.

    The publisher mints *identity* and supplies the creator *by*, the UTC timestamp *at*
    and the provenance *environment*, which names ``csp.client.name`` and
    ``csp.client.version``. The same inputs always give the same bytes. The authored
    frontmatter is parsed and written again, so its formatting is not kept. The body is
    kept exactly. Raises ``InvalidDataError`` when the document cannot be parsed or
    already sets a field that creation assigns. The result is not validated;
    verification parses it, including the environment.
    """
    header, body, _ = split_craft_document(authored)
    fields = load(header, CRAFT_DOCUMENT_FILENAME, yaml_document=True)
    supplied = [key for key in MINTED_FIELDS if key in fields]
    if supplied:
        raise InvalidDataError(
            CRAFT_DOCUMENT_FILENAME,
            f"must not set {', '.join(supplied)}; they are assigned when a craft is created",
            code="invalid_document",
        )
    created = {"action": "created", "at": at, "by": str(by), "environment": dict(environment)}
    return join_craft_document({"csp_spec": CSP_SPEC_VERSION, "id": identity, **fields, "provenance": [created]}, body)
