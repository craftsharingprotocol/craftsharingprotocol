"""Render the wire-format field tables from the Pydantic models.

Each entry in :data:`PAGES` carries a marker pair:

    <!-- generated:<schema-name>.schema.json BEGIN -->
    <!-- generated:<schema-name>.schema.json END -->

Everything between the markers is replaced; everything outside is left alone.

The tables document the current implementation under `implementations/clients/cli/docs/`.
The specification is authored separately so its unreleased next version can
evolve before the implementation changes.

Only implementation-reference tables are generated. The specification stays
authored: it is the unreleased next-version contract, and generating it from
the reference models would make this implementation's quirks normative.

Schemas are built in serialization mode, because these pages document the wire
format. Serialization mode is what renders ``StoreUri`` / ``CraftUri`` fields as
the URI strings that actually land in YAML, and what surfaces computed fields
such as a catalog entry's ``status``.

Run as:
    python -m csp_cli_tools.field_tables
    python -m csp_cli_tools.field_tables --check
    python -m csp_cli_tools.field_tables --check --format json
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys
from typing import Any

from csp_cli_tools.schemas import WORKSPACE_MODELS

# implementations/clients/cli/docs/, the parent of the generated implementation-reference pages. Paths are
# relative to implementations/clients/cli/docs/ to keep the generator independent of the working directory.
DOCS_ROOT = pathlib.Path(__file__).resolve().parents[1] / "docs"

# (page, schema) pairs, page relative to DOCS_ROOT. The mapping is many to many.
# Reference pages may share a schema, while specification pages are deliberately
# absent: they are the authored, unreleased next-version contract.
#
# A page listed here must carry the marker pair for its schema; a missing pair
# fails the check rather than silently generating nothing.
PAGES: list[tuple[str, str]] = [(f"workspace/{page}", name) for name, (_, page) in WORKSPACE_MODELS.items()]

HEADER = "| Field | Type | Required | Constraints | Description |\n| --- | --- | --- | --- | --- |"
NOTICE = "<!-- Rendered from the Pydantic models by `make schemas`. Edits between the markers are overwritten. -->"


def begin_marker(schema_name: str) -> str:
    return f"<!-- generated:{schema_name}.schema.json BEGIN -->"


def end_marker(schema_name: str) -> str:
    return f"<!-- generated:{schema_name}.schema.json END -->"


# ---------------------------------------------------------------------------
# Schema reading
# ---------------------------------------------------------------------------


def _unwrap_nullable(node: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Collapse ``anyOf: [X, null]`` to X, reporting whether null was allowed.

    Sibling keys on the wrapper (description, default) win over the variant's,
    since Pydantic hangs field-level metadata off the wrapper.
    """
    variants = node.get("anyOf")
    if not variants:
        return node, False
    non_null = [v for v in variants if v.get("type") != "null"]
    nullable = len(non_null) != len(variants)
    if len(non_null) != 1:
        return node, nullable
    merged = dict(non_null[0])
    for key in ("description", "default", "readOnly"):
        if key in node:
            merged[key] = node[key]
    return merged, nullable


def _ref_name(node: dict[str, Any]) -> str | None:
    ref = node.get("$ref")
    return ref.split("/")[-1] if ref else None


def _object_shape(node: dict[str, Any], defs: dict[str, Any]) -> dict[str, Any] | None:
    """Return the object node a field expands into, or None if it does not."""
    name = _ref_name(node)
    target = defs.get(name, {}) if name else node
    if "enum" in target:
        return None
    if "properties" in target:
        return target
    return None


def _type_name(node: dict[str, Any], defs: dict[str, Any]) -> str:
    inner, _ = _unwrap_nullable(node)
    if "anyOf" in inner:
        parts = [_type_name(v, defs) for v in inner["anyOf"] if v.get("type") != "null"]
        return " or ".join(dict.fromkeys(parts))
    name = _ref_name(inner)
    if name:
        target = defs.get(name, {})
        if "enum" in target:
            return str(target.get("type", "string"))
        return "object" if "properties" in target else str(target.get("type", "object"))
    kind = inner.get("type")
    if kind == "array":
        return _type_name(inner.get("items", {}), defs) + "[]"
    if kind == "object":
        values = inner.get("additionalProperties")
        if isinstance(values, dict) and values:
            return "map of " + _type_name(values, defs)
        return "object"
    if kind:
        return str(kind)
    if "const" in inner:
        return type(inner["const"]).__name__
    return "object"


