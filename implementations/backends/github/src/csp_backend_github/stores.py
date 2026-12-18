"""Canonical store metadata and current GitHub visibility."""

import re
from collections.abc import Mapping

from csp_sdk.backend import ResolveResult, StoreAudience, StoreCreateResult
from csp_sdk.backend.model_errors import confirmed_rejection, stored_data, submission
from csp_sdk.backend.store import reviewed_store, store_metadata_at, store_submission
from csp_sdk.errors import (
    AlreadyExistsError,
    InvalidParameterError,
    InvalidStoredDataError,
    InvalidSubmissionError,
    NotFoundError,
    OperationError,
    PermissionDeniedError,
    PreconditionFailedError,
    Resource,
    ResourceKind,
    UnavailableError,
)
from csp_sdk.model.errors import about
from csp_sdk.model.identity import StoreUri
from csp_sdk.model.revision import File
from csp_sdk.model.store import ROOT, STORE_METADATA_FILENAME, store_metadata_digest, validate_store

from csp_backend_github.api import GitHubApi, RefUpdateRejectedError
from csp_backend_github.audience import observe_audience
from csp_backend_github.errors import GitHubReason, detail
from csp_backend_github.repository import EmptyRepositoryError
from csp_backend_github.store_reader import StoreReader
from csp_backend_github.transactions import StoreWriter


def _require_creation_scope(api: GitHubApi, location: str, endpoint: str, audience: StoreAudience) -> None:
    if audience.scope == "personal" and endpoint != "user/repos":
        raise InvalidParameterError(
            "personal stores require an individual owner",
            parameter="/audience",
            backend=detail(GitHubReason.PERSONAL_REQUIRES_INDIVIDUAL_OWNER),
        )
    if audience.scope == "shared" and (
        endpoint == "user/repos"
        or api.request("orgs/" + location.split("/", maxsplit=1)[0]).get("default_repository_permission") != "none"
    ):
        raise InvalidParameterError(
            "shared creation requires an organization with no base repository access",
            parameter="/audience",
            backend=detail(GitHubReason.SHARED_REQUIRES_ORG_WITHOUT_BASE_ACCESS),
        )


def _repository_settings(visibility: str, owner_type: str | None) -> dict[str, bool]:
    settings = {
        "has_pull_requests": False,
        "has_issues": False,
        "has_wiki": False,
        "has_projects": False,
        "has_discussions": False,
    }
    if owner_type == "Organization" and visibility in {"private", "internal"}:
        settings["allow_forking"] = False
    return settings


def _enterprise_version(headers: Mapping[str, str]) -> str | None:
    return headers.get("x-github-enterprise-version")


def _absent_pull_requests_allowed(enterprise_version: str | None) -> bool:
    # Only GHES before 3.21 omits has_pull_requests. Enterprise Cloud and newer
    # GHES report the setting, so absence there (or a missing or unreadable
    # version header) is not accepted as confirmation that it is disabled.
    if enterprise_version is None or (match := re.fullmatch(r"(\d+)\.(\d+)(?:\.(\d+))?", enterprise_version)) is None:
        return False
    return (int(match[1]), int(match[2]), int(match[3] or 0)) < (3, 21, 0)


def _settings_mismatches(info: dict, settings: dict[str, bool], enterprise_version: str | None) -> dict[str, str]:
    mismatches = {}
    for key, expected in settings.items():
        observed = info.get(key)
        if observed is expected:
            continue
        if key not in info:
            if key == "has_pull_requests" and _absent_pull_requests_allowed(enterprise_version):
                continue
            state = "not_returned"
        else:
            state = "enabled" if observed is True else "disabled" if observed is False else "invalid"
        # Backend metadata keys are alphanumeric; use only names from the required settings.
        first, *rest = key.split("_")
        mismatches[first + "".join(word.title() for word in rest)] = state
    return mismatches


def _require_settings(
    info: dict, settings: dict[str, bool], headers: Mapping[str, str], *, store_metadata_written: bool
) -> None:
    if mismatches := _settings_mismatches(info, settings, _enterprise_version(headers)):
        raise UnavailableError(
            "GitHub did not confirm the required store repository settings",
            backend=detail(
                GitHubReason.STORE_SETTINGS_MISMATCH,
                repositoryCreated=True,
                storeMetadataWritten=store_metadata_written,
                **mismatches,
            ),
        )


def _configure_repository(api: GitHubApi, location: str, visibility: str, created: dict) -> dict[str, bool]:
    if created.get("full_name", "").lower() != location or created.get("visibility") != visibility:
        raise ValueError("created repository identity or visibility differs")
    if created.get("permissions", {}).get("admin") is not True:
        raise ValueError("created repository did not grant administrator access")
    endpoint = "repos/" + location
    settings = _repository_settings(visibility, created.get("owner", {}).get("type"))
    api.request(endpoint, "PATCH", settings)
    info, headers = api.request_with_headers(endpoint)
    _require_settings(info, settings, headers, store_metadata_written=False)
    api.request(endpoint + "/topics", "PUT", {"names": ["csp-store"]})
    return settings


