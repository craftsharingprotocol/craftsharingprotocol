"""Architecture import-direction test.

Verifies that module-level imports across ``csp.*`` subpackages respect the
tier matrix:

  foundation: analytics_identity, clock, io, formats, local_ids, store_uri, text, types
  core (peers): providers, runtime  -- may import each other, not ops/workspace/workflow
  ops           -- may import foundation + core, not workspace/workflow
  workspace     -- may import all above, not workflow
  workflow      -- may import all above (no restriction)
  cli layer     -- commands, views, cli  -- treated as workflow tier

``transport`` has been collapsed into ``providers``; ``backends`` was renamed to
``providers``. Neither package appears in the source tree.

Function-body imports (inside a ``def`` or ``async def``) are exempt.

``if TYPE_CHECKING:`` imports are NOT exempt from the tier check: a type-only
import still expresses a real design dependency on the imported tier (and,
for concrete classes, often accompanies a same-shaped runtime dependency
reached via an already-injected collaborator) — hiding it behind
TYPE_CHECKING must not be a way to dodge the boundary. Prefer a structural
``typing.Protocol`` describing only the methods used instead of importing the
concrete higher-tier class. Pre-existing, deliberate exceptions are named in
``_TYPE_CHECKING_TIER_ALLOWLIST`` with a reason — new violations must not be
added there without one.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

_SRC = Path(__file__).parents[2] / "src" / "csp"

# ---------------------------------------------------------------------------
# Tier assignment
# ---------------------------------------------------------------------------

_TIERS = {
    "analytics_identity": "foundation",
    "local_ids": "foundation",
    "store_uri": "foundation",
    "types": "foundation",
    "clock": "foundation",
    "io": "foundation",
    "formats": "foundation",
    "text": "foundation",
    "providers": "core",
    "runtime": "core",
    "ops": "ops",
    "workspace": "workspace",
    "workflow": "workflow",
    # CLI layer treated as workflow
    "commands": "workflow",
    "views": "workflow",
    "cli": "workflow",
    # Test support drives workflows end to end
    "testing": "workflow",
}

_TIER_ORDER = ["foundation", "core", "ops", "workspace", "workflow"]

# Allowed cross-tier imports (from_tier -> set of allowed import tiers)
# A tier may import from itself and anything below it.
# core tier peers (backends/runtime) may import each other but not ops/workspace/workflow.
_FORBIDDEN: dict[str, frozenset[str]] = {
    "foundation": frozenset(["core", "ops", "workspace", "workflow"]),
    "core": frozenset(["ops", "workspace", "workflow"]),
    "ops": frozenset(["workspace", "workflow"]),
    "workspace": frozenset(["workflow"]),
    "workflow": frozenset(),
}

# Files where a TYPE_CHECKING-guarded import is allowed to cross a forbidden
# tier boundary, with the reason it's accepted rather than fixed. Path is
# relative to _SRC. Every concrete class named here is already constructed
# via a function-body (lazy) import elsewhere in the same file — the
# TYPE_CHECKING form only supplies the matching forward-reference type hint,
# it does not add a new runtime dependency beyond what's already accepted.
_TYPE_CHECKING_TIER_ALLOWLIST: dict[str, str] = {}


def _module_tier(module_name: str) -> str | None:
    """Return the tier for a ``csp.*`` module name, or None if not a csp module."""
    if not module_name.startswith("csp.") and module_name != "csp":
        return None
    parts = module_name.split(".")
    if len(parts) < 2:
        return None
    sub = parts[1]
    return _TIERS.get(sub)


def _file_tier(path: Path) -> str | None:
    """Return the tier for a source file under the csp package."""
    try:
        rel = path.relative_to(_SRC)
    except ValueError:
        return None
    parts = rel.parts
    if not parts:
        return None
    sub = parts[0].replace(".py", "") if len(parts) == 1 else parts[0]
    return _TIERS.get(sub)


# ---------------------------------------------------------------------------
# AST helpers
# ---------------------------------------------------------------------------


def _is_inside_function(node: ast.AST, ancestors: list[ast.AST]) -> bool:
    """Return True if any ancestor is a function or async function definition."""
    return any(isinstance(a, (ast.FunctionDef, ast.AsyncFunctionDef)) for a in ancestors)


def _is_inside_type_checking(ancestors: list[ast.AST]) -> bool:
    """Return True if inside ``if TYPE_CHECKING:`` block."""
    for a in ancestors:
        if isinstance(a, ast.If):
            test = a.test
            if isinstance(test, ast.Name) and test.id == "TYPE_CHECKING":
                return True
            if isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING":
                return True
    return False


def _module_level_imports(source: str, *, exempt_type_checking: bool = False) -> list[tuple[int, str]]:
    """Return (lineno, module_name) for all module-level imports in *source*.

    Exempts imports inside function/async-function bodies always. ``if
    TYPE_CHECKING:`` blocks are exempted only when *exempt_type_checking* is
    set — see ``_TYPE_CHECKING_TIER_ALLOWLIST`` and the module docstring.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []

    # Build parent map
    parent: dict[int, ast.AST] = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parent[id(child)] = node

    def ancestors(node: ast.AST) -> list[ast.AST]:
        chain = []
        cur = parent.get(id(node))
        while cur is not None:
            chain.append(cur)
            cur = parent.get(id(cur))
        return chain

    results: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        ancs = ancestors(node)
        if _is_inside_function(node, ancs):
            continue
        if exempt_type_checking and _is_inside_type_checking(ancs):
            continue
        if isinstance(node, ast.Import):
            for alias in node.names:
                results.append((node.lineno, alias.name))
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                results.append((node.lineno, node.module))
    return results


