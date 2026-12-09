"""Import contract tests for the public protocol API layer."""

from __future__ import annotations

import ast
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

FORBIDDEN_EXACT = {
    "click",
    "subprocess",
}
FORBIDDEN_PREFIXES = (
    "csp.commands",
    "csp.providers",
    "csp.commands.",
    "csp.providers.",
)


def test_protocol_layer_does_not_import_effectful_layers() -> None:
    src_root = Path(__file__).parents[2] / "src" / "csp"
    protocol_paths = [src_root / "formats", src_root / "io.py"]
    violations: list[str] = []

    for root in protocol_paths:
        paths = root.rglob("*.py") if root.is_dir() else [root]
        for path in paths:
            tree = ast.parse(path.read_text(), filename=str(path))
            for node in ast.walk(tree):
                for imported in _imported_modules(node):
                    if imported in FORBIDDEN_EXACT or imported.startswith(FORBIDDEN_PREFIXES):
                        violations.append(f"{path.relative_to(src_root)} imports {imported}")

    assert violations == []


def test_importing_protocol_does_not_load_effectful_layers() -> None:
    code = """
import importlib
import sys

importlib.import_module("csp.formats")
importlib.import_module("csp.io")
for name in sys.modules:
    if name.startswith(("csp.commands", "csp.providers")):
        raise SystemExit(name)
"""
    subprocess.run([sys.executable, "-c", code], check=True)


def _imported_modules(node: ast.AST) -> Iterator[str]:
    """Yield every module name a node imports."""
    if isinstance(node, ast.Import):
        for alias in node.names:
            yield alias.name
    elif isinstance(node, ast.ImportFrom) and node.module is not None:
        yield node.module
