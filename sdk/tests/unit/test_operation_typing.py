"""Check public callable contracts in independent modules through one checker run."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

SIGNATURES = {
    "fetch": ("uri: CraftUri", "FetchResult"),
    "fetch_file": ("uri: CraftUri, path: str", "File"),
    "resolve": ("store: StoreUri", "ResolveResult"),
    "publish": (
        "uri: CraftUri, files: RevisionFiles, source: CraftUri | None = None, *, name: str | None = None",
        "MutationResult",
    ),
    "update": (
        (
            "uri: CraftUri, files: RevisionFiles, expected_index_digest: str, "
            "source: CraftUri | None = None, *, name: str | None = None"
        ),
        "MutationResult",
    ),
    "deprecate": (
        "uri: CraftUri, state: LifecycleChange | LifecycleClear, expected_index_digest: str",
        "MutationResult",
    ),
    "revoke": ("uri: CraftUri, state: LifecycleChange | LifecycleClear, expected_index_digest: str", "MutationResult"),
    "search": ("request: SearchRequest", "SearchResult"),
    "search_stores": ("request: StoreSearchRequest", "tuple[StoreSearchHit, ...]"),
}
IMPORTS = """
from contextlib import AbstractContextManager
from csp_sdk.backend import (
    Backend, BackendAddressing, BackendOperations, Fetch, FetchFile, FetchScope, FetchResult,
    LifecycleChange, LifecycleClear, MutationResult, ResolveResult, UriPrefixAddressing,
    SearchRequest, SearchResult, StoreSearchRequest, StoreSearchHit,
)
from csp_sdk.model import CraftUri, StoreUri, RevisionFiles
from csp_sdk.model.revision import File

def fetch(uri: CraftUri) -> FetchResult:
    raise NotImplementedError
"""


def implementation(operation: str, parameters: str, result_type: str) -> str:
    """Assign a separately named implementation to its public callback field."""
    arguments = "fetch=candidate" if operation == "fetch" else f"fetch=fetch, {operation}=candidate"
    return (
        f"\ndef candidate({parameters}) -> {result_type}:\n    raise NotImplementedError\n"
        f"\nbackend = BackendOperations({arguments})\n"
    )


def case_modules() -> dict[str, tuple[str, str | None]]:
    """Keep valid signatures, incompatible callbacks, defaults, scope, and async cases independent."""
    cases: dict[str, tuple[str, str | None]] = {}
    for operation, (parameters, result_type) in SIGNATURES.items():
        cases[f"{operation}_valid"] = (implementation(operation, parameters, result_type), None)
        name = parameters.split(":", 1)[0]
        tail = parameters.split(",", 1)
        wrong_parameter = name + ": int" + (", " + tail[1] if len(tail) > 1 else "")
        for fault, signature, result in (
            ("parameter_type", wrong_parameter, result_type),
            ("return_type", parameters, "str"),
            ("missing_parameter", "", result_type),
        ):
            cases[f"{operation}_{fault}"] = (implementation(operation, signature, result), "bad-argument-type")
    for operation in ("publish", "update"):
        parameters, result_type = SIGNATURES[operation]
        cases[f"{operation}_required_source"] = (
            implementation(
                operation, parameters.replace("source: CraftUri | None = None", "source: CraftUri | None"), result_type
            ),
            "bad-argument-type",
        )
    cases["missing_fetch"] = ("\nbackend = BackendOperations()\n", "missing-argument")
    for scope_result in ("AbstractContextManager[None]", "str"):
        cases["scope_valid" if scope_result == "AbstractContextManager[None]" else "scope_invalid"] = (
            f"""
def read(address: CraftUri) -> FetchResult:
    raise NotImplementedError

def read_file(address: CraftUri, relative_path: str) -> File:
    raise NotImplementedError

def scope() -> {scope_result}:
    raise NotImplementedError

handler: Fetch = read
file_handler: FetchFile = read_file

def configure(scope_factory: FetchScope) -> BackendOperations:
    return BackendOperations(fetch=handler, fetch_file=file_handler, fetch_scope=scope_factory)

backend = configure(scope)
""",
            None if scope_result == "AbstractContextManager[None]" else "bad-argument-type",
        )
    cases["async_fetch"] = (
        """
async def candidate(uri: CraftUri) -> FetchResult:
    raise NotImplementedError

backend = BackendOperations(fetch=candidate)
""",
        "bad-argument-type",
    )
    for fault in ("valid", "missing_addressing", "wrong_operations", "wrong_addressing"):
        operations = 'return "invalid"' if fault == "wrong_operations" else "return BackendOperations(fetch=fetch)"
        result = "str" if fault == "wrong_operations" else "BackendOperations"
        addressing = ""
        if fault != "missing_addressing":
            policy_type = "str" if fault == "wrong_addressing" else "BackendAddressing"
            policy = '"demo"' if fault == "wrong_addressing" else 'UriPrefixAddressing("demo")'
            addressing = f"\n    @property\n    def addressing(self) -> {policy_type}:\n        return {policy}\n"
        cases[f"backend_{fault}"] = (
            f"""
class Configured:
    @property
    def operations(self) -> {result}:
        {operations}
{addressing}
def consume(backend: Backend) -> None:
    pass

consume(Configured())
""",
            None if fault == "valid" else "bad-argument-type",
        )
    cases["backend_raw_operations"] = (
        """
def consume(backend: Backend) -> None:
    pass

consume(BackendOperations(fetch=fetch))
""",
        "bad-argument-type",
    )
    return cases


CASES = case_modules()


@pytest.fixture(scope="module")
def typing_errors(tmp_path_factory: pytest.TempPathFactory) -> dict[str, list[str]]:
    """Check every independent consumer module once and attribute each diagnostic to its file."""
    directory = tmp_path_factory.mktemp("operation_typing")
    modules = {}
    for name, (source, _) in CASES.items():
        path = directory / f"{name}.py"
        path.write_text(IMPORTS + source, encoding="utf-8")
        modules[path.resolve()] = name
    checked = subprocess.run(  # noqa: S603
        [
            sys.executable,
            "-m",
            "pyrefly",
            "check",
            "--config",
            str(Path(__file__).parents[2] / "pyproject.toml"),
            "--python-interpreter-path",
            sys.executable,
            "--output-format",
            "json",
            "--min-severity",
            "error",
            *map(str, modules),
        ],
        cwd=directory,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    output = checked.stdout + checked.stderr
    assert checked.returncode == 1, output
    errors: dict[str, list[str]] = {name: [] for name in CASES}
    for error in json.loads(checked.stdout)["errors"]:
        path = (directory / error["path"]).resolve()
        assert path in modules, output
        errors[modules[path]].append(error["name"])
    return errors


@pytest.mark.parametrize("name", CASES)
def test_operation_signature(name: str, typing_errors: dict[str, list[str]]) -> None:
    """Each module must produce exactly its expected error, including no errors for accepted callbacks."""
    expected = CASES[name][1]
    assert typing_errors[name] == ([] if expected is None else [expected])
