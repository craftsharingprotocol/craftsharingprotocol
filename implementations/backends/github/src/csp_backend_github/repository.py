"""One-commit reads and atomic, non-fast-forward-protected Git Data writes."""

import base64
import hashlib
import json
import re
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from functools import cached_property
from typing import cast
from urllib.parse import quote

from csp_sdk.backend.model_errors import confirmed_rejection, stored_data
from csp_sdk.errors import (
    CspErrorCode,
    ErrorReason,
    InvalidStoredDataError,
    NotFoundError,
    OperationError,
    PermissionDeniedError,
    Resource,
    ResourceKind,
    UnauthenticatedError,
    UnavailableError,
)
from csp_sdk.model.catalog import CRAFT_CATALOG_FILENAME
from csp_sdk.model.errors import InvalidDataError, about
from csp_sdk.model.identity import StoreUri, UserUri, craft_id
from csp_sdk.model.index import CRAFT_INDEX_FILENAME
from csp_sdk.model.revision import File, file_resource
from csp_sdk.model.store import CRAFTS_DIR, REVISIONS_DIR, ROOT, STORE_METADATA_FILENAME
from csp_sdk.toolbox.cache import ByteCache, CacheMissError
from csp_sdk.toolbox.file_store import INDEX_PATH_PARTS, PrefixIndex

from csp_backend_github.addressing import GitHubAddressing
from csp_backend_github.api import GitHubApi, RefUpdateRejectedError
from csp_backend_github.cache import repository_cache_key
from csp_backend_github.errors import GitHubReason, detail, forbidden_reason
from csp_backend_github.filesystem_snapshots import FilesystemSnapshots

READ_PERMISSIONS = frozenset({"READ", "TRIAGE", "WRITE", "MAINTAIN", "ADMIN"})
REPOSITORY_FIELDS = (
    "nameWithOwner visibility viewerPermission defaultBranchRef { name target { ... on Commit { oid tree { oid } } } }"
)
SNAPSHOT_QUERY = (
    "query($owner:String!, $name:String!) { viewer { login } "
    "repository(owner:$owner, name:$name) { isEmpty " + REPOSITORY_FIELDS + " } }"
)
COMMIT_MUTATION = (
    "mutation($input:CreateCommitOnBranchInput!) { createCommitOnBranch(input:$input) { "
    "commit { oid parents(first:1) { nodes { oid } } } ref { target { oid } } } }"
)
INLINE_BATCH_BYTES = 8 * 1024 * 1024
INLINE_BATCH_COUNT = 64
INLINE_COMMIT_BYTES = 2 * 1024 * 1024
GIT_TREE_MODE = 0o040000
FILE_FIELDS = "path type mode oid size object { ... on Blob { oid byteSize isBinary isTruncated text } }"
REGULAR_FILE_MODE = 0o100644
SHA256_HEX_LENGTH = 64


def is_index_path(path: str) -> bool:
    """Match an authoritative Craft index directly under the crafts directory."""
    return (
        path.startswith(ROOT + CRAFTS_DIR + "/")
        and path.endswith("/" + CRAFT_INDEX_FILENAME)
        and len(path.split("/")) == INDEX_PATH_PARTS
    )


@dataclass(frozen=True)
class Snapshot:
    """Repository state and access metadata resolved at one commit."""

    store: StoreUri
    repository: str
    branch: str
    head: str
    tree: str
    entries: dict[str, dict]
    actor: str
    visibility: str
    writable: bool
    metadata: bytes
    contents: dict[str, bytes] = field(default_factory=dict)
    catalog_binding: str | None = None

    @cached_property
    def paths(self) -> PrefixIndex:
        """Index the immutable tree once for all readers of this snapshot."""
        return PrefixIndex(
            {path: "directory" if entry["type"] == "tree" else "file" for path, entry in self.entries.items()}
        )


@dataclass(frozen=True)
class FileSnapshot:
    """An authorized commit and only the explicitly requested file bytes."""

    store: StoreUri
    repository: str
    branch: str
    head: str
    tree: str
    actor: str
    visibility: str
    writable: bool
    files: dict[str, File]

    owner_kind: str = ""


READ_FRESHNESS_SECONDS = 60


class EmptyRepositoryError(InvalidStoredDataError):
    """GitHub confirmed that the repository has no commits."""


