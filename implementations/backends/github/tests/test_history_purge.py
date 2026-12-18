"""Verify atomic deletion against Git and exercise both JSON-RPC entry points."""

import hashlib
import json
import os
import shlex
import shutil
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from csp_sdk.errors import PermissionDeniedError, UnavailableError
from csp_sdk.model import CraftUri
from csp_sdk.model.revision import File
from csp_sdk.rpc.dispatch import Dispatcher, dispatch_line
from helpers import ID, URI, BackendSetup, revision_files

from csp_backend_github import api as api_module
from csp_backend_github.api import GhApi
from csp_backend_github.errors import GitHubReason, RefUpdateRejectedError, detail
from csp_backend_github.history import GitHistory, publish_deletion
from csp_backend_github.repository import Snapshot
from csp_backend_github.testing.fake_github import FakeGitHub

REF = "refs/heads/main"
REVISIONS = f".csp_store/crafts/{ID}/revisions/"
OLD = REVISIONS + "old/CRAFT.md"
NEW = REVISIONS + "new/CRAFT.md"
INDEX = f".csp_store/crafts/{ID}/craft_index.json"


@pytest.fixture
def empty_remote(tmp_path: Path) -> GitHistory:
    """Create a disposable bare Git remote and writer."""
    git = shutil.which("git")
    assert git is not None
    origin, writer = tmp_path / "origin.git", tmp_path / "writer"
    environment = {
        "PATH": os.environ["PATH"],
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "CSP Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "CSP Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    GitHistory(git, tmp_path, origin.as_uri(), environment).run("init", "--bare", "-b", "main", str(origin))
    writer.mkdir()
    history = GitHistory(git, writer, origin.as_uri(), environment)
    history.run("init", "-b", "main")
    return history


@pytest.fixture
def remote(empty_remote: GitHistory) -> GitHistory:
    """Publish two distinct revision paths to the local remote."""
    history = empty_remote
    writer = history.directory
    for path, content in {OLD: "Old Craft example", NEW: "Current Craft example", INDEX: '{"revisions":{}}'}.items():
        file = writer / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content)
    history.run("add", ".")
    history.run("commit", "-m", "Publish Craft")
    history.run("push", history.remote, REF)
    return history


def _scratch(tmp_path: Path, writer: GitHistory) -> GitHistory:
    directory = tmp_path / "scratch"
    directory.mkdir()
    return GitHistory(writer.git, directory, writer.remote, writer.environment)


def _server(tmp_path: Path, writer: GitHistory) -> GitHistory:
    return GitHistory(writer.git, tmp_path / "origin.git", writer.remote, writer.environment)


@pytest.mark.parametrize("whole_craft", [False, True])
def test_deletion_and_history_become_visible_together(tmp_path: Path, remote: GitHistory, *, whole_craft: bool) -> None:
    """Keep live files until the same ref update publishes deletion and removes historical revisions."""
    head = remote.run("rev-parse", REF)
    history = _scratch(tmp_path, remote)
    server = _server(tmp_path, remote)
    path = REVISIONS if whole_craft else REVISIONS + "old/"
    files: dict[str, File | None] = {OLD: None, INDEX: File(INDEX, b"Deleted")}
    if whole_craft:
        files[NEW] = None
    replacement = history.prepare(REF, head, path, files, "Delete Craft")
    assert history.refs() == f"{head}\t{REF}"
    assert server.run("show", f"{REF}:{INDEX}") == '{"revisions":{}}'
    history.push(REF, head, replacement)
    assert server.run("show", f"{REF}:{INDEX}") == "Deleted"
    assert server.run("log", "--oneline", REF, "--", path) == ""
    if not whole_craft:
        assert server.run("show", f"{REF}:{NEW}") == "Current Craft example"


