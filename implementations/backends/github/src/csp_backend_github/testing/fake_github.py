"""Independent Git object and branch simulator. No SDK validators are used here."""

import base64
import hashlib
import json
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from threading import RLock
from urllib.parse import parse_qs, quote, unquote, urlsplit

from csp_sdk.errors import (
    AlreadyExistsError,
    ErrorReason,
    NotFoundError,
    PermissionDeniedError,
    UnauthenticatedError,
    UnavailableError,
)
from csp_sdk.model.revision import File

from csp_backend_github.addressing import GitHubAddressing
from csp_backend_github.api import GitHubApi, RefUpdateRejectedError
from csp_backend_github.repository import Repository, Snapshot


class FakeGitHub(GitHubApi):
    """Simulate immutable Git objects and atomic branch updates without SDK validation."""

    def __init__(self) -> None:
        self.repos, self.blobs, self.trees, self.commits = {}, {}, {}, {}
        self._actor = "alice"
        self.organizations = {"acme": True}
        self._operation_actor: ContextVar[str | None] = ContextVar("fake_operation_actor", default=None)
        self.calls = []
        self.before_patch = None
        self.uncertain = False
        self.search_stores = []
        self.graphql_supported = True
        self.enterprise_version: str | None = None
        self.lock = RLock()
        self.sequence = 0

    @property
    def actor(self) -> str:
        """Use the credential captured for an operation, or the current saved account."""
        return self._operation_actor.get() or self._actor

    @actor.setter
    def actor(self, value: str) -> None:
        self._actor = value

    @contextmanager
    def write_scope(self) -> Iterator[None]:
        """Model a saved login change without switching an in-flight write's identity."""
        token = self._operation_actor.set(self.actor)
        try:
            yield
        finally:
            self._operation_actor.reset(token)

    @contextmanager
    def read_scope(self) -> Iterator[None]:
        """Reject results collected across a simulated account switch."""
        if self._operation_actor.get() is not None:
            yield
            return
        actor = self._actor
        token = self._operation_actor.set(actor)
        try:
            yield
            if self._actor != actor:
                raise UnauthenticatedError(
                    "authenticated caller changed during read", reason=ErrorReason.AUTHENTICATION_CHANGED
                )
        finally:
            self._operation_actor.reset(token)

    def credential_key(self) -> str:
        """Keep simulated accounts in separate process-local cache namespaces."""
        return self.actor

    def key(self) -> str:
        """Allocate a deterministic object identifier."""
        self.sequence += 1
        return f"{self.sequence:040x}"

    def blob(self, content: bytes) -> str:
        """Store bytes under their independently calculated hash."""
        key = hashlib.sha1(f"blob {len(content)}\0".encode() + content, usedforsecurity=False).hexdigest()
        self.blobs[key] = content
        return key

    def seed(self, name: str, files: dict[str, bytes], visibility: str = "private") -> None:
        """Create a repository with one commit and regular file entries."""
        entries = {}
        for path, content in files.items():
            entries[path] = {
                "path": path,
                "type": "blob",
                "mode": "100644",
                "size": len(content),
                "sha": self.blob(content),
            }
        tree, head = self.key(), self.key()
        self.trees[tree] = entries
        self.commits[head] = {"tree": {"sha": tree}, "parents": []}
        self.repos[name] = {"head": head, "visibility": visibility, "read": True, "write": True}

    def files(self, name: str) -> dict[str, bytes]:
        """Return the current branch file bytes for assertions."""
        tree = self.commits[self.repos[name]["head"]]["tree"]["sha"]
        return {p: self.blobs[e["sha"]] for p, e in self.trees[tree].items() if e["type"] == "blob"}

    def rewrite_history(
        self,
        snapshot: Snapshot,
        files: dict[str, File | None],
        path: str,
        _message: str,
        verify: Callable[[], None],
        /,
    ) -> None:
        """Simulate the conditional store tree change without running local Git."""
        verify()
        if files:
            removals = {
                name: None for name in self.files(snapshot.repository.removeprefix("repos/")) if name.startswith(path)
            }
            Repository(self, GitHubAddressing(snapshot.actor.split("/", 1)[0])).commit(
                snapshot, {**files, **removals}, require_admin=True
            )

    def request_with_headers(
        self, endpoint: str, method: str = "GET", body: dict | None = None
    ) -> tuple[dict, dict[str, str]]:
        """Dispatch a request and report the simulated enterprise version header, if any."""
        headers = (
            {"x-github-enterprise-version": self.enterprise_version} if self.enterprise_version is not None else {}
        )
        return self.request(endpoint, method, body), headers

    def request(self, endpoint: str, method: str = "GET", body: dict | None = None) -> dict:
        """Dispatch a simulated host request while holding the repository lock."""
        with self.lock:
            self.calls.append((endpoint, method, deepcopy(body)))
            if endpoint == "graphql":
                if not self.graphql_supported:
                    raise NotFoundError("GraphQL endpoint is unavailable")
                assert method == "POST"
                assert body is not None
                return self._graphql(body)
            if endpoint == "user":
                return {"login": self.actor}
            if endpoint.startswith("search/"):
                return self._search(endpoint)
            if endpoint == "user/repos" or endpoint.startswith("orgs/"):
                return self._namespace(endpoint, method, body)
            return self._repository_request(endpoint, method, body)

    def _repository_request(self, endpoint: str, method: str, body: dict | None) -> dict:
        parts = endpoint.split("/")
        name = "/".join(parts[1:3])
        if name not in self.repos or not self.repos[name]["read"]:
            raise NotFoundError("repository unavailable")
        repo = self.repos[name]
        suffix = "/".join(parts[3:])
        if method == "GET":
            return self._read(name, repo, suffix)
        if not repo["write"]:
            raise PermissionDeniedError("cannot write")
        assert body is not None
        if method == "PUT" and suffix == "topics":
            self.search_stores.append(name)
            return {"names": body["names"]}
        if method == "POST":
            return self._create(suffix, body)
        if method == "PATCH" and not suffix:
            if not repo.get("admin", repo["write"]):
                raise PermissionDeniedError("cannot configure repository")
            repo.setdefault("settings", {}).update(body)
            return self._read(name, repo, suffix)
        if method == "PATCH" and suffix == "git/refs/heads/main":
            return self._advance(repo, body)
        raise AssertionError((endpoint, method, body))

    def _namespace(self, endpoint: str, method: str, body: dict | None) -> dict:
        owner = self.actor.lower()
        if endpoint.startswith("orgs/"):
            owner = endpoint.split("/")[1]
            if owner not in self.organizations:
                raise NotFoundError("organization unavailable")
            if method == "GET":
                return {"login": owner, "default_repository_permission": getattr(self, "base_permission", "none")}
            if not self.organizations[owner]:
                raise PermissionDeniedError("organization policy denies creation")
        assert method == "POST"
        assert body is not None
        name = owner + "/" + body["name"]
        if name in self.repos:
            raise AlreadyExistsError("repository exists")
        visibility = (
            ("private" if body.get("private", False) else "public") if endpoint == "user/repos" else body["visibility"]
        )
        self.seed(name, {"README.md": b"Store\n"}, visibility)
        # github.com reports every has_* setting on a new repository; a host that
        # ignores the disabling PATCH therefore reads back True, not absent.
        self.repos[name]["settings"] = {
            "allow_forking": True,
            "has_pull_requests": True,
            "has_issues": True,
            "has_wiki": True,
            "has_projects": True,
            "has_discussions": False,
        }
        return self._read(name, self.repos[name], "")

    def _search(self, endpoint: str) -> dict:
        parameters = parse_qs(urlsplit(endpoint).query)
        query = parameters.get("q", [""])[0]
        owner = next((part[5:].lower() for part in query.split() if part.startswith("user:")), None)
        accessible = [
            name
            for name in self.search_stores
            if (repo := self.repos.get(name.lower())) is not None
            and repo["read"]
            and (owner is None or name.split("/")[0].lower() == owner)
        ]
        page = int(parameters.get("page", ["1"])[0])
        size = int(parameters.get("per_page", ["100"])[0])
        if endpoint.startswith("search/code"):
            terms = [json.loads(term).casefold() for term in re.findall(r'"(?:[^"\\]|\\.)*"', query)]
            items = [
                {
                    "path": path,
                    "repository": {"full_name": name},
                    **(
                        {
                            "text_matches": [
                                {
                                    "property": "content",
                                    "fragment": content.decode("utf-8", errors="replace"),
                                    "matches": [{"text": term} for term in terms],
                                }
                            ]
                        }
                        if terms
                        else {}
                    ),
                }
                for name in accessible
                for path, content in self.files(name.lower()).items()
                if path.endswith("/csp_store.json")
                and ".csp_store" in path.split("/")[:-1]
                and all(term in content.decode("utf-8", errors="replace").casefold() for term in terms)
            ]
        else:
            items = [{"full_name": name} for name in accessible]
        return {
            "items": items[(page - 1) * size : page * size],
            "total_count": len(items),
            "incomplete_results": False,
        }

    def _graphql(self, body: dict) -> dict:
        variables = body["variables"]
        errors = []
        if "input" in variables:
            return self._commit_on_branch(variables["input"])
        if "owner" in variables:
            repositories = {"repository": self._query_repository(variables["owner"], variables["name"])}
            info = repositories["repository"]
            if info is not None:
                if body["query"].startswith("query CspStoreAudience("):
                    self._query_audience(
                        info,
                        variables["owner"],
                        variables["name"],
                        sources="permissionSources" in body["query"],
                        count=variables.get("count", 100),
                    )
                if "affiliation:OUTSIDE" in body["query"]:
                    info["outside"] = {
                        "totalCount": self.repos[variables["owner"].lower() + "/" + variables["name"].lower()].get(
                            "outside_count", 0
                        )
                    }
                for alias, encoded in re.findall(r'(f\d+):object\(oid:("[^"]*")\)', body["query"]):
                    info[alias] = self._query_blob(json.loads(encoded))
                errors.extend(self._query_lifecycle_files(info, variables, body["query"]))
        else:
            repositories = {}
            for i in range(len(variables) // 2):
                assert f"r{i}:repository(owner:$owner{i},name:$name{i})" in body["query"]
                repositories[f"r{i}"] = self._query_repository(variables[f"owner{i}"], variables[f"name{i}"])
        if body["query"].startswith("query ReadCraftFiles("):
            self._query_craft_files(repositories["repository"], variables)
        response: dict = {"data": {"viewer": {"login": self.actor}, **repositories}}
        if errors:
            response["errors"] = errors
        return response

    def _query_audience(self, info: dict, owner: str, name: str, *, sources: bool, count: int) -> None:
        page_size = count
        repo = self.repos[owner.lower() + "/" + name.lower()]
        info["owner"] = {
            "__typename": "Organization" if owner in self.organizations else "User",
            "login": owner,
            "viewerCanAdminister": self.organizations.get(owner, False),
        }
        info["viewerPermission"] = "ADMIN" if repo.get("admin", True) else "WRITE"
        edges = [
            {
                "permission": "ADMIN" if login == owner else "READ",
                "node": {"login": login},
                "permissionSources": [
                    {"source": {"__typename": "Team", "slug": team, "organization": {"login": owner}}}
                    for team in (repo.get("teams", []) if sources else [])
                ]
                or (
                    [
                        {
                            "source": {
                                "__typename": "Organization"
                                if getattr(self, "base_permission", "none") != "none"
                                else "Repository"
                            }
                        }
                    ]
                    if sources
                    else []
                ),
            }
            for login in repo.get("collaborators", [owner])
        ]
        info["collaborators"] = {
            "totalCount": len(edges),
            "pageInfo": {"hasNextPage": len(edges) > page_size},
            "edges": edges[:page_size],
        }

    def _query_lifecycle_files(self, info: dict, variables: dict, query: str) -> list[dict]:
        if "commit" in variables and not query.startswith("query ReadCraftFiles("):
            commit = self.commits[variables["commit"]]
            info["object"] = {
                "oid": variables["commit"],
                "tree": {"oid": commit["tree"]["sha"]},
                "message": commit.get("message", ""),
            }
        target = info.get("object", info["defaultBranchRef"]["target"])
        entries = self.trees[target["tree"]["oid"]]
        prefix = ["repository", "object"] if "commit" in variables else ["repository", "defaultBranchRef", "target"]
        errors = []
        for alias, encoded in re.findall(r'(f\d+):file\(path:("[^"]*")\)', query):
            target[alias] = self._query_file(entries, json.loads(encoded))
            if target[alias] is None:
                errors.append({"type": "NOT_FOUND", "path": [*prefix, alias]})
        return errors

    def _query_blob(self, oid: str) -> dict | None:
        raw = self.blobs.get(oid)
        if raw is None:
            return None
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = None
        return {
            "__typename": "Blob",
            "oid": oid,
            "text": text,
            "isBinary": text is None,
            "isTruncated": False,
            "byteSize": len(raw),
        }

    def _query_craft_files(self, info: dict | None, variables: dict) -> None:
        """Populate requested immutable file objects at the selected commit."""
        if info is not None:
            head = variables.get("commit", self.repos[info["nameWithOwner"]]["head"])
            tree = self.commits[head]["tree"]["sha"]
            target = {"oid": head, "tree": {"oid": tree}}
            for i in range(len([key for key in variables if key.startswith("p")])):
                path = variables[f"p{i}"]
                entry = self.trees[tree].get(path)
                if entry is None:
                    target[f"f{i}"] = None
                    continue
                raw = self.blobs.get(entry["sha"])
                try:
                    text = raw.decode("utf-8") if raw is not None and b"\x00" not in raw else None
                except UnicodeError:
                    text = None
                target[f"f{i}"] = {
                    "path": path,
                    "type": entry["type"],
                    "mode": int(entry["mode"], 8),
                    "oid": entry["sha"],
                    "size": entry["size"],
                    "object": None
                    if raw is None
                    else {
                        "oid": entry["sha"],
                        "byteSize": len(raw),
                        "isBinary": text is None,
                        "isTruncated": False,
                        "text": text,
                    },
                }
            if "commit" in variables:
                info["object"] = target
            else:
                info["defaultBranchRef"]["target"] = target

    def _query_file(self, entries: dict, path: str, *, depth: int = 2) -> dict | None:
        entry = entries.get(path)
        if entry is None:
            if not any(name.startswith(path + "/") for name in entries):
                return None
            prefix = path + "/"
            subtree = {
                name.removeprefix(prefix): {**item, "path": name.removeprefix(prefix)}
                for name, item in entries.items()
                if name.startswith(prefix)
            }
            oid = hashlib.sha1(json.dumps(subtree, sort_keys=True).encode(), usedforsecurity=False).hexdigest()
            self.trees[oid] = subtree
            obj: dict = {"__typename": "Tree"}
            if depth:
                children = []
                for name in sorted({name.split("/", 1)[0] for name in subtree}):
                    child = self._query_file(subtree, name, depth=depth - 1)
                    assert child is not None
                    children.append({"name": name, **child})
                obj["entries"] = children
            return {"mode": 0o040000, "oid": oid, "size": 0, "object": obj}
        content = self.blobs[entry["sha"]] if entry["type"] == "blob" else b""
        try:
            text = content.decode("utf-8")
        except UnicodeDecodeError:
            text = None
        return {
            "mode": int(entry["mode"], 8),
            "oid": entry["sha"],
            "size": entry["size"],
            "object": {
                "__typename": entry["type"].capitalize(),
                "text": text,
                "byteSize": len(content),
                "isTruncated": False,
            },
        }

    def _commit_on_branch(self, value: dict) -> dict:
        repo = self.repos[value["branch"]["repositoryNameWithOwner"]]
        if self.before_patch is not None:
            hook, self.before_patch = self.before_patch, None
            hook()
        if value["expectedHeadOid"] != repo["head"]:
            return {
                "data": {"createCommitOnBranch": None},
                "errors": [{"type": "STALE_DATA", "path": ["createCommitOnBranch"]}],
            }
        if not repo["write"] or not repo["read"]:
            return {
                "data": {"createCommitOnBranch": None},
                "errors": [{"type": "FORBIDDEN", "path": ["createCommitOnBranch"]}],
            }
        changes = value["fileChanges"]
        entries = [
            {
                "path": item["path"],
                "mode": "100644",
                "type": "blob",
                "sha": self.blob(base64.b64decode(item["contents"])),
            }
            for item in changes["additions"]
        ]
        entries += [{"path": item["path"], "sha": None} for item in changes["deletions"]]
        parent = repo["head"]
        tree = self._create("git/trees", {"base_tree": self.commits[parent]["tree"]["sha"], "tree": entries})
        commit = self._create(
            "git/commits", {"tree": tree["sha"], "parents": [parent], "message": "\n\n".join(value["message"].values())}
        )
        self._advance(repo, {"sha": commit["sha"], "force": False})
        return {
            "data": {
                "createCommitOnBranch": {
                    "commit": {"oid": commit["sha"], "parents": {"nodes": [{"oid": parent}]}},
                    "ref": {"target": {"oid": commit["sha"]}},
                }
            }
        }

    def _query_repository(self, owner: str, repository: str) -> dict | None:
        name = owner.lower() + "/" + repository.lower()
        repo = self.repos.get(name)
        if repo is None or not repo["read"]:
            return None
        head = repo["head"]
        tree = self.commits[head]["tree"]["sha"]
        return {
            "nameWithOwner": name,
            "owner": {
                "__typename": "Organization" if owner in self.organizations else "User",
                "login": owner,
                "viewerCanAdminister": self.organizations.get(owner, False),
            },
            "visibility": repo["visibility"].upper(),
            "viewerPermission": "WRITE" if repo["write"] else "READ",
            "defaultBranchRef": {
                "name": repo.get("default_branch", "main"),
                "target": {"oid": head, "message": self.commits[head].get("message", ""), "tree": {"oid": tree}},
            },
        }

    download_host = "raw.githubusercontent.com"

    def _read(self, name: str, repo: dict, suffix: str) -> dict:
        if suffix.startswith("contents/"):
            address = urlsplit(suffix)
            commit = parse_qs(address.query)["ref"][0]
            path = unquote(address.path.removeprefix("contents/"))
            entry = self.trees[self.commits[commit]["tree"]["sha"]][path]
            return {
                "type": "file",
                "sha": entry["sha"],
                "size": entry["size"],
                "download_url": f"https://{self.download_host}/{name}/{commit}/{quote(path)}?download={len(self.calls)}",
            }
        if not suffix:
            return {
                "full_name": name,
                "owner": {"type": "Organization" if name.partition("/")[0] in self.organizations else "User"},
                "visibility": repo["visibility"],
                **repo.get("settings", {}),
                "default_branch": "main",
                "permissions": {"push": repo["write"], "admin": repo.get("admin", True)},
            }
        if suffix == "git/ref/heads/main":
            return {"object": {"sha": repo["head"]}}
        if suffix.startswith("git/commits/"):
            return deepcopy(self.commits[suffix.rsplit("/", 1)[-1]])
        if suffix.startswith("git/trees/"):
            return {
                "tree": deepcopy(list(self.trees[suffix.rsplit("/", 1)[-1].split("?", maxsplit=1)[0]].values())),
                "truncated": False,
            }
        if suffix.startswith("git/blobs/"):
            content = self.blobs[suffix.rsplit("/", 1)[-1]]
            return {"encoding": "base64", "size": len(content), "content": base64.b64encode(content).decode()}
        raise AssertionError(suffix)

    def _create(self, suffix: str, body: dict) -> dict:
        if suffix == "git/blobs":
            return {"sha": self.blob(base64.b64decode(body["content"]))}
        if suffix == "git/trees":
            entries = deepcopy(self.trees[body["base_tree"]])
            for submitted in body["tree"]:
                entry = dict(submitted)
                if "content" in entry:
                    entry["sha"] = self.blob(entry.pop("content").encode("utf-8"))
                if entry["sha"] is None:
                    entries.pop(entry["path"], None)
                else:
                    entries[entry["path"]] = {**entry, "size": len(self.blobs[entry["sha"]])}
            key = self.key()
            self.trees[key] = entries
            return {"sha": key}
        if suffix == "git/commits":
            key = self.key()
            self.commits[key] = {
                "tree": {"sha": body["tree"]},
                "parents": body["parents"],
                "message": body.get("message", ""),
            }
            return {"sha": key}
        raise AssertionError(suffix)

    def _advance(self, repo: dict, body: dict) -> dict:
        if self.before_patch is not None:
            hook, self.before_patch = self.before_patch, None
            hook()
        assert body["force"] is False
        if self.commits[body["sha"]]["parents"] != [repo["head"]]:
            raise RefUpdateRejectedError("non-fast-forward")
        repo["head"] = body["sha"]
        if self.uncertain:
            raise UnavailableError("connection lost after commit")
        return {"object": {"sha": repo["head"]}}
