"""Prepare the deleted store tree and its rewritten history in a disposable Git repository."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

from csp_sdk.backend.model_errors import stored_data
from csp_sdk.errors import PermissionDeniedError, UnavailableError
from csp_sdk.model.documents import load
from csp_sdk.model.index import CRAFT_INDEX_FILENAME
from csp_sdk.model.revision import CRAFT_MANIFEST_FILENAME, File, inspect_manifest
from csp_sdk.model.store import REVISIONS_DIR

from csp_backend_github.errors import GitHubReason, RefUpdateRejectedError, detail

if TYPE_CHECKING:
    from collections.abc import Callable

    from csp_backend_github.repository import Snapshot


MINIMUM_GIT = (2, 36)


class GitHistory:
    """Run Git with a repository-scoped credential and no checkout or ambient Git configuration."""

    def __init__(self, git: str, directory: Path, remote: str, environment: dict[str, str]) -> None:
        self.git, self.directory, self.remote, self.environment = git, directory, remote, environment

    def run(self, command: str, *args: str, data: bytes | None = None) -> str:
        """Return a Git result without forwarding its diagnostics."""
        return self._output(command, *args, data=data).decode("utf-8", errors="replace").strip()

    def _output(self, command: str, *args: str, data: bytes | None = None) -> bytes:
        argv = [sys.executable, "-m", "git_filter_repo"] if command == "filter-repo" else [self.git, command]
        try:
            result = subprocess.run(  # noqa: S603  Trusted executables and argument vectors.
                [*argv, *args],
                cwd=self.directory,
                env=self.environment,
                capture_output=True,
                input=data,
                timeout=600,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise UnavailableError(f"Git {command} did not return a confirmed result") from exc
        if result.returncode:
            if command == "push":
                if b"\t[rejected] (stale info)" in result.stdout:
                    raise RefUpdateRejectedError("default branch changed before the history push")
                if b"\t[remote rejected]" in result.stdout:
                    raise PermissionDeniedError(
                        "GitHub rejected the history rewrite",
                        backend=detail(GitHubReason.HISTORY_PUSH_REJECTED),
                    )
            raise UnavailableError(f"Git {command} failed")
        return result.stdout

    def refs(self, *patterns: str) -> str:
        """Read advertised refs from the designated remote."""
        return self.run("ls-remote", "--refs", self.remote, *patterns)

    def prepare(self, ref: str, head: str, path: str, files: dict[str, File | None], message: str) -> str:
        """Prepare a replacement tip whose tree matches the deletion and history omits its blobs."""
        self.run("clone", "--bare", "--single-branch", "--no-tags", "--", self.remote, "store.git")
        self.directory /= "store.git"
        if self.run("rev-parse", "HEAD") != head or self.run("symbolic-ref", "HEAD") != ref:
            raise RefUpdateRejectedError("default branch changed during history preparation")

        has_history = self.run("rev-list", "-1", "--full-history", head, "--", path)
        if has_history:
            self._require_single_ref(ref, head)
        record, removed = self._deletion_record(head, path, settled=not files)
        content = ("\n".join(sorted(removed)) + "\n").encode()
        changes = {**files, record: File(record, content)}
        tree = self._write_tree(head, changes, path)
        if has_history or tree != self.run("rev-parse", head + "^{tree}"):
            deleted = self.run("commit-tree", tree, "-p", head, "-F", "-", data=message.encode())
            self.run("update-ref", ref, deleted, head)
        if has_history:
            flags = ("--force", "--sensitive-data-removal", "--no-fetch", "--invert-paths")
            self.run("filter-repo", *flags, "--path", path)
            if self.run("rev-parse", ref + "^{tree}") != tree or self.run(
                "rev-list", "-1", "--full-history", ref, "--", path
            ):
                raise UnavailableError("history rewrite did not preserve the deletion tree or remove its paths")
        if removed.intersection(self.run("rev-list", "--objects", "--no-object-names", ref).splitlines()):
            raise PermissionDeniedError(
                "some deleted bytes are still used elsewhere in branch history",
                backend=detail(GitHubReason.HISTORY_SHARED_BLOBS),
            )
        return self.run("rev-parse", ref)

    def _deletion_record(self, head: str, path: str, *, settled: bool) -> tuple[str, set[str]]:
        craft, revision = path.split(f"/{REVISIONS_DIR}/")
        records = f"{craft}/deleted-blobs/"
        record = records + (revision.rstrip("/") or "craft")
        previous = self._historical_blobs(head, record)
        recorded = previous if revision else self._historical_blobs(head, records)
        removed = self._historical_blobs(head, path) | self._recorded_ids(head, recorded)
        if not previous:
            with stored_data():
                if revision:
                    if settled:
                        self._verify_legacy_revision(head, path, revision.rstrip("/"))
                else:
                    self._verify_legacy_craft(head, craft, records, settled=settled)
        if not removed:
            raise UnavailableError("missing history or blob record for the requested deletion")
        return record, removed

    def _historical_blobs(self, head: str, path: str) -> set[str]:
        objects = self.run("rev-list", "--full-history", "--objects", "--no-object-names", head, "--", path)
        if not objects:
            return set()
        typed = self.run("cat-file", "--batch-check=%(objectname) %(objecttype)", data=(objects + "\n").encode())
        return {line.split()[0] for line in typed.splitlines() if line.endswith(" blob")}

    def _recorded_ids(self, head: str, records: set[str]) -> set[str]:
        removed: set[str] = set()
        for blob in records:
            lines = self.run("cat-file", "blob", blob).splitlines()
            if not lines or any(not re.fullmatch(rf"[0-9a-f]{{{len(head)}}}", line) for line in lines):
                raise UnavailableError("invalid deletion blob record")
            removed.update(lines)
        return removed

    def _verify_legacy_craft(self, head: str, craft: str, records: str, *, settled: bool) -> None:
        revisions: set[str] = set()
        for blob in self._historical_blobs(head, f"{craft}/{CRAFT_INDEX_FILENAME}"):
            index = load(self._output("cat-file", "blob", blob), CRAFT_INDEX_FILENAME)
            entries = index.get("revisions", {})
            if not isinstance(entries, dict):
                raise UnavailableError("invalid historical revision inventory")
            for digest, entry in entries.items():
                if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest) or not isinstance(entry, dict):
                    raise UnavailableError("invalid historical revision inventory")
                if settled or "deleted" in entry:
                    revisions.add(digest.removeprefix("sha256:"))
        if settled and not revisions:
            raise UnavailableError("no surviving index identifies the deleted revisions")
        for revision in revisions:
            if not self._historical_blobs(head, records + revision):
                self._verify_legacy_revision(head, f"{craft}/{REVISIONS_DIR}/{revision}/", revision)

    def _verify_legacy_revision(self, head: str, path: str, revision: str) -> None:
        """Recover the published manifest and every declared payload from surviving Git objects."""
        manifests = self._historical_blobs(head, path + CRAFT_MANIFEST_FILENAME)
        for blob in manifests:
            raw = self._output("cat-file", "blob", blob)
            if hashlib.sha256(raw).hexdigest() == revision:
                manifest = inspect_manifest(File(CRAFT_MANIFEST_FILENAME, raw), "sha256:" + revision)
                break
        else:
            raise UnavailableError("missing historical manifest for the deleted revision")
        required = {entry.sha256 for entry in manifest.files.values()}
        for blob in self._historical_blobs(head, path):
            required.discard(hashlib.sha256(self._output("cat-file", "blob", blob)).hexdigest())
            if not required:
                return
        raise UnavailableError("missing historical payload for the deleted revision")

    def _require_single_ref(self, ref: str, head: str, *, before_push: bool = False) -> None:
        refs = self.refs().splitlines()
        if len(refs) != 1 or not refs[0].endswith(f"\t{ref}"):
            error = UnavailableError if before_push else PermissionDeniedError
            raise error(
                "history purge requires only the expected default branch",
                backend=detail(GitHubReason.HISTORY_REFS_CHANGED),
            )
        if refs[0] != f"{head}\t{ref}":
            raise RefUpdateRejectedError("default branch changed before the history rewrite")

    def _write_tree(self, head: str, files: dict[str, File | None], purge_path: str) -> str:
        self.run("read-tree", head)
        self.run("rm", "--cached", "-r", "--ignore-unmatch", "--", purge_path)
        entries = []
        for path, file in files.items():
            if file is None:
                entry = "0 " + ("0" * len(head))
            else:
                oid = self.run("hash-object", "-w", "--stdin", data=file.content)
                entry = f"{'100755' if file.executable else '100644'} {oid}"
            entries.append(f"{entry}\t{path}\0")
        self.run("update-index", "-z", "--index-info", data="".join(entries).encode())
        return self.run("write-tree")

    def push(self, ref: str, head: str, replacement: str) -> None:
        """Advance exactly the expected remote ref and verify the observed result."""
        if replacement != head:
            self._require_single_ref(ref, head, before_push=True)
            lease = f"--force-with-lease={ref}:{head}"
            try:
                self.run("push", "--porcelain", lease, "--", self.remote, f"{replacement}:{ref}")
            except (PermissionDeniedError, UnavailableError) as exc:
                observed = self._default_tip(ref)
                if observed == replacement:
                    return
                if observed != head:
                    raise RefUpdateRejectedError("default branch changed during the history push") from exc
                raise
        if self._default_tip(ref) != replacement:
            raise RefUpdateRejectedError("default branch changed before deletion acknowledgement")

    def _default_tip(self, ref: str) -> str:
        advertised = self.run("ls-remote", "--symref", self.remote, "HEAD")
        match = re.fullmatch(r"ref: (refs/heads/[^\t\n]+)\tHEAD\n([0-9a-f]{40}|[0-9a-f]{64})\tHEAD", advertised)
        if match is None:
            raise UnavailableError("Git did not confirm the remote default branch")
        if match[1] != ref:
            raise RefUpdateRejectedError("the remote default branch changed")
        return match[2]


def require_git(git: str, environment: dict[str, str]) -> None:
    """Require the Git version that `git filter-repo --sensitive-data-removal` supports."""
    try:
        output = subprocess.run(  # noqa: S603  Trusted executable and argument vector.
            [git, "--version"], env=environment, capture_output=True, timeout=30, check=False
        ).stdout.decode("utf-8", errors="replace")
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise UnavailableError("Git did not report its version") from exc
    found = re.search(r"(\d+)\.(\d+)", output)
    if found is None or (int(found[1]), int(found[2])) < MINIMUM_GIT:
        raise UnavailableError("Git 2.36 or later is required to delete from a GitHub store")


def publish_deletion(  # noqa: PLR0913
    snapshot: Snapshot,
    files: dict[str, File | None],
    path: str,
    message: str,
    *,
    remote: str,
    email: str,
    environment: dict[str, str],
    verify: Callable[[], None],
) -> None:
    """Publish the deletion and its history rewrite with one conditional branch update."""
    git = shutil.which("git", path=environment.get("PATH", os.defpath))
    if git is None:
        raise UnavailableError("Git is required to delete from a GitHub store")
    require_git(git, environment)
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", snapshot.head):
        raise UnavailableError("GitHub did not return a valid branch tip for deletion")
    ref = f"refs/heads/{snapshot.branch}"
    author = snapshot.actor.split("/", 1)[1]
    identity = {"NAME": author, "EMAIL": email}
    environment = environment | {
        f"GIT_{role}_{key}": value for role in ("AUTHOR", "COMMITTER") for key, value in identity.items()
    }
    with TemporaryDirectory(prefix="csp-history-purge-") as directory:
        history = GitHistory(git, Path(directory), remote, environment)
        replacement = history.prepare(ref, snapshot.head, path, files, message)
        verify()
        history.push(ref, snapshot.head, replacement)