class GitHubResolution:
    """Resolve store identity and visibility without reading Crafts."""

    def __init__(self, reader: StoreReader) -> None:
        self.reader = reader

    @stored_data()
    def resolve(self, store: StoreUri) -> ResolveResult:
        """Return store metadata after checking canonical identity and access."""
        repository = self.reader.repository
        path = ROOT + STORE_METADATA_FILENAME
        with repository.api.read_scope():
            snapshot = repository.files(store, {path: 1_048_576})
            if snapshot is None:
                raise InvalidStoredDataError(
                    "required store metadata missing", resource=Resource(kind=ResourceKind.STORE)
                )
            metadata = snapshot.files[path].content
            with about(ResourceKind.STORE):
                validate_store(metadata, repository.canonical(store))
            return ResolveResult(
                metadata,
                observe_audience(repository, snapshot),
                repository.addressing.parse(store).url(),
            )


class GitHubStoreUpdate:
    """Replace only canonical store metadata under an admin-authorized precondition."""

    def __init__(self, writer: StoreWriter) -> None:
        self.reader, self.writer = writer.reader, writer

    def update(self, store: StoreUri, metadata: bytes, expected: str) -> str:
        """Compare the reviewed metadata digest and commit the canonical replacement atomically."""
        with self.reader.repository.api.write_scope():
            return self._update(store, metadata, expected)

    def _update(self, store: StoreUri, metadata: bytes, expected: str) -> str:
        repository = self.reader.repository
        with confirmed_rejection():
            store = repository.canonical(store)
            store_submission(store, metadata, store_identity=repository.addressing.store_identity)
            reviewed_store(expected)
            with submission():
                metadata = store_metadata_at(metadata, store)
                submitted_digest = store_metadata_digest(metadata)
        for attempt in range(self.writer.attempts):
            with confirmed_rejection():
                try:
                    location = repository.addressing.parse(store).repository
                    info = repository.api.request("repos/" + location)
                    if info.get("permissions", {}).get("admin") is not True:
                        raise PermissionDeniedError("store metadata updates require admin access")
                    with stored_data():
                        snapshot = self.reader.snapshot(store)
                        current = store_metadata_digest(snapshot.metadata)
                except OperationError as exc:
                    if exc.code == "NotFound":
                        raise PermissionDeniedError("store administration requires access") from exc
                    raise
                if current == submitted_digest:
                    return submitted_digest
                if current != expected:
                    raise PreconditionFailedError(
                        "store metadata changed; resolve and review before retrying",
                        parameter="/expected_metadata_digest",
                    )
            try:
                path = ".csp_store/csp_store.json"
                repository.commit(snapshot, {path: File(path, metadata)}, require_admin=True)
            except RefUpdateRejectedError:
                self.writer.backoff(attempt)
            else:
                return submitted_digest
        raise UnavailableError("concurrent writes prevented metadata replacement")


