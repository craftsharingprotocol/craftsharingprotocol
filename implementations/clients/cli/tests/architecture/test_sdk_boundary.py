"""Portable operations belong to the SDK, with local state owned by Workspace."""

import ast
from pathlib import Path

import csp

_REPO_ROOT = Path(__file__).parents[5]
_CLIENT_ROOT = _REPO_ROOT / "implementations/clients/cli" / "src" / "csp"
_CONSUMER_FILES = tuple(
    path
    for root in (_CLIENT_ROOT, _REPO_ROOT / "implementations/clients/cli" / "csp_cli_tools")
    for path in root.rglob("*.py")
)


def test_cli_package_does_not_export_a_parallel_sdk_api() -> None:
    source_root = _CLIENT_ROOT
    assert not list((source_root / "api").rglob("*.py"))
    for name in ("Csp", "CspOperationError", "CraftUri", "StoreUri", "UserUri"):
        assert not hasattr(csp, name)


def test_installed_adapters_do_not_depend_on_source_only_tools() -> None:
    violations = []
    for root in (_CLIENT_ROOT,):
        for path in root.rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module:
                    names = [node.module, *(f"{node.module}.{alias.name}" for alias in node.names)]
                else:
                    continue
                if any(name == "csp_cli_tools" or name.startswith("csp_cli_tools.") for name in names):
                    violations.append(str(path.relative_to(_REPO_ROOT)))
    assert not violations, "Installed adapters import source-only tools: " + ", ".join(violations)


def test_client_and_tooling_use_only_public_sdk_api() -> None:
    violations = []
    for path in _CONSUMER_FILES:
        for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module, *(f"{node.module}.{alias.name}" for alias in node.names)]
            else:
                continue
            violations.extend(
                f"{path.relative_to(_REPO_ROOT)} imports {name}"
                for name in names
                if name.startswith("csp_sdk.") and any(part.startswith("_") for part in name.split(".")[1:])
            )
    assert not violations, "Client imports private SDK implementation:\n" + "\n".join(violations)


def test_repository_consumers_use_supported_client_and_sdk_apis() -> None:
    violations = []
    unsupported = ("csp.api", "csp.Csp", "csp.commands.schema_discovery")
    for path in _CONSUMER_FILES:
        for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
            if isinstance(node, ast.Import):
                imported = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                imported = [node.module] if node.module else []
                if node.module == "csp":
                    imported.extend(f"csp.{alias.name}" for alias in node.names)
            else:
                continue
            violations.extend(
                f"{path.relative_to(_REPO_ROOT)} imports {name}"
                for name in imported
                if any(name == module or name.startswith(module + ".") for module in unsupported)
            )
    assert not violations
