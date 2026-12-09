"""Dependency boundaries that keep portable validation reusable by every SDK layer."""

import ast
from importlib.util import resolve_name
from pathlib import Path

import pytest

from csp_sdk import model

MODEL_ROOT = Path(model.__file__).parent
SDK_ROOT = MODEL_ROOT.parent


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
    ("source", "package", "expected"),
    [
        ("import csp_sdk.client as consumer", "csp_sdk.backend", {"csp_sdk.client"}),
        ("from csp_sdk.client import Client", "csp_sdk.backend", {"csp_sdk.client", "csp_sdk.client.Client"}),
        ("from csp_sdk import client as consumer", "csp_sdk.backend", {"csp_sdk", "csp_sdk.client"}),
        ("from .. import rpc", "csp_sdk.backend", {"csp_sdk", "csp_sdk.rpc"}),
        ("from ..server import Server", "csp_sdk.backend", {"csp_sdk.server", "csp_sdk.server.Server"}),
        ("from . import toolbox", "csp_sdk", {"csp_sdk", "csp_sdk.toolbox"}),
    ],
)
def test_imported_modules(source: str, package: str, expected: set[str]) -> None:
    """Alternate import spellings retain the dependencies checked by layer rules."""
    assert imported_modules(source, package) == expected


@pytest.mark.parametrize("layer", ["rpc", "server", "backend", "testing", "toolbox"])
def test_backend_layers_do_not_depend_on_client(layer: str) -> None:
    """Backend authoring must not require consumer orchestration or storage adapters."""
    for path in (SDK_ROOT / layer).rglob("*.py"):
        package = ".".join(("csp_sdk", *path.relative_to(SDK_ROOT).parts[:-1]))
        names = imported_modules(path.read_text(encoding="utf-8"), package)
        assert not any(
            name in {"csp_sdk.client", "csp"} or name.startswith(("csp_sdk.client.", "csp_backend", "csp."))
            for name in names
        ), path
        if layer == "backend":
            assert not any(name.startswith(("csp_sdk.rpc", "csp_sdk.server")) for name in names), path


@pytest.mark.parametrize("path", sorted(MODEL_ROOT.rglob("*.py")), ids=lambda path: path.name)
def test_model_dependencies_stay_portable(path: Path) -> None:
    """Reject SDK orchestration and backend imports; errors and version declarations sit below the model."""
    relative = path.relative_to(MODEL_ROOT).with_suffix("")
    package = ".".join(("csp_sdk", "model", *relative.parts[:-1]))
    imports = imported_modules(path.read_text(encoding="utf-8"), package)

    forbidden = [
        name
        for name in imports
        if (
            (name == "csp_sdk" or name.startswith("csp_sdk."))
            and name not in {"csp_sdk.model", "csp_sdk.errors", "csp_sdk.version"}
            and not name.startswith(("csp_sdk.model.", "csp_sdk.errors.", "csp_sdk.version."))
        )
        or name == "csp"
        or name.startswith(("csp.", "csp_backend"))
    ]
    assert not forbidden, f"{relative}: model depends on higher layers: {forbidden}"


@pytest.mark.parametrize("path", sorted((SDK_ROOT / "errors").rglob("*.py")), ids=lambda path: path.name)
def test_error_contract_depends_on_no_other_sdk_layer(path: Path) -> None:
    """Every layer, including the model, can name errors without an import cycle."""
    names = imported_modules(path.read_text(encoding="utf-8"), "csp_sdk.errors")
    assert all(name == "csp_sdk.errors" or name.startswith("csp_sdk.errors.") for name in names if "csp" in name)


def test_spec_version_depends_on_no_sdk_layer() -> None:
    """The specification declaration stays independent of every SDK layer."""
    names = imported_modules((SDK_ROOT / "version.py").read_text(encoding="utf-8"), "csp_sdk")
    assert not any(name in {"csp", "csp_sdk"} or name.startswith(("csp.", "csp_sdk.", "csp_backend")) for name in names)


@pytest.mark.parametrize("layer", ["backend", "client", "model", "rpc", "server"])
def test_core_does_not_depend_on_toolbox(layer: str) -> None:
    """Optional implementations must not be dependencies of the core SDK."""
    for path in (SDK_ROOT / layer).rglob("*.py"):
        package = ".".join(("csp_sdk", *path.relative_to(SDK_ROOT).parts[:-1]))
        names = imported_modules(path.read_text(encoding="utf-8"), package)
        assert not any(name == "csp_sdk.toolbox" or name.startswith("csp_sdk.toolbox.") for name in names), path