def test_purge_refuses_extra_refs(tmp_path: Path, remote: GitHistory) -> None:
    """Keep the remote tree intact when a tag retains the reviewed history."""
    head = remote.run("rev-parse", REF)
    remote.run("tag", "release", head)
    remote.run("push", remote.remote, "refs/tags/release")
    with pytest.raises(PermissionDeniedError, match="only the expected default branch"):
        _scratch(tmp_path, remote).prepare(REF, head, REVISIONS, {}, "")
    assert _server(tmp_path, remote).run("rev-parse", REF) == head


def test_purge_refuses_blobs_shared_with_another_path(tmp_path: Path, remote: GitHistory) -> None:
    """Keep live state when a different path retains the same bytes."""
    (remote.directory / "copy.txt").write_text("Old Craft example")
    remote.run("add", ".")
    remote.run("commit", "-m", "Keep a copy")
    remote.run("push", remote.remote, REF)
    head = remote.run("rev-parse", REF)
    with pytest.raises(PermissionDeniedError, match="still used elsewhere"):
        _scratch(tmp_path, remote).prepare(REF, head, REVISIONS + "old/", {OLD: None}, "Delete revision")
    assert _server(tmp_path, remote).run("show", f"{REF}:{OLD}") == "Old Craft example"


def test_purge_refuses_a_file_unchanged_in_a_retained_revision(tmp_path: Path, remote: GitHistory) -> None:
    """Keep the older revision when a retained revision holds an identical file."""
    old, new = REVISIONS + "old/", REVISIONS + "new/"
    for path in (old + "LICENSE", new + "LICENSE"):
        (remote.directory / path).write_text("MIT")
    remote.run("add", ".")
    remote.run("commit", "-m", "Keep LICENSE in the newer revision")
    remote.run("push", remote.remote, REF)
    head = remote.run("rev-parse", REF)
    files: dict[str, File | None] = {OLD: None, old + "LICENSE": None}
    with pytest.raises(PermissionDeniedError) as exc:
        _scratch(tmp_path, remote).prepare(REF, head, old, files, "Delete revision")
    assert exc.value.details.backend == detail(GitHubReason.HISTORY_SHARED_BLOBS)
    assert _server(tmp_path, remote).run("show", f"{REF}:{old}LICENSE") == "MIT"


def test_git_older_than_filter_repo_support_is_refused(tmp_path: Path) -> None:
    """Report an unsupported Git before cloning anything."""
    git = tmp_path / "git"
    git.write_text('#!/bin/sh\necho "git version 2.30.1"\n')
    git.chmod(0o755)
    with pytest.raises(UnavailableError, match=r"Git 2\.36 or later"):
        publish_deletion(
            cast("Snapshot", None),
            {},
            REVISIONS,
            "Delete Craft",
            remote="https://example.com/alice/store.git",
            email="7+alice@users.noreply.example.com",
            environment={"PATH": str(tmp_path)},
            verify=lambda: None,
        )


def test_rewrite_commits_as_the_account_noreply_address(monkeypatch: pytest.MonkeyPatch) -> None:
    """Attribute the deletion commit with the account id on the repository's host."""
    api = GhApi("enterprise.example.com", "/trusted/gh", {})
    captured: dict[str, object] = {}
    monkeypatch.setattr(api, "request", lambda *_args, **_kwargs: {"id": 7, "login": "alice"})
    monkeypatch.setattr(api, "git_environment", lambda _remote: {})
    monkeypatch.setattr(api_module, "publish_deletion", lambda *_args, **kwargs: captured.update(kwargs))
    snapshot = SimpleNamespace(repository="repos/alice/store")
    api.rewrite_history(cast("Snapshot", snapshot), {}, REVISIONS, "Delete Craft", lambda: None)
    assert captured["email"] == "7+alice@users.noreply.enterprise.example.com"
    assert captured["remote"] == "https://enterprise.example.com/alice/store.git"