def _length_phrase(node: dict[str, Any], unit: str) -> str | None:
    low, high = node.get(f"min{unit}"), node.get(f"max{unit}")
    singular, plural = ("char", "chars") if unit == "Length" else ("item", "items")

    def label(count: int) -> str:
        return singular if count == 1 else plural

    if low is not None and high is not None:
        return f"{low}-{high} {label(high)}"
    if high is not None:
        return f"max {high} {label(high)}"
    if low is not None:
        return f"min {low} {label(low)}"
    return None


def _leaf_constraints(node: dict[str, Any], defs: dict[str, Any]) -> list[str]:
    """Constraints stated directly on a scalar or enum node."""
    out: list[str] = []
    name = _ref_name(node)
    target = defs.get(name, {}) if name else node
    if "const" in target:
        out.append(f"must be `{json.dumps(target['const'])}`")
    elif "enum" in target:
        out.append("one of " + ", ".join(f"`{v}`" for v in target["enum"]))
    if target.get("pattern"):
        out.append(f"pattern `{target['pattern']}`")
    phrase = _length_phrase(target, "Length")
    if phrase:
        out.append(phrase)
    for key, word in (
        ("minimum", "min"),
        ("maximum", "max"),
        ("exclusiveMinimum", "greater than"),
        ("exclusiveMaximum", "less than"),
    ):
        if key in target:
            out.append(f"{word} {target[key]}")
    return out


def _constraints(node: dict[str, Any], defs: dict[str, Any]) -> str:
    inner, _ = _unwrap_nullable(node)
    out = _leaf_constraints(inner, defs)
    if inner.get("type") == "array":
        phrase = _length_phrase(inner, "Items")
        if phrase:
            out.append(phrase)
        item_bits = _leaf_constraints(inner.get("items", {}), defs)
        out.extend(f"items {bit}" for bit in item_bits)
    values = inner.get("additionalProperties")
    if isinstance(values, dict) and values:
        out.extend(f"values {bit}" for bit in _leaf_constraints(values, defs))
    if inner.get("readOnly"):
        out.append("derived, not authored")
    default = inner.get("default")
    if default not in (None, "", [], {}) and "const" not in inner:
        out.append(f"default `{json.dumps(default)}`")
    return "; ".join(out)


_MDX_ESCAPES = {"<": "&lt;", ">": "&gt;", "{": "&#123;", "}": "&#125;"}
_CODE_SPAN = re.compile(r"(`+[^`]*`+)")


def _cell(text: str) -> str:
    """Make a string safe inside a Markdown table cell.

    Docusaurus compiles these pages as MDX, where `<` opens a JSX tag and `{`
    opens an expression. Field descriptions carry both, as in `craft_<uuid>`
    and `{{csp_pref.<key>}}`, and either one fails the site build. Escape them
    outside inline code, and leave code spans alone: MDX already treats their
    content as literal, and escaping there would render the entity itself.
    """
    flat = " ".join(text.split()).replace("|", "\\|")
    parts = _CODE_SPAN.split(flat)
    for i, part in enumerate(parts):
        if i % 2 == 0:
            for char, entity in _MDX_ESCAPES.items():
                part = part.replace(char, entity)
            parts[i] = part
    return "".join(parts)


# ---------------------------------------------------------------------------
# Table rendering
# ---------------------------------------------------------------------------


def _child_label(parent: str, field: str, node: dict[str, Any]) -> str:
    """Dotted path for the object a field expands into."""
    path = f"{parent}.{field}" if parent else field
    inner, _ = _unwrap_nullable(node)
    if inner.get("type") == "array":
        return f"{path}[]"
    values = inner.get("additionalProperties")
    if isinstance(values, dict) and _ref_name(values):
        return f"{path}.*"
    return path