class Repository:
    """Read bounded regular files and commit conditional changes to a registered host."""

    def __init__(
        self,
        api: GitHubApi,
        addressing: GitHubAddressing,
        cache: ByteCache | None = None,
        *,
        snapshots: FilesystemSnapshots | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if len(addressing.hosts) != 1:
            raise ValueError("a repository requires exactly one configured GitHub host")
        self.addressing = addressing
        self.api, self.host, self.cache = api, next(iter(addressing.hosts)), cache
        self.snapshots = snapshots
        self._file_reads: ContextVar[dict[str, FileSnapshot] | None] = ContextVar("github_file_reads", default=None)
        self._recent_reads: ContextVar[bool] = ContextVar("github_recent_reads", default=False)
        self._clock = clock

    def _now(self) -> float:
        return self._clock() if self._clock is not None else time.time()

    @contextmanager
    def recent_reads(self) -> Iterator[None]:
        """Let a listing continuation reuse a freshness check this credential made in the last 60 seconds."""
        token = self._recent_reads.set(True)
        try:
            yield
        finally:
            self._recent_reads.reset(token)

    def whoami(self, _store_uri_prefix: str) -> UserUri:
        """Resolve the login of the credential used for this host."""
        with self.api.read_scope():
            login = self.api.request("user").get("login")
            if not isinstance(login, str) or not login:
                raise UnavailableError("GitHub did not return an authenticated login")
            return UserUri(f"{self.host}/{login}")

    def _freshness_key(self, repo: str) -> str | None:
        credential = self.api.credential_key()
        if self.cache is None or credential is None:
            return None
        return repository_cache_key(self.host, repo, "freshness", credential)

    def _recent_freshness(self, key: str) -> tuple[str, str, str, str, str, bool] | None:
        try:
            record = json.loads(cast("ByteCache", self.cache).get(key) or b"null")
            at, state = record["at"], record["state"]
            kinds = (str, str, str, str, str, bool)
            if (
                type(at) not in (int, float)
                or not 0 <= self._now() - at <= READ_FRESHNESS_SECONDS
                or not isinstance(state, list)
                or len(state) != len(kinds)
                or any(type(value) is not kind for value, kind in zip(state, kinds, strict=True))
            ):
                return None
            return cast("tuple[str, str, str, str, str, bool]", tuple(state))
        except (ValueError, KeyError, TypeError):
            return None

    def forget_freshness(self, repo: str) -> None:
        """Discard this credential's recent freshness check after a write to the repository."""
        if (key := self._freshness_key(repo)) is not None:
            cast("ByteCache", self.cache).delete(key)

    @contextmanager
    def file_scope(self) -> Iterator[None]:
        """Share one authorized commit and requested files within a read frame."""
        if self._file_reads.get() is not None:
            yield
            return
        token = self._file_reads.set({})
        try:
            yield
        finally:
            self._file_reads.reset(token)

    def canonical(self, store: StoreUri) -> StoreUri:
        """Validate a store's host and return its canonical lowercase location."""
        return self.addressing.parse(store).uri()

    def check_store_uri(self, store: StoreUri) -> None:
        """Require an address within this backend registration."""
        self.canonical(store)

    def _tree_entries(self, repo: str, tree: str, *, cached_only: bool = False) -> dict[str, dict]:
        key = repository_cache_key(self.host, repo, "tree", tree)
        cached = self.cache.get(key) if self.cache is not None else None
        if cached is not None:
            try:
                entries = json.loads(cached)
            except (ValueError, UnicodeError) as exc:
                raise InvalidStoredDataError("Git tree cache is invalid") from exc
            if not isinstance(entries, dict) or any(
                not isinstance(path, str) or not isinstance(entry, dict) or entry.get("path") != path
                for path, entry in entries.items()
            ):
                raise InvalidStoredDataError("Git tree cache is invalid")
            return entries
        if cached_only:
            raise CacheMissError
        listing = self._read_object(f"{repo}/git/trees/{tree}?recursive=1")
        if listing.get("truncated"):
            raise InvalidStoredDataError("repository tree is truncated; refusing an incomplete catalog")
        entries = {entry["path"]: entry for entry in listing["tree"]}
        if self.cache is not None:
            self.cache.put(key, json.dumps(entries).encode("utf-8"))
        return entries

    def _query_repository(self, query: str, variables: dict, *, established: bool = False) -> dict:
        try:
            return self.api.request("graphql", "POST", {"query": query, "variables": variables})
        except OperationError as exc:
            if not established and exc.code in {"PermissionDenied", "NotFound"}:
                raise NotFoundError("repository is unavailable", resource=Resource(kind=ResourceKind.STORE)) from exc
            if exc.code == "NotFound" and exc.resource is None:
                exc.details.resource = Resource(kind=ResourceKind.STORE)
            raise

    def _freshness(self, repo: str, location: str) -> tuple[str, str, str, str, str, bool]:
        reads = self._file_reads.get()
        if reads is not None and (retained := reads.get(repo)) is not None:
            return retained.branch, retained.head, retained.tree, retained.actor, retained.visibility, retained.writable
        key = self._freshness_key(repo)
        if key is not None and self._recent_reads.get() and (recent := self._recent_freshness(key)) is not None:
            return recent
        owner, name = location.split("/")
        response = self._query_repository(SNAPSHOT_QUERY, {"owner": owner, "name": name})
        state = self._parse_freshness(response, location)
        self._remember_freshness(repo, state)
        return state

    def _remember_freshness(self, repo: str, state: tuple[str, str, str, str, str, bool]) -> None:
        """Record a completed check so a listing continuation can reuse it under the read freshness rule."""
        if (key := self._freshness_key(repo)) is not None:
            cast("ByteCache", self.cache).put(key, json.dumps({"at": self._now(), "state": list(state)}).encode())

    def _parse_freshness(self, response: dict, location: str) -> tuple[str, str, str, str, str, bool]:
        if not isinstance(response, dict):
            raise InvalidStoredDataError("GitHub returned invalid snapshot state")
        self._check_query_errors(response)
        data = response.get("data")
        if not isinstance(data, dict) or not isinstance(data.get("viewer"), dict) or "repository" not in data:
            raise InvalidStoredDataError("GitHub returned incomplete snapshot state")
        info = data.get("repository")
        if info is None:
            raise NotFoundError("repository is unavailable", resource=Resource(kind=ResourceKind.STORE))
        if (
            not isinstance(info, dict)
            or not isinstance(info.get("nameWithOwner"), str)
            or info["nameWithOwner"].lower() != location
        ):
            raise InvalidStoredDataError("host redirected to a different repository")
        visibility = info.get("visibility")
        permission = info.get("viewerPermission")
        ref = info.get("defaultBranchRef")
        if (
            ref is None
            and info.get("isEmpty") is True
            and isinstance(permission, str)
            and permission in READ_PERMISSIONS
        ):
            raise EmptyRepositoryError("repository has no commits")
        if not isinstance(ref, dict) or not isinstance(ref.get("target"), dict):
            raise InvalidStoredDataError("GitHub returned incomplete snapshot state")
        target = ref["target"]
        tree = target.get("tree")
        actor = data["viewer"].get("login")
        if (
            not isinstance(visibility, str)
            or visibility not in {"PUBLIC", "INTERNAL", "PRIVATE"}
            or not isinstance(permission, str)
            or permission not in READ_PERMISSIONS
            or not isinstance(actor, str)
            or not actor
            or not isinstance(ref.get("name"), str)
            or not ref["name"]
            or not isinstance(target.get("oid"), str)
            or re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", target["oid"]) is None
            or not isinstance(tree, dict)
            or not isinstance(tree.get("oid"), str)
            or re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", tree["oid"]) is None
        ):
            raise InvalidStoredDataError("GitHub returned incomplete snapshot state")
        return (
            ref["name"],
            target["oid"],
            tree["oid"],
            self.host + "/" + actor,
            visibility.lower(),
            permission in {"WRITE", "MAINTAIN", "ADMIN"},
        )

    @staticmethod
    def _check_query_errors(response: dict, *, established: bool = False) -> None:
        if errors := response.get("errors"):
            typed = isinstance(errors, list) and all(isinstance(error, dict) for error in errors)
            data = response.get("data")
            repository = data.get("repository") if isinstance(data, dict) else None
            hidden = not established and not (
                isinstance(repository, dict) and repository.get("viewerPermission") in READ_PERMISSIONS
            )
            if typed and all(error.get("type") == "NOT_FOUND" for error in errors):
                raise NotFoundError("repository is unavailable", resource=Resource(kind=ResourceKind.STORE))
            if typed and any(error.get("type") == "RATE_LIMITED" for error in errors):
                raise UnavailableError("GitHub snapshot query failed", backend=detail(GitHubReason.RATE_LIMITED))
            if typed and any(error.get("type") == "INSUFFICIENT_SCOPES" for error in errors):
                if hidden:
                    raise NotFoundError("repository is unavailable", resource=Resource(kind=ResourceKind.STORE))
                raise PermissionDeniedError(
                    "GitHub snapshot query failed", backend=detail(GitHubReason.INSUFFICIENT_SCOPE)
                )
            if typed and (refusals := [error for error in errors if error.get("type") == "FORBIDDEN"]):
                reason = forbidden_reason(" ".join(str(error.get("message", "")) for error in refusals))
                if reason == GitHubReason.RATE_LIMITED:
                    raise UnavailableError("GitHub snapshot query failed", backend=detail(reason))
                if hidden:
                    raise NotFoundError("repository is unavailable", resource=Resource(kind=ResourceKind.STORE))
                raise PermissionDeniedError(
                    "GitHub snapshot query failed", backend=detail(reason) if reason is not None else None
                )
            raise UnavailableError("GitHub snapshot query failed", backend=detail(GitHubReason.INVALID_RESPONSE))

    def snapshot(self, store: StoreUri) -> Snapshot:
        """Resolve a complete Git tree and current host access metadata."""
        return self.publication_snapshot(self.fresh_snapshot(store))

    def fresh_snapshot(self, store: StoreUri) -> Snapshot:
        """Resolve current identity, access and commit without inventorying files."""
        store = self.canonical(store)
        location = self.addressing.parse(store).repository
        repo = "repos/" + location
        branch, head, tree, actor, visibility, writable = self._freshness(repo, location)
        reads = self._file_reads.get()
        if reads is not None and repo not in reads:
            reads[repo] = FileSnapshot(store, repo, branch, head, tree, actor, visibility, writable, {})
        return Snapshot(
            store,
            repo,
            branch,
            head,
            tree,
            {},
            actor,
            visibility,
            writable,
            b"",
        )

    def publication_snapshot(self, snapshot: Snapshot, *, identity: str | None = None) -> Snapshot:
        """Inventory the affected Craft or the complete namespace at the selected commit."""
        if identity is None:
            entries = self._tree_entries(snapshot.repository, snapshot.tree)
        else:
            prefix = f"{ROOT}{CRAFTS_DIR}/{craft_id(identity)}/"
            directory = snapshot.entries.get(prefix)
            if directory is None or directory.get("type") != "tree" or directory.get("mode") != "040000":
                raise InvalidStoredDataError("Craft directory must be a Git tree")
            entries = {path: entry for path, entry in snapshot.entries.items() if path != prefix}
            try:
                root = self._tree_entries(snapshot.repository, snapshot.tree, cached_only=True)
            except CacheMissError:
                for path, entry in self._tree_entries(snapshot.repository, directory["sha"]).items():
                    entries[prefix + path] = {**entry, "path": prefix + path}
            else:
                entries.update({path: entry for path, entry in root.items() if path.startswith(prefix)})
        return replace(snapshot, entries=entries)

    def prefetch(self, snapshot: Snapshot, paths: Sequence[str]) -> None:
        """Batch bounded UTF-8 blobs by immutable ID, retaining normal reads for binary files."""
        pending, size = [], 0
        for path in paths:
            entry = snapshot.entries.get(path)
            if path in snapshot.contents or entry is None:
                continue
            if (
                entry.get("type") != "blob"
                or entry.get("mode") not in {"100644", "100755"}
                or type(entry.get("size")) is not int
                or not 0 <= entry["size"] <= INLINE_BATCH_BYTES
            ):
                continue
            raw = (
                self.cache.get(repository_cache_key(self.host, snapshot.repository, "blob", entry["sha"]))
                if self.cache
                else None
            )
            if raw is None and self.snapshots is not None:
                raw = self.snapshots.read_file(
                    (self.host, snapshot.repository, snapshot.tree),
                    path,
                    entry["sha"],
                    executable=entry["mode"] == "100755",
                )
            if raw is not None:
                self._check_blob(raw, path, entry)
                snapshot.contents[path] = raw
                continue
            if pending and (len(pending) == INLINE_BATCH_COUNT or size + entry["size"] > INLINE_BATCH_BYTES):
                self._prefetch_batch(snapshot, pending)
                pending, size = [], 0
            pending.append(path)
            size += entry["size"]
        if pending:
            self._prefetch_batch(snapshot, pending)

    def _prefetch_batch(self, snapshot: Snapshot, paths: list[str]) -> None:
        owner, name = snapshot.repository.removeprefix("repos/").split("/")
        fields = " ".join(
            f"f{i}:object(oid:{json.dumps(snapshot.entries[path]['sha'])}) {{ __typename "
            "... on Blob { oid text isBinary isTruncated byteSize } }"
            for i, path in enumerate(paths)
        )
        response = self.api.request(
            "graphql",
            "POST",
            {
                "query": "query($owner:String!,$name:String!) { repository(owner:$owner,name:$name) { "
                "nameWithOwner " + fields + " } }",
                "variables": {"owner": owner, "name": name},
            },
        )
        self._check_query_errors(response, established=True)
        data = response.get("data")
        info = data.get("repository") if isinstance(data, dict) else None
        if (
            not isinstance(info, dict)
            or not isinstance(info.get("nameWithOwner"), str)
            or info["nameWithOwner"].lower() != f"{owner}/{name}"
        ):
            raise InvalidStoredDataError("GitHub returned invalid publication blobs")
        for i, path in enumerate(paths):
            entry, obj = snapshot.entries[path], info.get(f"f{i}")
            if (
                not isinstance(obj, dict)
                or obj.get("__typename") != "Blob"
                or obj.get("oid") != entry["sha"]
                or type(obj.get("byteSize")) is not int
                or obj["byteSize"] != entry["size"]
                or type(obj.get("isBinary")) is not bool
                or type(obj.get("isTruncated")) is not bool
            ):
                raise InvalidStoredDataError("GitHub returned incomplete publication blobs")
            if obj["isBinary"] or obj["isTruncated"]:
                continue
            _, raw = self._lifecycle_entry(
                {"mode": int(entry["mode"], 8), "oid": entry["sha"], "size": entry["size"], "object": obj},
                path,
                content=True,
            )
            if raw is not None:
                snapshot.contents[path] = raw
                if self.snapshots is not None:
                    self.snapshots.write_file(
                        (self.host, snapshot.repository, snapshot.tree),
                        entry["sha"],
                        File(path, raw, entry["mode"] == "100755"),
                    )
                if self.cache is not None:
                    self.cache.put(repository_cache_key(self.host, snapshot.repository, "blob", entry["sha"]), raw)

    @staticmethod
    def _lifecycle_paths(identity: str | None) -> dict[str, bool]:
        paths = {ROOT + STORE_METADATA_FILENAME: True}
        if identity is not None:
            prefix = f"{ROOT}{CRAFTS_DIR}/{craft_id(identity)}/"
            paths.update({prefix + CRAFT_INDEX_FILENAME: True, ROOT + CRAFT_CATALOG_FILENAME: True, prefix: False})
        else:
            paths[ROOT + CRAFT_CATALOG_FILENAME] = True
        paths[ROOT + CRAFTS_DIR + "/"] = False
        return paths

    def lifecycle_snapshot(
        self, store: StoreUri, identity: str | None = None, *, snapshot: Snapshot | None = None
    ) -> Snapshot:
        """Read catalog and optional Craft state from one authorized commit."""
        store = self.canonical(store)
        location = self.addressing.parse(store).repository
        owner, name = location.split("/")
        paths = self._lifecycle_paths(identity)
        fields = " ".join(
            f"f{i}:file(path:{json.dumps(path.rstrip('/'))}) {{ mode oid size object {{ __typename "
            + ("... on Blob { text isTruncated byteSize } " if content else "")
            + (
                "... on Tree { entries { name mode oid size object { __typename "
                "... on Tree { entries { name mode oid size object { __typename } } } } } } "
                if path == ROOT + CRAFTS_DIR + "/"
                else ""
            )
            + "} }"
            for i, (path, content) in enumerate(paths.items())
        )
        query = SNAPSHOT_QUERY.replace("oid tree { oid }", "oid message tree { oid } " + fields)
        variables = {"owner": owner, "name": name}
        if snapshot is None:
            response = self._query_repository(query, variables)
            state = self._parse_freshness(self._lifecycle_response(response, len(paths)), location)
            self._remember_freshness("repos/" + location, state)
            branch, head, tree, actor, visibility, writable = state
            target = response["data"]["repository"]["defaultBranchRef"]["target"]
        else:
            target = self._pinned_lifecycle(snapshot, fields, len(paths))
            branch, head, tree = snapshot.branch, snapshot.head, snapshot.tree
            actor, visibility, writable = snapshot.actor, snapshot.visibility, snapshot.writable
        entries, contents = {}, {}
        for i, (path, content) in enumerate(paths.items()):
            if f"f{i}" not in target:
                raise InvalidStoredDataError("GitHub returned incomplete lifecycle files")
            item = target[f"f{i}"]
            if item is None:
                continue
            entry, raw = self._lifecycle_entry(item, path, content=content)
            entries[path] = entry
            if raw is not None:
                contents[path] = raw
        for path, entry in self._catalog_sources(target[f"f{len(paths) - 1}"]).items():
            if any(entries.get(path, entry)[key] != entry[key] for key in ("sha", "mode", "size", "type")):
                raise InvalidStoredDataError("GitHub returned inconsistent index inventory")
            entries[path] = entry
        message = target.get("message")
        if not isinstance(message, str):
            raise InvalidStoredDataError("GitHub returned incomplete commit metadata")
        bindings = re.findall(r"^CSP-Catalog-v1: ([0-9a-f]{64})$", message, re.MULTILINE)
        return Snapshot(
            store,
            "repos/" + location,
            branch,
            head,
            tree,
            entries,
            actor,
            visibility,
            writable,
            b"",
            contents,
            bindings[0] if len(bindings) == 1 else None,
        )

    def _pinned_lifecycle(self, snapshot: Snapshot, fields: str, count: int) -> dict:
        location = self.addressing.parse(snapshot.store).repository
        owner, name = location.split("/")
        query = (
            "query($owner:String!, $name:String!, $commit:GitObjectID!) { "
            "repository(owner:$owner,name:$name) { nameWithOwner object(oid:$commit) { ... on Commit { "
            "oid message tree { oid } " + fields + " } } } }"
        )
        response = self._query_repository(
            query, {"owner": owner, "name": name, "commit": snapshot.head}, established=True
        )
        self._check_query_errors(self._lifecycle_response(response, count, pinned=True), established=True)
        data = response.get("data")
        info = data.get("repository") if isinstance(data, dict) else None
        if isinstance(data, dict) and "repository" in data and info is None:
            raise NotFoundError("repository is unavailable", resource=Resource(kind=ResourceKind.STORE))
        target = info.get("object") if isinstance(info, dict) else None
        if (
            not isinstance(info, dict)
            or not isinstance(info.get("nameWithOwner"), str)
            or info["nameWithOwner"].lower() != location
            or not isinstance(target, dict)
            or target.get("oid") != snapshot.head
            or target.get("tree") != {"oid": snapshot.tree}
        ):
            raise InvalidStoredDataError("GitHub returned a different catalog commit")
        return target

    def _catalog_sources(self, sources: dict | None) -> dict[str, dict]:
        entries: dict[str, dict] = {}
        if sources is not None:
            directories = sources["object"].get("entries")
            if sources["mode"] != GIT_TREE_MODE or not isinstance(directories, list):
                raise InvalidStoredDataError("GitHub returned incomplete Craft index inventory")
            for directory in directories:
                if not isinstance(directory, dict) or not isinstance(directory.get("name"), str):
                    raise InvalidStoredDataError("GitHub returned an invalid Craft directory")
                identity = craft_id(directory["name"])
                obj = directory.get("object")
                children = obj.get("entries") if isinstance(obj, dict) else None
                if (
                    directory.get("mode") != GIT_TREE_MODE
                    or not isinstance(children, list)
                    or any(not isinstance(child, dict) for child in children)
                ):
                    raise InvalidStoredDataError("Craft directory must be a Git tree")
                matches = [child for child in children if child.get("name") == CRAFT_INDEX_FILENAME]
                if len(matches) != 1:
                    raise InvalidDataError(
                        f"{ROOT}{CRAFTS_DIR}/{identity}/", "Craft directory lacks its authoritative index"
                    )
                path = f"{ROOT}{CRAFTS_DIR}/{identity}/{CRAFT_INDEX_FILENAME}"
                if path in entries:
                    raise InvalidStoredDataError("GitHub returned duplicate Craft directories")
                entries[path], _ = self._lifecycle_entry(matches[0], path, content=False)
        return entries

    @staticmethod
    def catalog_fingerprint(snapshot: Snapshot, raw: bytes, files: dict[str, File | None] | None = None) -> str:
        """Bind catalog bytes to every authoritative index blob at one Git state."""
        sources = {
            path: {"sha": entry["sha"], "mode": entry["mode"]}
            for path, entry in snapshot.entries.items()
            if is_index_path(path)
        }
        for path, file in (files or {}).items():
            if is_index_path(path):
                if file is None:
                    sources.pop(path, None)
                else:
                    algorithm = "sha1" if re.fullmatch(r"[0-9a-f]{40}", snapshot.head) else "sha256"
                    oid = hashlib.new(
                        algorithm, f"blob {len(file.content)}\0".encode() + file.content, usedforsecurity=False
                    ).hexdigest()
                    sources[path] = {"sha": oid, "mode": "100755" if file.executable else "100644"}
        content = json.dumps({"indices": sources, "catalog": hashlib.sha256(raw).hexdigest()}, sort_keys=True).encode()
        return hashlib.sha256(content).hexdigest()

    def _commit_message(self, snapshot: Snapshot, files: dict[str, File | None]) -> dict[str, str]:
        message = {"headline": "Publish CSP state"}
        catalog = files.get(ROOT + CRAFT_CATALOG_FILENAME)
        if catalog is not None:
            message["body"] = "CSP-Catalog-v1: " + self.catalog_fingerprint(snapshot, catalog.content, files)
        return message

    @staticmethod
    def _lifecycle_response(response: dict, count: int, *, pinned: bool = False) -> dict:
        prefix = ["repository", "object"] if pinned else ["repository", "defaultBranchRef", "target"]
        try:
            target = response["data"]
            for part in prefix:
                target = target[part]
        except (KeyError, TypeError):
            return response
        errors = response.get("errors", [])
        if not isinstance(target, dict) or not isinstance(errors, list):
            return response
        missing = [[*prefix, f"f{i}"] for i in range(count) if f"f{i}" in target and target[f"f{i}"] is None]
        return {
            **response,
            "errors": [
                error
                for error in errors
                if not (isinstance(error, dict) and error.get("type") == "NOT_FOUND" and error.get("path") in missing)
            ],
        }

    @staticmethod
    def _lifecycle_entry(item: dict, path: str, *, content: bool) -> tuple[dict, bytes | None]:
        if not isinstance(item, dict) or not isinstance(item.get("object"), dict):
            raise InvalidStoredDataError("GitHub returned an invalid lifecycle file")
        mode, oid, size, obj = item.get("mode"), item.get("oid"), item.get("size"), item["object"]
        if (
            type(mode) is not int
            or not isinstance(oid, str)
            or re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", oid) is None
            or type(size) is not int
            or size < 0
            or obj.get("__typename") not in {"Blob", "Tree"}
        ):
            raise InvalidStoredDataError("GitHub returned an invalid lifecycle file")
        entry = {"path": path, "mode": f"{mode:06o}", "sha": oid, "size": size, "type": obj["__typename"].lower()}
        if not content or (path == ROOT + CRAFT_CATALOG_FILENAME and obj.get("isTruncated") is True):
            return entry, None
        text = obj.get("text")
        if path == ROOT + CRAFT_CATALOG_FILENAME and (
            obj.get("__typename") != "Blob" or obj.get("isTruncated") is True or not isinstance(text, str)
        ):
            return entry, None
        if (
            obj.get("__typename") != "Blob"
            or not isinstance(text, str)
            or obj.get("isTruncated") is not False
            or type(obj.get("byteSize")) is not int
            or obj["byteSize"] != size
        ):
            raise InvalidStoredDataError("lifecycle metadata must be complete regular UTF-8 files")
        try:
            raw = text.encode("utf-8")
        except UnicodeError as exc:
            raise InvalidStoredDataError("lifecycle file is not UTF-8") from exc
        algorithm = "sha1" if re.fullmatch(r"[0-9a-f]{40}", oid) else "sha256"
        actual = hashlib.new(algorithm, f"blob {len(raw)}\0".encode() + raw, usedforsecurity=False).hexdigest()
        if len(raw) != size or actual != oid:
            raise InvalidStoredDataError("lifecycle file bytes differ from the Git blob")
        return entry, raw

    @staticmethod
    def file_entry(snapshot: Snapshot, path: str, maximum: int, expected_size: int | None = None) -> dict:
        """Return one regular blob's snapshot metadata within the size bounds."""
        entry = snapshot.entries.get(path)
        if entry is None:
            raise InvalidStoredDataError(f"required store file missing: {path}")
        size = entry.get("size")
        if (
            entry.get("type") != "blob"
            or entry.get("mode") not in {"100644", "100755"}
            or type(size) is not int
            or size < 0
            or size > maximum
            or (expected_size is not None and size != expected_size)
        ):
            raise InvalidDataError(path, "non-regular, oversized, or incorrectly sized file")
        return entry

    def read(
        self,
        snapshot: Snapshot,
        path: str,
        maximum: int,
        expected_size: int | None = None,
        *,
        local: dict[str, bytes] | None = None,
    ) -> File:
        """Read a regular Git blob within the caller's size bounds."""
        entry = self.file_entry(snapshot, path, maximum, expected_size)
        content = (local or {}).get(path)
        if content is None:
            content = snapshot.contents.get(path)
        if content is None:
            content = self._blob(snapshot, path, entry)
        if len(content) != entry["size"]:
            raise InvalidDataError(path, "Git blob size mismatch")
        return File(path, content, entry["mode"] == "100755")

    def local_files(self, snapshot: Snapshot, prefix: str, *, paths: frozenset[str] | None = None) -> dict[str, bytes]:
        """Acquire already-retained revision files at the authorized commit."""
        if self.snapshots is None:
            return {}
        entries = {
            path: entry
            for path in snapshot.paths.entries_for(prefix)
            if (entry := snapshot.entries[path]).get("type") == "blob" and (paths is None or path in paths)
        }
        return self.snapshots.read_files((self.host, snapshot.repository, snapshot.tree), entries)

    def files(
        self, store: StoreUri, paths: dict[str, int], *, snapshot: FileSnapshot | None = None
    ) -> FileSnapshot | None:
        """Read bounded known paths together, resolving current state on the first call."""
        store = self.canonical(store)
        location = self.addressing.parse(store).repository
        repo = "repos/" + location
        current = snapshot is None
        reads = self._file_reads.get()
        if snapshot is None and reads is not None:
            snapshot = reads.get(repo)
        if snapshot is not None:
            paths = {
                path: maximum
                for path, maximum in paths.items()
                if path not in snapshot.files
                or snapshot.files[path].executable
                or len(snapshot.files[path].content) > maximum
            }
            if not paths:
                return snapshot
        query, variables = self._file_query(location, paths, snapshot)
        response = self._query_repository(query, variables, established=snapshot is not None)
        self._check_query_errors(response, established=snapshot is not None)
        snapshot, target = self._file_state(response, store, location, snapshot)
        if any(f"f{i}" not in target for i in range(len(paths))):
            raise InvalidStoredDataError("GitHub omitted requested file state")
        if current and any(target[f"f{i}"] is None for i in range(len(paths))):
            return None
        files = dict(snapshot.files)
        for i, (path, maximum) in enumerate(paths.items()):
            resource = self._file_resource(path)
            try:
                with stored_data(), about(ResourceKind(resource.kind), resource.path):
                    files[path] = self._direct_file(snapshot, target.get(f"f{i}"), path, maximum)
            except OperationError as exc:
                if exc.resource is None:
                    exc.details.resource = resource
                raise
        result = replace(snapshot, files=files)
        if reads is not None:
            reads[repo] = result
        return result

    def _file_query(self, location: str, paths: dict[str, int], snapshot: FileSnapshot | None) -> tuple[str, dict]:
        owner, name = location.split("/")
        variables = {"owner": owner, "name": name}
        declarations = ["$owner:String!", "$name:String!"]
        fields = []
        for i, path in enumerate(paths):
            variables[f"p{i}"] = path
            declarations.append(f"$p{i}:String!")
            fields.append(f"f{i}:file(path:$p{i}) {{ {FILE_FIELDS} }}")
        selected = "oid tree { oid } " + " ".join(fields)
        if snapshot is None:
            state = "defaultBranchRef { name target { ... on Commit { " + selected + " } } }"
        else:
            variables["commit"] = snapshot.head
            declarations.append("$commit:GitObjectID!")
            state = "object(oid:$commit) { ... on Commit { " + selected + " } }"
        query = (
            "query ReadCraftFiles(" + ",".join(declarations) + ") { viewer { login } "
            "repository(owner:$owner,name:$name) { nameWithOwner visibility viewerPermission "
            "owner { __typename } " + state + " } }"
        )
        return query, variables

    def _file_state(
        self, response: dict, store: StoreUri, location: str, snapshot: FileSnapshot | None
    ) -> tuple[FileSnapshot, dict]:
        data = response.get("data")
        if not isinstance(data, dict):
            raise InvalidStoredDataError("GitHub returned incomplete file state")
        info = data.get("repository")
        if info is None:
            raise NotFoundError("repository is unavailable", resource=Resource(kind=ResourceKind.STORE))
        if not isinstance(info, dict):
            raise InvalidStoredDataError("GitHub returned invalid repository state")
        if snapshot is None:
            state = self._parse_freshness(response, location)
            self._remember_freshness("repos/" + location, state)
            branch, head, tree, actor, visibility, writable = state
            return FileSnapshot(
                store,
                "repos/" + location,
                branch,
                head,
                tree,
                actor,
                visibility,
                writable,
                {},
                owner_kind=info.get("owner", {}).get("__typename", ""),
            ), info["defaultBranchRef"]["target"]
        if not isinstance(info.get("nameWithOwner"), str) or info["nameWithOwner"].lower() != location:
            raise InvalidStoredDataError("GitHub returned a different file repository")
        target = info.get("object")
        if (
            not isinstance(target, dict)
            or target.get("oid") != snapshot.head
            or target.get("tree") != {"oid": snapshot.tree}
        ):
            raise InvalidStoredDataError("GitHub returned a different file commit")
        viewer = response["data"].get("viewer")
        if not isinstance(viewer, dict) or not isinstance(viewer.get("login"), str) or not viewer["login"]:
            raise InvalidStoredDataError("GitHub returned incomplete caller state")
        if viewer["login"] != snapshot.actor.removeprefix(self.host + "/"):
            raise UnauthenticatedError(
                "authenticated caller changed during fetch", reason=ErrorReason.AUTHENTICATION_CHANGED
            )
        if str(info.get("visibility", "")).lower() != snapshot.visibility:
            raise PermissionDeniedError("repository access changed during fetch")
        return snapshot, target

    @staticmethod
    def _file_resource(path: str) -> Resource:
        if path == ROOT + STORE_METADATA_FILENAME:
            return Resource(kind=ResourceKind.STORE)
        match path.removeprefix(ROOT).split("/"):
            case [category, _, name] if category == CRAFTS_DIR and name == CRAFT_INDEX_FILENAME:
                return Resource(kind=ResourceKind.CRAFT_INDEX)
            case [category, _, folder, _, *relative] if category == CRAFTS_DIR and folder == REVISIONS_DIR and relative:
                return file_resource("/".join(relative))
        return Resource(kind=ResourceKind.FILE)

    def _direct_file(self, snapshot: FileSnapshot, value: object, path: str, maximum: int) -> File:
        if value is None:
            raise InvalidDataError(path, "required store file missing")
        if (
            not isinstance(value, dict)
            or value.get("path") != path
            or value.get("type") != "blob"
            or type(value.get("mode")) is not int
            or value["mode"] != REGULAR_FILE_MODE
            or type(value.get("size")) is not int
            or not 0 <= value["size"] <= maximum
            or not isinstance(value.get("oid"), str)
            or re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", value["oid"]) is None
        ):
            raise InvalidDataError(path, "non-regular, oversized, or incorrectly addressed file")
        entry = {"sha": value["oid"], "mode": "100644", "size": value["size"]}
        content = self._text_blob(value.get("object"), path, entry)
        if content is None:
            content = self._blob(snapshot, path, entry)
        else:
            if self.snapshots is not None:
                self.snapshots.write_file(
                    (self.host, snapshot.repository, snapshot.tree), entry["sha"], File(path, content)
                )
            if self.cache is not None:
                self.cache.put(repository_cache_key(self.host, snapshot.repository, "blob", entry["sha"]), content)
        return File(path, content)

    @staticmethod
    def _text_blob(blob: object, path: str, entry: dict) -> bytes | None:
        if (
            not isinstance(blob, dict)
            or blob.get("oid") != entry["sha"]
            or type(blob.get("byteSize")) is not int
            or blob["byteSize"] != entry["size"]
            or "isBinary" not in blob
            or (blob.get("isBinary") is not None and type(blob["isBinary"]) is not bool)
            or type(blob.get("isTruncated")) is not bool
        ):
            raise InvalidDataError(path, "invalid Git blob")
        if blob.get("isBinary") is None or blob["isBinary"] or blob["isTruncated"]:
            return None
        if not isinstance(blob.get("text"), str):
            raise InvalidDataError(path, "missing Git text")
        try:
            content = blob["text"].encode("utf-8")
        except UnicodeError as exc:
            raise InvalidDataError(path, "invalid Git text") from exc
        Repository._check_blob(content, path, entry)
        return content

    @staticmethod
    def _check_blob(content: bytes, path: str, entry: dict) -> None:
        algorithm = "sha256" if len(entry["sha"]) == SHA256_HEX_LENGTH else "sha1"
        calculated = hashlib.new(
            algorithm, f"blob {len(content)}\0".encode() + content, usedforsecurity=False
        ).hexdigest()
        if len(content) != entry["size"] or calculated != entry["sha"]:
            raise InvalidDataError(path, "Git blob hash mismatch")

    def _blob(self, snapshot: Snapshot | FileSnapshot, path: str, entry: dict) -> bytes:
        blob_key = repository_cache_key(self.host, snapshot.repository, "blob", entry["sha"])
        content = self.cache.get(blob_key) if self.cache is not None else None
        reads = self._file_reads.get() or {}
        retained = reads.get(snapshot.repository)
        if content is None and retained is not None and path in retained.files:
            content = retained.files[path].content
        scope = self.host, snapshot.repository, snapshot.tree
        if content is None and self.snapshots is not None:
            content = self.snapshots.read_file(scope, path, entry["sha"], executable=entry["mode"] == "100755")
            if content is not None and self.cache is not None:
                self.cache.put(blob_key, content)
        if content is None:
            content = self._read_blob(snapshot, entry)
            self._check_blob(content, path, entry)
            if self.snapshots is not None:
                self.snapshots.write_file(scope, entry["sha"], File(path, content, entry["mode"] == "100755"))
            if self.cache is not None:
                self.cache.put(blob_key, content)
        self._check_blob(content, path, entry)
        if retained is not None:
            retained.files[path] = File(path, content, entry["mode"] == "100755")
        return content

    def _read_blob(self, snapshot: Snapshot | FileSnapshot, entry: dict) -> bytes:
        try:
            return self.api.read_blob(f"{snapshot.repository}/git/blobs/{entry['sha']}", entry["size"])
        except OperationError as exc:
            if exc.code == "NotFound":
                raise OperationError.from_code(
                    CspErrorCode.INVALID_STORED_DATA, "required repository object unavailable", details=exc.details
                ) from exc
            raise

    def _read_object(self, endpoint: str) -> dict:
        try:
            return self.api.request(endpoint)
        except OperationError as exc:
            if exc.code == "NotFound":
                raise OperationError.from_code(
                    CspErrorCode.INVALID_STORED_DATA, "required repository object unavailable", details=exc.details
                ) from exc
            raise

    def commit(
        self,
        snapshot: Snapshot,
        files: dict[str, File | None],
        *,
        blobs: dict[bytes, str] | None = None,
        require_admin: bool = False,
    ) -> str:
        """Stage immutable Git objects and advance the branch, then discard recent freshness checks."""
        try:
            return self._commit(snapshot, files, blobs=blobs, require_admin=require_admin)
        finally:
            self.forget_freshness(snapshot.repository)

    def commit_deletion(self, snapshot: Snapshot, files: dict[str, File | None], path: str) -> None:
        """Replace the branch once with the deletion and the rewritten history."""
        try:
            observed = self._verify_administrator(snapshot)

            def verify() -> None:
                if self._verify_administrator(snapshot).get("id") != observed.get("id"):
                    raise PermissionDeniedError("repository identity changed before deletion")

            message = "\n\n".join(self._commit_message(snapshot, files).values())
            self.api.rewrite_history(snapshot, files, path, message, verify)
        finally:
            self.forget_freshness(snapshot.repository)

    def _verify_administrator(self, snapshot: Snapshot) -> dict:
        current = self.api.request(snapshot.repository)
        if current.get("permissions", {}).get("admin") is not True:
            raise PermissionDeniedError("store administration requires current admin access")
        actor = self.host + "/" + self.api.request("user")["login"]
        if current.get("visibility") != snapshot.visibility or actor != snapshot.actor:
            raise PermissionDeniedError("visibility or authenticated actor changed before publication")
        if current.get("default_branch") != snapshot.branch:
            raise RefUpdateRejectedError("default branch changed before publication")
        return current

    def _commit(
        self,
        snapshot: Snapshot,
        files: dict[str, File | None],
        *,
        blobs: dict[bytes, str] | None = None,
        require_admin: bool = False,
    ) -> str:
        if (
            not require_admin
            and not any(file.executable for file in files.values() if file is not None)
            and sum(len(file.content) for file in files.values() if file is not None) <= INLINE_COMMIT_BYTES
        ):
            return self._commit_files(snapshot, files)
        blobs = blobs if blobs is not None else {}
        with confirmed_rejection():
            if not snapshot.writable:
                raise PermissionDeniedError("write access is required")
            tree_entries = [self._tree_entry(snapshot.repository, path, file, blobs) for path, file in files.items()]
            tree = self.api.request(
                f"{snapshot.repository}/git/trees", "POST", {"base_tree": snapshot.tree, "tree": tree_entries}
            )
            commit = self.api.request(
                f"{snapshot.repository}/git/commits",
                "POST",
                {
                    "message": "\n\n".join(self._commit_message(snapshot, files).values()),
                    "tree": tree["sha"],
                    "parents": [snapshot.head],
                },
            )
            if require_admin:
                self._verify_administrator(snapshot)
        try:
            result = self.api.request(
                f"{snapshot.repository}/git/refs/heads/{quote(snapshot.branch, safe='')}",
                "PATCH",
                {"sha": commit["sha"], "force": False},
            )
        except RefUpdateRejectedError as exc:
            with confirmed_rejection():
                current_head = self.api.request(
                    f"{snapshot.repository}/git/ref/heads/{quote(snapshot.branch, safe='')}"
                )["object"]["sha"]
                if current_head == snapshot.head:
                    raise PermissionDeniedError("repository policy rejected the branch update") from exc
            raise
        if result.get("object", {}).get("sha") != commit["sha"]:
            raise UnavailableError("branch update returned no confirmation")
        return commit["sha"]

    def _commit_files(self, snapshot: Snapshot, files: dict[str, File | None]) -> str:
        """Commit verified file bytes and index changes against one expected branch head."""
        location = snapshot.repository.removeprefix("repos/")
        changes = {
            "additions": [
                {"path": path, "contents": base64.b64encode(file.content).decode("ascii")}
                for path, file in files.items()
                if file is not None
            ],
            "deletions": [{"path": path} for path, file in files.items() if file is None],
        }
        response = self.api.request(
            "graphql",
            "POST",
            {
                "query": COMMIT_MUTATION,
                "variables": {
                    "input": {
                        "branch": {"repositoryNameWithOwner": location, "branchName": snapshot.branch},
                        "expectedHeadOid": snapshot.head,
                        "message": self._commit_message(snapshot, files),
                        "fileChanges": changes,
                    }
                },
            },
        )
        return self._confirm_lifecycle_commit(response, snapshot.head)

    @staticmethod
    def _confirm_lifecycle_commit(response: dict, parent: str) -> str:
        data = response.get("data")
        payload = data.get("createCommitOnBranch") if isinstance(data, dict) else None
        if response.get("errors"):
            errors = response["errors"]
            if (
                payload is None
                and isinstance(errors, list)
                and errors
                and all(isinstance(e, dict) and e.get("path") == ["createCommitOnBranch"] for e in errors)
            ):
                if all(e.get("type") == "STALE_DATA" for e in errors):
                    raise RefUpdateRejectedError("branch changed before publication")
                if all(e.get("type") in {"FORBIDDEN", "NOT_FOUND", "UNPROCESSABLE"} for e in errors):
                    refused = NotFoundError if all(e["type"] == "NOT_FOUND" for e in errors) else PermissionDeniedError
                    raise refused("repository rejected the commit")
            raise UnavailableError("GitHub did not confirm the lifecycle commit")
        if not isinstance(payload, dict):
            raise UnavailableError("GitHub did not confirm the lifecycle commit")
        try:
            oid = payload["commit"]["oid"]
            if (
                isinstance(oid, str)
                and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", oid) is not None
                and payload["commit"]["parents"]["nodes"] == [{"oid": parent}]
                and payload["ref"]["target"]["oid"] == oid
            ):
                return oid
        except (KeyError, TypeError):
            pass
        raise UnavailableError("GitHub did not confirm the lifecycle commit")

    def _tree_entry(self, repo: str, path: str, file: File | None, blobs: dict[bytes, str]) -> dict[str, str | None]:
        """Encode one tree entry, retaining created binary blob IDs for retries."""
        if file is None:
            return {"path": path, "type": "blob", "mode": "100644", "sha": None}
        entry: dict[str, str | None] = {
            "path": path,
            "type": "blob",
            "mode": "100755" if file.executable else "100644",
        }
        try:
            entry["content"] = file.content.decode("utf-8")
        except UnicodeDecodeError:
            if file.content not in blobs:
                blobs[file.content] = self.api.request(
                    f"{repo}/git/blobs",
                    "POST",
                    {"encoding": "base64", "content": base64.b64encode(file.content).decode("ascii")},
                )["sha"]
            entry["sha"] = blobs[file.content]
        return entry
