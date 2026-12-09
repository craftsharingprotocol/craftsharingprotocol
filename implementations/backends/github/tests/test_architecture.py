"""Dependency boundaries inside the GitHub backend."""

import ast
from importlib.util import resolve_name
from pathlib import Path

import pytest

from csp_backend_github import repository


def imported_modules(source: str, package: str) -> set[str]:
    """Resolve absolute, relative, and imported child names without loading modules."""
    imports = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            imports.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            name = "." * node.level + (node.module or "")
            module = resolve_name(name, package) if node.level else name
            imports.add(module)
            imports.update(f"{module}.{alias.name}" for alias in node.names)
    return imports


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("import csp_backend_github.transactions as writes", {"csp_backend_github.transactions"}),
        (
            "from csp_backend_github.transactions import Transactions",
            {"csp_backend_github.transactions", "csp_backend_github.transactions.Transactions"},
        ),
        (
            "from csp_backend_github import transactions as writes",
            {"csp_backend_github", "csp_backend_github.transactions"},
        ),
        (
            "from .transactions import Transactions",
            {"csp_backend_github.transactions", "csp_backend_github.transactions.Transactions"},
        ),
        ("from . import transactions as writes", {"csp_backend_github", "csp_backend_github.transactions"}),
    ],
)
def test_imported_modules(source: str, expected: set[str]) -> None:
    """Alternate import spellings retain the dependencies checked by layer rules."""
    assert imported_modules(source, "csp_backend_github") == expected


@pytest.mark.parametrize(
    ("module", "forbidden"),
    [
        ("repository", {"csp_backend_github.store_reader", "csp_backend_github.transactions"}),
        ("store_reader", {"csp_backend_github.crafts", "csp_backend_github.transactions"}),
        ("search", {"csp_backend_github.crafts"}),
        ("stores", {"csp_backend_github.crafts"}),
    ],
)
def test_storage_dependency_direction(module: str, forbidden: set[str]) -> None:
    """Storage readers are shared collaborators rather than dependencies on Craft operations."""
    path = Path(repository.__file__).with_name(module + ".py")
    imports = imported_modules(path.read_text(encoding="utf-8"), "csp_backend_github")
    assert not imports & forbidden