def _expansion_target(node: dict[str, Any], defs: dict[str, Any]) -> dict[str, Any] | None:
    inner, _ = _unwrap_nullable(node)
    if inner.get("type") == "array":
        return _object_shape(_unwrap_nullable(inner.get("items", {}))[0], defs)
    values = inner.get("additionalProperties")
    if isinstance(values, dict) and values:
        return _object_shape(values, defs)
    return _object_shape(inner, defs)


def _rows(obj: dict[str, Any], defs: dict[str, Any]) -> list[str]:
    required = set(obj.get("required", []))
    rows = []
    for field, node in obj.get("properties", {}).items():
        inner, _ = _unwrap_nullable(node)
        rows.append(
            "| `{}` | {} | {} | {} | {} |".format(
                field,
                _type_name(node, defs),
                "yes" if field in required else "no",
                _cell(_constraints(node, defs)),
                _cell(str(inner.get("description", ""))),
            )
        )
    return rows


class UnrenderableSchemaError(Exception):
    """A schema yields no field rows, so its table would be an empty header."""


def _key_grammar(schema: dict[str, Any], defs: dict[str, Any]) -> str:
    """What a map's keys may be, read off ``propertyNames``."""
    names = schema.get("propertyNames")
    if not isinstance(names, dict):
        return "any string"
    target = defs.get(_ref_name(names) or "", names)
    if "enum" in target:
        return ", ".join(f"`{v}`" for v in target["enum"])
    if target.get("pattern"):
        return f"any string matching `{target['pattern']}`"
    return "any string"


def _map_root(schema: dict[str, Any], defs: dict[str, Any]) -> tuple[dict[str, Any], str] | None:
    """Unwrap a schema whose root is a map rather than a fixed set of fields.

    A map root carries ``additionalProperties`` without ``properties``.
    The fields worth tabulating are the value shape's; the keys carry their
    own meaning, so they get a line of their own above the table.

    Returns (value object, key line), or None when the root is a plain object.
    """
    if "properties" in schema:
        return None
    values = schema.get("additionalProperties")
    if not isinstance(values, dict) or not values:
        return None
    target = _expansion_target(values, defs)
    if target is None:
        return None
    line = f"Keyed by {_key_grammar(schema, defs)}. Each key holds `{_type_name(values, defs)}`, whose fields are:"
    return target, line


def render(schema: dict[str, Any]) -> str:
    """Render one schema as a top-level table plus one table per nested object."""
    defs = schema.get("$defs", {})
    root = schema
    blocks: list[str] = []

    unwrapped = _map_root(schema, defs)
    if unwrapped is not None:
        root, key_line = unwrapped
        blocks.append(key_line)

    rows = _rows(root, defs)
    if not rows:
        raise UnrenderableSchemaError(f"{schema.get('title', '<untitled>')} has no properties to tabulate")
    blocks.append(HEADER + "\n" + "\n".join(rows))

    # Breadth-first over nested objects. Tables are keyed by the object node's
    # identity so a shape reached by several paths (archived / declined /
    # recalled all being CraftEvent) is rendered once under every path.
    labels: dict[int, list[str]] = {}
    order: list[int] = []
    nodes: dict[int, dict[str, Any]] = {}
    queue: list[tuple[str, dict[str, Any]]] = [("", root)]
    while queue:
        parent, obj = queue.pop(0)
        for field, node in obj.get("properties", {}).items():
            target = _expansion_target(node, defs)
            if target is None:
                continue
            label = _child_label(parent, field, node)
            key = id(target)
            if key in labels:
                labels[key].append(label)
                continue
            labels[key] = [label]
            nodes[key] = target
            order.append(key)
            queue.append((label, target))

    for key in order:
        heading = ", ".join(f"`{label}`" for label in labels[key])
        blocks.append(f"**{heading}**\n\n" + HEADER + "\n" + "\n".join(_rows(nodes[key], defs)))

    return "\n\n".join(blocks)