def test_purge_does_not_overwrite_an_intervening_push(
    tmp_path: Path, remote: GitHistory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Use the exact branch lease even if the writer moves after the last preflight."""
    head = remote.run("rev-parse", REF)
    history = _scratch(tmp_path, remote)
    replacement = history.prepare(REF, head, REVISIONS + "old/", {OLD: None}, "Delete revision")
    run = history.run

    def concurrent_write(command: str, *args: str, data: bytes | None = None) -> str:
        if command == "push":
            remote.run("commit", "--allow-empty", "-m", "Concurrent publication")
            remote.run("push", remote.remote, REF)
        return run(command, *args, data=data)

    monkeypatch.setattr(history, "run", concurrent_write)
    with pytest.raises(RefUpdateRejectedError):
        history.push(REF, head, replacement)
    assert _server(tmp_path, remote).run("rev-parse", REF) == remote.run("rev-parse", REF)


def test_ref_change_during_receive_is_contention(tmp_path: Path, remote: GitHistory) -> None:
    """Preserve a competing ref update made after the server has accepted the push request."""
    head = remote.run("rev-parse", REF)
    history = _scratch(tmp_path, remote)
    replacement = history.prepare(REF, head, REVISIONS + "old/", {OLD: None}, "Delete revision")
    server = _server(tmp_path, remote)
    tree = server.run("rev-parse", head + "^{tree}")
    competing = server.run("commit-tree", tree, "-p", head, "-m", "Concurrent publication")
    marker = tmp_path / "hook-ran"
    probe = tmp_path / "probe.git"
    server.run("init", "--bare", "-b", "main", str(probe))
    probe_hook = probe / "hooks" / "pre-receive"
    probe_hook.write_text(f"#!/bin/sh\nset -e\ntouch {shlex.quote(str(marker))}\n")
    probe_hook.chmod(0o755)
    remote.run("push", str(probe), REF)
    if not marker.exists():
        pytest.skip("git hooks do not run in this environment")
    marker.unlink()
    hook = server.directory / "hooks" / "pre-receive"
    hook.write_text(
        f"#!/bin/sh\nset -e\ntouch {shlex.quote(str(marker))}\n"
        f"unset GIT_QUARANTINE_PATH\ngit update-ref {REF} {competing} {head}\n"
    )
    hook.chmod(0o755)

    with pytest.raises(RefUpdateRejectedError, match="changed during the history push"):
        history.push(REF, head, replacement)
    assert marker.exists()
    assert server.run("rev-parse", REF) == competing
    assert server.run("show", f"{REF}:{OLD}") == "Old Craft example"


def test_ref_change_during_push_is_contention_without_hooks(
    tmp_path: Path, remote: GitHistory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Map a rejected push with a moved tip to contention, without relying on server hooks."""
    head = remote.run("rev-parse", REF)
    history = _scratch(tmp_path, remote)
    replacement = history.prepare(REF, head, REVISIONS + "old/", {OLD: None}, "Delete revision")
    server = _server(tmp_path, remote)
    tree = server.run("rev-parse", head + "^{tree}")
    competing = server.run("commit-tree", tree, "-p", head, "-m", "Concurrent publication")
    run = history.run

    def rejected_push(command: str, *args: str, data: bytes | None = None) -> str:
        if command == "push":
            server.run("update-ref", REF, competing, head)
            raise PermissionDeniedError("rejected")
        return run(command, *args, data=data)

    monkeypatch.setattr(history, "run", rejected_push)
    with pytest.raises(RefUpdateRejectedError, match="changed during the history push"):
        history.push(REF, head, replacement)
    assert server.run("rev-parse", REF) == competing


def test_purge_acknowledges_default_branch_when_a_tag_appears_during_push(
    tmp_path: Path, remote: GitHistory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify the leased branch independently of a concurrently created tag."""
    head = remote.run("rev-parse", REF)
    history = _scratch(tmp_path, remote)
    replacement = history.prepare(REF, head, REVISIONS + "old/", {OLD: None}, "Delete revision")
    run = history.run

    def concurrent_tag(command: str, *args: str, data: bytes | None = None) -> str:
        if command == "push":
            remote.run("tag", "release", head)
            remote.run("push", remote.remote, "refs/tags/release")
        return run(command, *args, data=data)

    monkeypatch.setattr(history, "run", concurrent_tag)
    history.push(REF, head, replacement)
    server = _server(tmp_path, remote)
    assert server.run("rev-parse", REF) == replacement
    assert server.run("log", "--oneline", REF, "--", OLD) == ""
    assert server.run("rev-parse", "refs/tags/release") == head


def test_rejected_force_push_leaves_craft_untouched(tmp_path: Path, remote: GitHistory) -> None:
    """Map a definite force-push refusal while preserving the original remote tree."""
    head = remote.run("rev-parse", REF)
    server = _server(tmp_path, remote)
    server.run("config", "receive.denyNonFastForwards", "true")
    history = _scratch(tmp_path, remote)
    replacement = history.prepare(REF, head, REVISIONS + "old/", {OLD: None}, "Delete revision")
    with pytest.raises(PermissionDeniedError, match="rejected the history rewrite"):
        history.push(REF, head, replacement)
    assert server.run("show", f"{REF}:{OLD}") == "Old Craft example"


@pytest.mark.parametrize("whole_craft", [False, True])
@pytest.mark.parametrize("visibility", ["private", "public"])
@pytest.mark.parametrize("block_rewrite", [False, True])
def test_rpc_deletion_uses_the_history_rewrite(
    setup_backend: BackendSetup,
    monkeypatch: pytest.MonkeyPatch,
    visibility: str,
    *,
    whole_craft: bool,
    block_rewrite: bool,
) -> None:
    """Apply the prepared deletion on success and keep live state on refusal."""
    api, backend = setup_backend
    api.repos["alice/store"]["visibility"] = visibility
    first = backend.operations.publish(URI, revision_files())
    second = backend.operations.update(URI, revision_files("new-name", prior=revision_files()), first.index.digest)
    expected_tip = api.repos["alice/store"]["head"]
    before = api.files("alice/store")
    target = URI if whole_craft else CraftUri(URI.store, URI.id, first.revision)

    rewrite = api.rewrite_history

    def observe(
        snapshot: Snapshot, files: dict[str, File | None], prefix: str, message: str, verify: Callable[[], None]
    ) -> None:
        expected = REVISIONS if whole_craft else REVISIONS + first.revision.removeprefix("sha256:") + "/"
        assert prefix == expected
        if files:
            assert INDEX in files
        assert snapshot.visibility == visibility
        if block_rewrite:
            raise PermissionDeniedError("blocked", backend=detail(GitHubReason.HISTORY_REFS_CHANGED))
        rewrite(snapshot, files, prefix, message, verify)

    monkeypatch.setattr(api, "rewrite_history", observe)
    dispatcher = Dispatcher(backend)
    request = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "crafts/delete" if whole_craft else "crafts/revisions/delete",
            "params": {"craft_uri": str(target), "expected_index_digest": second.index.digest},
        }
    ).encode()
    result = dispatch_line(dispatcher, request)
    if not block_rewrite:
        assert isinstance(result, dict)
        assert "result" in result
        record = "tombstone" if whole_craft else "index"
        assert result["result"]["craft"][record]["id"] == ID
        deleted_tip = api.repos["alice/store"]["head"]
        assert deleted_tip != expected_tip
        assert dispatch_line(dispatcher, request) == result
        assert api.repos["alice/store"]["head"] == deleted_tip
        return
    assert result == {
        "jsonrpc": "2.0",
        "id": 1,
        "error": {
            "code": 1003,
            "message": "permission-denied",
            "data": {"backend": {"namespace": "github", "reason": "history_refs_changed"}},
        },
    }
    assert api.repos["alice/store"]["head"] == expected_tip
    assert api.files("alice/store") == before


def _commit_files(writer: GitHistory, files: dict[str, bytes], message: str) -> None:
    for path, content in files.items():
        file = writer.directory / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(content)
    writer.run("add", ".")
    writer.run("commit", "-m", message)
    writer.run("push", writer.remote, REF)


def _bind_git(api: FakeGitHub, writer: GitHistory, monkeypatch: pytest.MonkeyPatch) -> Callable[[], None]:
    """Back the RPC's simulated GitHub API reads with the actual remote branch after each attempt."""
    repo = "alice/store"

    def refresh() -> None:
        writer.run("fetch", writer.remote, REF)
        writer.run("reset", "--hard", "FETCH_HEAD")
        files = {name: (writer.directory / name).read_bytes() for name in writer.run("ls-files").splitlines()}
        api.seed(repo, files)
        head = writer.run("rev-parse", REF)
        api.commits[head] = api.commits[api.repos[repo]["head"]]
        api.repos[repo]["head"] = head

    def rewrite(
        snapshot: Snapshot, files: dict[str, File | None], path: str, message: str, verify: Callable[[], None]
    ) -> None:
        try:
            publish_deletion(
                snapshot,
                files,
                path,
                message,
                remote=writer.remote,
                email="test@example.com",
                environment=writer.environment,
                verify=verify,
            )
        finally:
            refresh()

    refresh()
    monkeypatch.setattr(api, "rewrite_history", rewrite)
    return refresh


def _observe_pushes(writer: GitHistory, monkeypatch: pytest.MonkeyPatch, *, lose_reply: bool) -> list[str]:
    git = GitHistory.run
    pushes = []
    server = _server(writer.directory.parent, writer)

    def lose_ack(history: GitHistory, command: str, *args: str, data: bytes | None = None) -> str:
        output = git(history, command, *args, data=data)
        if command == "push" and history is not writer:
            pushes.append(output)
            if lose_reply:
                tip = server.run("rev-parse", REF)
                tree = server.run("rev-parse", tip + "^{tree}")
                newer = server.run("commit-tree", tree, "-p", tip, "-m", "Another writer")
                server.run("update-ref", REF, newer, tip)
                raise UnavailableError("lost push acknowledgement")
        return output

    monkeypatch.setattr(GitHistory, "run", lose_ack)
    return pushes


@pytest.mark.parametrize("whole_craft", [False, True])
@pytest.mark.parametrize("legacy", [False, True])
def test_rpc_verifies_deletion_against_git(
    setup_backend: BackendSetup,
    empty_remote: GitHistory,
    monkeypatch: pytest.MonkeyPatch,
    *,
    legacy: bool,
    whole_craft: bool,
) -> None:
    """Drive fresh and legacy deletes, retries, and restored content through both RPCs."""
    api, backend = setup_backend
    writer = empty_remote
    first = backend.operations.publish(URI, revision_files())
    second = backend.operations.update(URI, revision_files("second", prior=revision_files()), first.index.digest)
    live = api.files("alice/store")
    target = URI if whole_craft else CraftUri(URI.store, URI.id, first.revision)
    prefix = REVISIONS if whole_craft else REVISIONS + first.revision.removeprefix("sha256:") + "/"
    deleted_files = {path: content for path, content in live.items() if path.startswith(prefix)}
    assert deleted_files
    _commit_files(writer, live, "Publish revisions")
    dispatcher = Dispatcher(backend)
    request = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "crafts/delete" if whole_craft else "crafts/revisions/delete",
            "params": {"craft_uri": str(target), "expected_index_digest": second.index.digest, "reason": "withdrawn"},
        }
    ).encode()

    expected = None
    if legacy:
        expected = dispatch_line(dispatcher, request)
        assert isinstance(expected, dict)
        assert "result" in expected
        for path in deleted_files:
            (writer.directory / path).unlink()
        _commit_files(writer, api.files("alice/store"), "Legacy deletion")
        assert writer.run("log", "--format=%s", REF, "--", prefix)

    refresh = _bind_git(api, writer, monkeypatch)
    pushes = _observe_pushes(writer, monkeypatch, lose_reply=not legacy)
    result = dispatch_line(dispatcher, request)
    assert isinstance(result, dict)
    assert "result" in result, result
    if legacy:
        assert result == expected
    else:
        assert writer.run("log", "-1", "--format=%s") == "Another writer"
    assert writer.run("log", "--full-history", "--format=%H", REF, "--", prefix) == ""
    reachable = set(writer.run("rev-list", "--objects", "--no-object-names", REF).splitlines())
    assert all(
        writer.run("hash-object", "--stdin", data=content) not in reachable for content in deleted_files.values()
    )
    clean = writer.run("rev-parse", REF)
    assert dispatch_line(dispatcher, request) == result
    assert writer.run("rev-parse", REF) == clean
    assert len(pushes) == 1

    (writer.directory / "restored.txt").write_bytes(next(iter(deleted_files.values())))
    writer.run("add", ".")
    writer.run("commit", "-m", "Restore bytes under another name")
    writer.run("push", writer.remote, REF)
    refresh()
    restored = writer.run("rev-parse", REF)
    failure = dispatch_line(dispatcher, request)
    assert isinstance(failure, dict)
    assert failure["error"]["data"]["backend"]["reason"] == "history_shared_blobs"
    assert writer.run("rev-parse", REF) == restored
    assert len(pushes) == 1