# ---------------------------------------------------------------------------
# Collect all Python files
# ---------------------------------------------------------------------------


def _collect_files() -> list[Path]:
    return sorted(_SRC.rglob("*.py"))


_ALL_FILES = _collect_files()


# ---------------------------------------------------------------------------
# Pytest parametrize
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("src_file", _ALL_FILES, ids=[str(f.relative_to(_SRC)) for f in _ALL_FILES])
def test_import_direction(src_file: Path) -> None:
    """Module-level imports must not violate tier boundaries."""
    file_tier = _file_tier(src_file)
    if file_tier is None:
        return  # not a tiered module (e.g. top-level __init__.py)

    rel_key = src_file.relative_to(_SRC).as_posix()
    source = src_file.read_text(encoding="utf-8")
    imports = _module_level_imports(source, exempt_type_checking=rel_key in _TYPE_CHECKING_TIER_ALLOWLIST)

    forbidden_tiers = _FORBIDDEN.get(file_tier, frozenset())
    violations: list[str] = []
    for lineno, module_name in imports:
        import_tier = _module_tier(module_name)
        if import_tier is None:
            continue
        if import_tier in forbidden_tiers:
            violations.append(f"  line {lineno}: {file_tier} -> {import_tier}: `{module_name}`")

    if violations:
        rel = src_file.relative_to(_SRC.parent.parent)
        msg = f"Tier violation in {rel}:\n" + "\n".join(violations)
        pytest.fail(msg)


# ---------------------------------------------------------------------------
# Store-capability contract: no static opener, no global-lookup seam.
# (inject-store-client-registry)
# ---------------------------------------------------------------------------


def test_no_static_store_open_or_resolve_backend_in_src() -> None:
    """``Store.open(`` and ``Store._resolve_backend`` are gone from the source tree."""
    offenders: list[str] = []
    for src_file in _SRC.rglob("*.py"):
        text = src_file.read_text(encoding="utf-8")
        for needle in ("Store.open(", "Store._resolve_backend", "_resolve_backend"):
            if needle in text:
                offenders.append(f"{src_file.relative_to(_SRC.parent.parent)}: {needle}")
    assert not offenders, "Removed Store seams still referenced:\n" + "\n".join(offenders)


def test_no_test_mutates_backends_global() -> None:
    """No test injects a backend by mutating the module-global ``BACKENDS`` dict."""
    tests_dir = Path(__file__).parents[1]
    offenders: list[str] = []
    for test_file in tests_dir.rglob("test_*.py"):
        if test_file.name == Path(__file__).name:
            continue  # this contract test names the patterns it forbids
        text = test_file.read_text(encoding="utf-8")
        if "setitem(BACKENDS" in text or "BACKENDS[" in text or "BACKENDS.update" in text:
            offenders.append(test_file.name)
    assert not offenders, "Tests must inject their collaborators instead of mutating BACKENDS:\n" + "\n".join(offenders)


# ---------------------------------------------------------------------------
# I/O boundary: formats + io are schema-pure; path I/O stays in providers.
# ---------------------------------------------------------------------------

# Modules that are allowed to perform path I/O outside csp.providers / csp.workspace.providers.
# Each entry: (module_path_suffix, reason)
_PATH_IO_ALLOWLIST: set[str] = {
    "commands/output.py",  # logging: opens stderr log file for the CLI process
}

_PATH_IO_SYMBOLS = frozenset(["read_text", "write_text", "read_bytes", "write_bytes", "rglob", "iterdir"])

# The schema classes that must no longer carry a .load(path) / .load(ws) method.
_SCHEMA_CLASSES = frozenset(["CraftDef", "SkillDef", "Catalog"])