def render_for(schema_name: str) -> str:
    model, _ = WORKSPACE_MODELS[schema_name]
    return render(model.model_json_schema(mode="serialization"))


# ---------------------------------------------------------------------------
# Splicing
# ---------------------------------------------------------------------------


class MarkerError(Exception):
    """A page is missing its marker pair, or has them out of order."""


def splice(text: str, schema_name: str, table: str) -> str:
    begin, end = begin_marker(schema_name), end_marker(schema_name)
    start, stop = text.find(begin), text.find(end)
    if start < 0 or stop < 0 or stop < start:
        raise MarkerError(f"missing or misordered {begin} / {end}")
    region = f"{begin}\n{NOTICE}\n\n{table}\n\n{end}"
    return text[:start] + region + text[stop + len(end) :]


_ROW = re.compile(r"^\|\s*`([^`]+)`\s*\|[^|]*\|\s*(yes|no)\s*\|")
_LABEL = re.compile(r"^\*\*(.+)\*\*$")


def required_fields(region: str) -> set[str]:
    """Dotted names of the required fields a rendered region declares."""
    found: set[str] = set()
    prefix = ""
    for line in region.splitlines():
        label = _LABEL.match(line.strip())
        if label:
            prefix = label.group(1).split(",")[0].strip().strip("`")
            continue
        row = _ROW.match(line)
        if row and row.group(2) == "yes":
            found.add(f"{prefix}.{row.group(1)}" if prefix else row.group(1))
    return found


def _region(text: str, schema_name: str) -> str:
    begin, end = begin_marker(schema_name), end_marker(schema_name)
    start, stop = text.find(begin), text.find(end)
    if start < 0 or stop < 0 or stop < start:
        raise MarkerError(f"missing or misordered {begin} / {end}")
    return text[start : stop + len(end)]


def sync(docs_root: pathlib.Path = DOCS_ROOT, write: bool = True) -> dict[str, Any]:
    """Render every page's table. Returns a report of what is stale."""
    stale: list[dict[str, Any]] = []
    errors: list[str] = []
    fields = 0
    required_total = 0

    for rel, schema_name in PAGES:
        path = docs_root / rel
        if not path.is_file():
            errors.append(f"{rel}: page no longer exists")
            continue
        try:
            table = render_for(schema_name)
        except UnrenderableSchemaError as exc:
            errors.append(f"{rel}: {exc}")
            continue
        fields += sum(1 for line in table.splitlines() if _ROW.match(line))
        required_total += len(required_fields(table))
        old = path.read_text()
        try:
            new = splice(old, schema_name, table)
        except MarkerError as exc:
            errors.append(f"{rel}: {exc}")
            continue
        if new == old:
            continue
        added = required_fields(table) - required_fields(_region(old, schema_name))
        stale.append({"page": rel, "schema": schema_name, "newly_required": sorted(added)})
        if write:
            path.write_text(new)

    return {
        "tables": len(PAGES),
        "fields": fields,
        "required": required_total,
        "stale": stale,
        "errors": errors,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="report staleness instead of rewriting")
    parser.add_argument("--format", choices=("text", "json"), default="text")
    parser.add_argument("--docs-root", type=pathlib.Path, default=DOCS_ROOT)
    args = parser.parse_args(argv)

    report = sync(args.docs_root, write=not args.check)

    if args.format == "json":
        print(json.dumps(report))
    else:
        for err in report["errors"]:
            print(f"  error {err}")
        for entry in report["stale"]:
            verb = "stale" if args.check else "rewrote"
            print(f"  {verb} {entry['page']}")
            if args.check and entry["newly_required"]:
                print(f"    newly required in {entry['schema']}: {', '.join(entry['newly_required'])}")
        if args.check and report["stale"]:
            print("  Regenerate with: make schemas")
        if not report["errors"] and not report["stale"]:
            print(f"  {report['tables']} field tables in sync ({report['fields']} fields)")

    if report["errors"]:
        return 2
    return 2 if (args.check and report["stale"]) else 0


if __name__ == "__main__":
    sys.exit(main())