class GitHubStoreCreation:
    """Create stores in authorized namespaces without adopting existing repositories."""

    def __init__(self, reader: StoreReader) -> None:
        self.reader = reader

    def create(self, store: StoreUri, metadata: bytes, store_audience: StoreAudience) -> StoreCreateResult:
        """Initialize exact metadata and verify requested visibility and administrator access."""
        scope = store_audience.scope
        with confirmed_rejection():
            if scope == "public" and self.reader.repository.host != "github.com":
                raise InvalidParameterError(
                    "public scope requires verified anonymous access on github.com",
                    parameter="/audience",
                    backend=detail(GitHubReason.PUBLIC_REQUIRES_GITHUB_COM),
                )
        visibility = {"personal": "private", "shared": "private", "organization": "internal", "public": "public"}[scope]
        with self.reader.repository.api.write_scope():
            return self._create(store, metadata, visibility, store_audience)

    def _create(self, store: StoreUri, metadata: bytes, visibility: str, audience: StoreAudience) -> StoreCreateResult:
        repository = self.reader.repository
        api = repository.api
        location, actor, endpoint, existing, existing_version = self._destination(store, metadata, visibility)
        store = repository.canonical(store)
        metadata = store_metadata_at(metadata, store)
        browser_url = repository.addressing.parse(store).url()
        if existing is not None:
            return self._existing_store(store, metadata, audience, existing, existing_version)
        with confirmed_rejection():
            _require_creation_scope(api, location, endpoint, audience)
        parameters = {"name": location.split("/")[1], "auto_init": True}
        if endpoint == "user/repos":
            parameters["private"] = visibility == "private"
        else:
            parameters["visibility"] = visibility
        created, new, created_version = self._new_repository(location, endpoint, parameters)
        if not new:
            return self._existing_store(store, metadata, audience, created, created_version)
        try:
            settings = _configure_repository(api, location, visibility, created)
            snapshot = repository.snapshot(store)
            if snapshot.actor != repository.host + "/" + actor or snapshot.visibility != visibility:
                raise ValueError("created store access changed")
            if any(path == ROOT.rstrip("/") or path.startswith(ROOT) for path in snapshot.entries):
                raise ValueError("created repository already contains CSP state")
            path, readme_path = ROOT + STORE_METADATA_FILENAME, ROOT + "README.md"
            readme = (
                b"# CSP store\n\n"
                b"This store shares reusable crafts through the Craft Sharing Protocol.\n\n"
                b"`csp_store.json` contains store metadata.\n"
                b"`crafts/<craft_id>/` holds each Craft's publication index and immutable revision files.\n\n"
                b"See the [CSP documentation](https://craftsharingprotocol.org/).\n"
            )
            repository.commit(
                snapshot, {path: File(path, metadata), readme_path: File(readme_path, readme)}, require_admin=True
            )
            result = self.reader.snapshot(store)
            current, headers = api.request_with_headers("repos/" + location)
            _require_settings(current, settings, headers, store_metadata_written=True)
            if (
                result.metadata != metadata
                or result.visibility != visibility
                or current.get("visibility") != visibility
                or current.get("permissions", {}).get("admin") is not True
                or observe_audience(repository, result) != audience
                or self.reader.indices(result)
            ):
                raise ValueError("created store failed verification")
            return StoreCreateResult(
                store_uri=store,
                store_metadata_digest=store_metadata_digest(result.metadata),
                store_audience=audience,
                browser_url=browser_url,
            )
        except UnavailableError:
            raise
        except Exception as exc:
            raise UnavailableError("store initialization was not confirmed") from exc

    def _existing_store(
        self, store: StoreUri, metadata: bytes, audience: StoreAudience, info: dict, enterprise_version: str | None
    ) -> StoreCreateResult:
        """Confirm an identical creation or classify the observed conflict."""
        repository = self.reader.repository
        resource = backend = None
        try:
            with stored_data():
                snapshot = repository.snapshot(store)
                if ROOT + STORE_METADATA_FILENAME in snapshot.entries:
                    digest = store_metadata_digest(self.reader.store_metadata(snapshot))
                    resource = Resource(kind=ResourceKind.STORE)
                    if (
                        info.get("permissions", {}).get("admin") is True
                        and digest == store_metadata_digest(metadata)
                        and not _settings_mismatches(
                            info,
                            _repository_settings(snapshot.visibility, info.get("owner", {}).get("type")),
                            enterprise_version,
                        )
                        and observe_audience(repository, snapshot) == audience
                    ):
                        return StoreCreateResult(
                            store_uri=store,
                            store_metadata_digest=digest,
                            store_audience=audience,
                            browser_url=repository.addressing.parse(store).url(),
                        )
                else:
                    backend = detail(GitHubReason.REPOSITORY_WITHOUT_STORE)
        except EmptyRepositoryError:
            backend = detail(GitHubReason.REPOSITORY_WITHOUT_STORE)
        except OperationError as exc:
            if exc.retryable:
                raise
        raise AlreadyExistsError(
            "a repository already occupies this store location", resource=resource, backend=backend
        )

    def _destination(
        self, store: StoreUri, metadata: bytes, visibility: str
    ) -> tuple[str, str, str, dict | None, str | None]:
        """Validate the destination and return any repository already at its location."""
        repository = self.reader.repository
        api = repository.api
        with confirmed_rejection():
            repository.canonical(store)
            store_submission(store, metadata, store_identity=repository.addressing.store_identity)
            if visibility not in {"public", "internal", "private"}:
                raise InvalidParameterError("unsupported store visibility")
            location = repository.addressing.parse(store).repository
            owner = location.split("/")[0]
            actor = api.request("user")["login"]
            endpoint = "user/repos"
            if owner != actor.lower():
                try:
                    api.request("orgs/" + owner)
                except NotFoundError as exc:
                    raise PermissionDeniedError("store owner must be your account or an organization") from exc
                endpoint = "orgs/" + owner + "/repos"
            elif visibility == "internal":
                raise PermissionDeniedError("internal stores require an enterprise organization")
            try:
                existing, headers = api.request_with_headers("repos/" + location)
                existing_version = _enterprise_version(headers)
            except NotFoundError:
                existing, existing_version = None, None
        return location, actor, endpoint, existing, existing_version

    def _new_repository(self, location: str, endpoint: str, parameters: dict) -> tuple[dict, bool, str | None]:
        api = self.reader.repository.api
        try:
            # A new repository is verified by the read-back in _configure_repository.
            return api.request(endpoint, "POST", parameters), True, None
        except InvalidSubmissionError as exc:
            try:
                existing, headers = api.request_with_headers("repos/" + location)
                return existing, False, _enterprise_version(headers)
            except OperationError:
                raise exc from None
