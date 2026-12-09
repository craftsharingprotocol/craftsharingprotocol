"""Real subprocess registration and verified SDK reads over JSON-RPC stdio."""

import os
import re
import runpy
import subprocess
import sys
from contextlib import ExitStack, closing
from pathlib import Path

import pytest
from csp_sdk.backend import StoreAddressing
from csp_sdk.client import Client, MemoryIndexState, StdioRegistration, connect_stdio, open_stdio
from csp_sdk.client.connections import Connection, Connections
from csp_sdk.client.transport import StdioSession
from csp_sdk.errors import OperationError
from csp_sdk.examples.create_demo_store import create_demo_store
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.identity import CraftUri, StoreUri
from csp_sdk.rpc.methods import Method
from helpers import ID, OTHER_ID, USER_URI, bundle, install, seed

from csp_backend_file.addressing import FileAddressing
from csp_backend_file.cli import main
from csp_backend_file.factory import BackendFactory

PYTHON_BLOCK = re.compile(r'^```python(?: title="[^"]+")?\n(.*?)^```$', re.MULTILINE | re.DOTALL)


def test_documented_file_backend(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture) -> None:
    """Run the documented reader against both file servers, then the documented read check."""
    docs = Path(__file__).resolve().parents[4] / "sdk/docs"
    guide = (docs / "build-a-backend.md").read_text()
    server, command, check = PYTHON_BLOCK.findall(guide)
    reader = PYTHON_BLOCK.search((docs / "build-a-client.md").read_text())
    assert reader is not None
    monkeypatch.chdir(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setenv("PATH", os.pathsep.join((str(Path(sys.executable).parent), os.environ["PATH"])))
    Path("file_backend.py").write_text(server)
    script = Path("search_store.py")
    script.write_text(reader[1])
    store = seed(tmp_path / "practice/demo", bundle())
    monkeypatch.setattr(sys, "argv", [str(script), "retry"])
    runpy.run_path(str(script))
    output = capfd.readouterr().out
    name, revision, address = output.splitlines()
    assert name == "Craft name: retry-helper"
    digest = revision.removeprefix("Craft revision: ")
    assert address == f"Store address: {store}"

    script.write_text(re.sub(r"^command = .*?$", command.rstrip(), reader[1], flags=re.MULTILINE))
    runpy.run_path(str(script))
    captured = capfd.readouterr()
    assert captured.out == output
    assert captured.err == f"Serving stores under {(tmp_path / 'practice').resolve()}\n"

    backend = runpy.run_path("file_backend.py")["make_backend"](tmp_path / "practice")
    assert backend.operations.fetch(CraftUri(store, ID)).index.default_revision_digest == digest
    assert backend.operations.publish is None
    install(tmp_path / "practice/demo", bundle("review-checklist", OTHER_ID))
    Path("check_backend.py").write_text(check)
    monkeypatch.setattr(sys, "argv", ["check_backend.py", "retry-helper"])
    runpy.run_path("check_backend.py")
    assert capfd.readouterr().out == "Checked reads for: retry-helper\n"


def test_documented_publish_and_verify(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """Publish the files from the authoring guide and verify the acknowledged revision."""
    guide = Path(__file__).resolve().parents[4] / "sdk/docs/create-and-verify.md"
    text = guide.read_text()
    commands = re.findall(r'^```sh title="Terminal"\n(.*?)^```$', text, re.MULTILINE | re.DOTALL)
    script, folder_script = PYTHON_BLOCK.findall(text)
    expected, shown_match, shown_failure = re.findall(r"^```text\n(.*?)^```$", text, re.MULTILINE | re.DOTALL)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", os.pathsep.join((str(Path(sys.executable).parent), os.environ["PATH"])))
    Path("practice").mkdir()
    create_demo_store(Path("practice").resolve())
    for command in commands:
        if command.startswith(("cat > CRAFT.md", "mkdir references")):
            subprocess.run(["sh", "-c", command], check=True)  # noqa: S603, S607
    Path("publish_and_verify.py").write_text(script)

    runpy.run_path("publish_and_verify.py")
    published, verified, output = capsys.readouterr().out.split("\n", 2)
    shown_published, shown_verified, shown_output = expected.split("\n", 2)
    digest = published.removeprefix("Published revision: ")
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", digest)
    assert verified == f"Verified revision: {digest}"
    assert shown_published.removesuffix("4f1c...") == "Published revision: sha256:"
    assert shown_verified == shown_published.replace("Published", "Verified")
    assert output == shown_output

    copy = next(command for command in commands if command.startswith("DIGEST="))
    subprocess.run(["sh", "-c", copy.replace("sha256:4f1c...", digest)], check=True)  # noqa: S603, S607
    Path("verify_folder.py").write_text(folder_script)
    monkeypatch.setattr(sys, "argv", ["verify_folder.py", "received", digest])
    runpy.run_path("verify_folder.py")
    assert capsys.readouterr().out == shown_match.replace("sha256:4f1c...", digest)
    add_file = next(command for command in commands if "notes.txt" in command).splitlines()[0]
    subprocess.run(["sh", "-c", add_file], check=True)  # noqa: S603, S607
    with pytest.raises(SystemExit) as failure:
        runpy.run_path("verify_folder.py")
    assert f"{failure.value.code}\n" == shown_failure


@pytest.mark.parametrize("writable", [False, True])
def test_stdio_preset(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, writable: bool) -> None:
    """Use canonical roots to retrieve Crafts and expose only explicit write capabilities."""
    original = bundle()
    store = seed(tmp_path / "team space", original)
    alias = tmp_path / "alias"
    alias.symlink_to(tmp_path / "team space", target_is_directory=True)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", os.pathsep.join((str(Path(sys.executable).parent), os.environ["PATH"])))
    registration = BackendFactory.file_stdio(
        roots=(Path("alias"), tmp_path / "team space"), user_uri=USER_URI if writable else None
    )
    assert registration.command == (
        "csp-backend-file",
        "serve",
        "--stdio",
        "--root",
        str(tmp_path / "team space"),
        *(("--user-uri", USER_URI) if writable else ()),
    )
    with closing(StdioSession(registration)) as session:
        assert session.request(Method.WHOAMI, {"store_uri_prefix": str(store) + "/"}) == {
            "user_uri": USER_URI if writable else None
        }
    with open_stdio(registration) as backend:
        assert (backend.operations.publish is not None) is writable
        assert (backend.operations.update is not None) is writable
        assert (backend.operations.deprecate is not None) is writable
        assert (backend.operations.revoke is not None) is writable
        client = Client(backend, MemoryIndexState())
        assert set(client.fetch(CraftUri(store, ID)).for_use().files.files) == set(original.files)


def test_stdio_preset_requires_roots(tmp_path: Path) -> None:
    """Reject empty scopes and malformed write identities before starting a process."""
    with pytest.raises(ValueError, match="at least one"):
        BackendFactory.file_stdio(roots=())
    with pytest.raises(InvalidDataError, match="UserUri"):
        BackendFactory.file_stdio(roots=(tmp_path,), user_uri="invalid")


@pytest.mark.parametrize("prefix", ["csp+file://", "csp+file:", "csp+FILE://LOCALHOST"])
def test_stdio(tmp_path: Path, prefix: str) -> None:
    """Discover file backend and retrieve exact bytes through a real backend process."""
    original = bundle()
    store = seed(tmp_path, original)
    registration = StdioRegistration(
        addressing=StoreAddressing(store),
        command=(sys.executable, "-m", "csp_backend_file", "serve", "--stdio", "--root", str(tmp_path)),
    )
    with connect_stdio({"file": registration}, MemoryIndexState()) as client:
        requested = StoreUri(prefix + str(store).removeprefix("csp+file://"))
        result = client.fetch(CraftUri(requested, ID)).for_use()
        assert set(result.files.files) == set(original.files)


@pytest.mark.parametrize(("root", "user_uris"), [("missing", []), ("", ["--user-uri", "not a user"])])
def test_invalid_registration(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], root: str, user_uris: list[str]
) -> None:
    """Report invalid startup roots and user URIs on stderr without contaminating protocol stdout."""
    assert main(["serve", "--stdio", "--root", str(tmp_path / root), *user_uris]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert "startup failed" in output.err


def test_named_connections_route_directory_scopes(tmp_path: Path) -> None:
    """Named connections route disjoint directory boundaries and reject overlap."""
    roots = (tmp_path / "team", tmp_path / "other")
    original = bundle()
    stores = tuple(seed(root, original) for root in roots)
    with ExitStack() as stack:
        connections = {}
        for root in roots:
            registration = StdioRegistration(
                addressing=FileAddressing((root,)),
                command=(sys.executable, "-m", "csp_backend_file", "serve", "--stdio", "--root", str(root)),
            )
            remote = stack.enter_context(open_stdio(registration))
            connections[root.name] = Connection(backend=remote, retire=remote.close)
        routed = Connections(connections)
        client = Client(routed, MemoryIndexState(), invalid_ack=routed.retire)
        for store in stores:
            assert set(client.fetch(CraftUri(store, ID)).for_use().files.files) == set(original.files)
        with pytest.raises(OperationError):
            client.fetch(CraftUri(StoreUri("csp+" + (roots[1] / "unregistered").as_uri()), ID))
        with pytest.raises(ValueError, match="overlapping scopes"):
            Connections({**connections, "duplicate": connections[roots[0].name]})