def test_formats_and_io_have_no_path_io() -> None:
    """csp.formats and csp.io must not contain path-I/O primitives."""
    io_file = _SRC / "io.py"
    candidates = list((_SRC / "formats").rglob("*.py"))
    if io_file.exists():
        candidates.append(io_file)

    offenders: list[str] = []
    for src_file in candidates:
        text = src_file.read_text(encoding="utf-8")
        for symbol in _PATH_IO_SYMBOLS:
            if f".{symbol}(" in text:
                offenders.append(f"{src_file.relative_to(_SRC.parent.parent)}: .{symbol}(")
        if "= open(" in text or "with open(" in text:
            offenders.append(f"{src_file.relative_to(_SRC.parent.parent)}: open(")

    assert not offenders, "csp.formats / csp.io must be schema-pure (no path I/O):\n" + "\n".join(offenders)


def test_schema_classes_have_no_load_path_method() -> None:
    """Schema classes must not carry .load(path) / .load(ws) class methods."""
    offenders: list[str] = []
    for src_file in (_SRC / "formats").rglob("*.py"):
        text = src_file.read_text(encoding="utf-8")
        for cls in _SCHEMA_CLASSES:
            # Detect a classmethod/staticmethod named 'load' with a Path/Workspace param
            if "def load(" in text or "def from_path(" in text:
                offenders.append(f"{src_file.relative_to(_SRC.parent.parent)}: {cls}.load/from_path")
    assert not offenders, "Schema classes must not carry .load(path) — use a provider instead:\n" + "\n".join(offenders)


def test_path_io_confined_to_providers() -> None:
    """Path I/O symbols must only appear in csp.providers or csp.workspace.providers (plus allowlist)."""
    providers_prefix = str(_SRC / "providers")
    ws_providers_prefix = str(_SRC / "workspace" / "providers")

    offenders: list[str] = []
    for src_file in _SRC.rglob("*.py"):
        path_str = str(src_file)
        if path_str.startswith(providers_prefix) or path_str.startswith(ws_providers_prefix):
            continue
        suffix = str(src_file.relative_to(_SRC))
        if suffix in _PATH_IO_ALLOWLIST:
            continue

        text = src_file.read_text(encoding="utf-8")
        for symbol in _PATH_IO_SYMBOLS:
            if f".{symbol}(" in text:
                offenders.append(f"{src_file.relative_to(_SRC.parent.parent)}: .{symbol}(")
        if "= open(" in text or "with open(" in text:
            offenders.append(f"{src_file.relative_to(_SRC.parent.parent)}: open(")

    assert not offenders, (
        "Path I/O must stay inside csp.providers / csp.workspace.providers (add to "
        "_PATH_IO_ALLOWLIST with a reason if intentional):\n" + "\n".join(offenders)
    )


# ---------------------------------------------------------------------------
# DI boundary: workflow must not lazy-import concrete providers inside functions.
# ---------------------------------------------------------------------------


def _function_body_imports(source: str) -> list[tuple[int, str, list[str]]]:
    """Return (lineno, module_name, imported_names) for imports inside function bodies.

    Skips TYPE_CHECKING-guarded blocks (same rule as _module_level_imports).
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []

    parent: dict[int, ast.AST] = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parent[id(child)] = node

    def ancestors(node: ast.AST) -> list[ast.AST]:
        chain = []
        cur = parent.get(id(node))
        while cur is not None:
            chain.append(cur)
            cur = parent.get(id(cur))
        return chain

    results: list[tuple[int, str, list[str]]] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        ancs = ancestors(node)
        if not _is_inside_function(node, ancs):
            continue
        if _is_inside_type_checking(ancs):
            continue
        if isinstance(node, ast.Import):
            for alias in node.names:
                results.append((node.lineno, alias.name, [alias.asname or alias.name]))
        elif isinstance(node, ast.ImportFrom) and node.module:
            names = [alias.name for alias in node.names]
            results.append((node.lineno, node.module, names))
    return results


_DI_FORBIDDEN_PREFIXES = (
    "csp.providers",
    "csp.workspace.providers",
    "csp.workspace.identity",
)


def test_workflow_no_lazy_provider_imports() -> None:
    """csp.workflow functions must not lazy-import concrete providers or workspace internals."""
    workflow_dir = _SRC / "workflow"
    offenders: list[str] = []
    for src_file in sorted(workflow_dir.rglob("*.py")):
        source = src_file.read_text(encoding="utf-8")
        for lineno, module_name, names in _function_body_imports(source):
            is_violation = any(module_name.startswith(p) for p in _DI_FORBIDDEN_PREFIXES)
            if not is_violation and module_name == "csp.workspace" and "default_workspace" in names:
                is_violation = True
            if is_violation:
                rel = src_file.relative_to(_SRC.parent.parent)
                offenders.append(f"  {rel}:{lineno}: lazy import of `{module_name}`")

    assert not offenders, (
        "Workflow functions must not lazy-import providers/workspace internals "
        "(move to module level or inject via parameter):\n" + "\n".join(offenders)
    )