def test_whole_craft_includes_prior_revision_blob_ids(tmp_path: Path, remote: GitHistory) -> None:
    """Refuse a whole-Craft purge when a separately deleted revision has resurfaced."""
    head = remote.run("rev-parse", REF)
    revision = _scratch(tmp_path, remote)
    replacement = revision.prepare(REF, head, REVISIONS + "old/", {OLD: None}, "Delete revision")
    revision.push(REF, head, replacement)
    remote.run("fetch", remote.remote, REF)
    remote.run("reset", "--hard", "FETCH_HEAD")
    _commit_files(remote, {"copy.txt": b"Old Craft example"}, "Restore old revision bytes")
    restored = remote.run("rev-parse", REF)
    whole = GitHistory(remote.git, tmp_path, remote.remote, remote.environment)
    with pytest.raises(PermissionDeniedError, match="still used elsewhere"):
        whole.prepare(REF, restored, REVISIONS, {INDEX: File(INDEX, b"Deleted")}, "Delete Craft")
    assert remote.refs(REF) == f"{restored}\t{REF}"


@pytest.mark.parametrize("whole_craft", [True, False])
def test_missing_legacy_payload_cannot_be_certified(empty_remote: GitHistory, *, whole_craft: bool) -> None:
    """A surviving manifest alone cannot prove that all originally published bytes were purged."""
    files = revision_files()
    manifest = files.get("craft_manifest.json")
    digest = hashlib.sha256(manifest.content).hexdigest()
    prefix = REVISIONS + digest + "/"
    previous = {"revisions": {"sha256:" + digest: {}}}
    _commit_files(
        empty_remote,
        {INDEX: json.dumps(previous).encode(), prefix + manifest.path: manifest.content},
        "Partially retained legacy history",
    )
    (empty_remote.directory / (prefix + manifest.path)).unlink()
    _commit_files(empty_remote, {INDEX: b'{"deleted":{}}'}, "Legacy deletion")
    head = empty_remote.run("rev-parse", REF)
    history = _scratch(empty_remote.directory.parent, empty_remote)
    with pytest.raises(UnavailableError, match="missing historical payload"):
        history.prepare(REF, head, REVISIONS if whole_craft else prefix, {}, "Verify deletion")
    assert empty_remote.refs(REF) == f"{head}\t{REF}"
