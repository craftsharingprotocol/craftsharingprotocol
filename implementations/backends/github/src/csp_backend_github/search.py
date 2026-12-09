"""Search stores within the configured GitHub registration."""

import json
import re
from collections.abc import Callable
from dataclasses import replace
from http import HTTPStatus
from urllib.parse import quote

from csp_sdk.backend import MetadataMatch, StoreSearchHit, StoreSearchQuery, StoreSearchRequest
from csp_sdk.errors import ErrorReason, InvalidParameterError, NotFoundError, OperationError, UnavailableError
from csp_sdk.model.errors import CspError
from csp_sdk.model.identity import StoreUri
from csp_sdk.model.store import ROOT, STORE_METADATA_FILENAME
from csp_sdk.toolbox.cache import ProjectionCache
from csp_sdk.toolbox.literal_search import store_match

from csp_backend_github.addressing import GitHubLocation
from csp_backend_github.errors import GitHubReason, detail
from csp_backend_github.repository import Repository

MAX_STORE_SEARCH_RESULTS = 1000
STORE_SEARCH_CACHE_SECONDS = 60
STORE_SEARCH_CACHE_ENTRIES = 32
STORE_SEARCH_CACHE_BYTES = 4 * 1024 * 1024
SEARCH_PAGE_SIZE = 100
METADATA_PATH = ROOT + STORE_METADATA_FILENAME


class GitHubStoreSearch:
    """Find metadata-file candidates with bounded reuse for the current credential."""

    def __init__(
        self,
        repository: Repository,
        cache: ProjectionCache[tuple[StoreSearchHit, ...]] | None,
        clock: Callable[[], float],
    ) -> None:
        self.repository = repository
        self.cache, self.clock = cache, clock

    def search_stores(self, request: StoreSearchRequest) -> tuple[StoreSearchHit, ...]:
        """Return a stable, bounded set of store candidates.

        Candidates use canonical CSP HTTPS locations. A
        prefix for another host is rejected with reason `backend_scope_mismatch`.
        """
        prefix = request.store_uri_prefix
        addressing = self.repository.addressing
        owner = self._prefix_owner(addressing.store_search_prefix(self.repository.host, prefix))
        with self.repository.api.read_scope():
            stores = []
            for hit in sorted(self._listing(owner=owner, query=request.query), key=lambda hit: str(hit.store_uri)):
                rendered = str(addressing.parse(hit.store_uri).uri())
                if prefix is not None and not rendered.startswith(prefix):
                    continue
                stores.append(replace(hit, store_uri=StoreUri(rendered)))
                if len(stores) == request.limit:
                    break
            return tuple(stores)

    def _prefix_owner(self, prefix: str | None) -> str | None:
        if prefix is None:
            return None
        root = self.repository.addressing.root(self.repository.host)
        canonical = prefix.lower()
        if not (canonical.startswith(root) or root.startswith(canonical)):
            raise InvalidParameterError(
                "prefix must use this registration's scheme and host",
                reason=ErrorReason.BACKEND_SCOPE_MISMATCH,
                parameter="/store_uri_prefix",
            )
        suffix = canonical[len(root) :] if canonical.startswith(root) else ""
        owner, separator, _ = suffix.partition("/")
        if not separator:
            return None
        if re.fullmatch(r"[a-z0-9][a-z0-9-]*", owner) is None:
            raise InvalidParameterError(
                "invalid GitHub owner in store URI prefix",
                reason=ErrorReason.INVALID_STORE_URI,
                parameter="/store_uri_prefix",
            )
        return owner

    def store_uris(self, *, owner: str | None = None, query: StoreSearchQuery | None = None) -> tuple[StoreUri, ...]:
        """Return candidate addresses for default Craft search scope."""
        return tuple(hit.store_uri for hit in self._listing(owner=owner, query=query))

    def _listing(
        self, *, owner: str | None = None, query: StoreSearchQuery | None = None
    ) -> tuple[StoreSearchHit, ...]:
        """Reuse candidate listings for up to one minute within the current credential."""
        with self.repository.api.read_scope():
            cache, credential = self.cache, self.repository.api.credential_key()
            if cache is None or credential is None:
                return self._search(owner, query)
            # Time windows bound staleness without duplicating the SDK's cache ownership.
            window = int(self.clock() // STORE_SEARCH_CACHE_SECONDS)
            key = json.dumps(
                (self.repository.host, credential, owner, query.text if query is not None else None, window)
            )

            def load() -> tuple[tuple[StoreSearchHit, ...], int]:
                stores = self._search(owner, query)
                return stores, sum(
                    len(str(hit.store_uri).encode())
                    + len(hit.browser_url or "")
                    + (len(hit.match.field.encode()) + len(hit.match.text.encode()) if hit.match is not None else 0)
                    for hit in stores
                )

            return cache.memoize(key, load)

    def _search(self, owner: str | None, text: StoreSearchQuery | None = None) -> tuple[StoreSearchHit, ...]:
        query = f"filename:{STORE_METADATA_FILENAME} path:{ROOT.rstrip('/')}" + (f" user:{owner}" if owner else "")
        if text is not None:
            terms = " ".join(json.dumps(term, ensure_ascii=False) for term in text.text.split())
            query = f"{terms} in:file {query}"
        stores: dict[StoreUri, StoreSearchHit] = {}
        seen = 0
        incomplete = detail(GitHubReason.STORE_SEARCH_INDEX_INCOMPLETE)
        for page in range(1, MAX_STORE_SEARCH_RESULTS // SEARCH_PAGE_SIZE + 1):
            try:
                result = self.repository.api.request(
                    f"search/code?q={quote(query)}&per_page={SEARCH_PAGE_SIZE}&page={page}"
                )
            except NotFoundError as exc:
                # Store search names no resource, so an absent index means the host cannot list stores now.
                raise UnavailableError(
                    "host store search index is unavailable",
                    backend=detail(GitHubReason.HTTP_ERROR, httpStatus=HTTPStatus.NOT_FOUND.value),
                ) from exc
            count, items = result.get("total_count"), result.get("items")
            if (
                result.get("incomplete_results")
                or type(count) is not int
                or not 0 <= count <= MAX_STORE_SEARCH_RESULTS
                or not isinstance(items, list)
                or len(items) > SEARCH_PAGE_SIZE
            ):
                raise UnavailableError("host store search index is incomplete", backend=incomplete)
            for item in items:
                candidate = self._candidate(item, text)
                if candidate is not None:
                    stores.setdefault(candidate.store_uri, candidate)
            seen += len(items)
            if seen >= count:
                break
            if not items:
                break
        if seen < count:
            raise UnavailableError("host store search index is incomplete", backend=incomplete)
        return tuple(stores.values())

    def _candidate(self, item: object, query: StoreSearchQuery | None) -> StoreSearchHit | None:
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            raise UnavailableError("host returned an invalid store search candidate")
        if item["path"] != METADATA_PATH:
            return None
        repository = item.get("repository")
        if not isinstance(repository, dict) or not isinstance(repository.get("full_name"), str):
            raise UnavailableError("host returned an invalid store search candidate")
        try:
            location = GitHubLocation(self.repository.host, repository["full_name"].lower())
            uri = self.repository.canonical(location.uri())
        except (OperationError, CspError, ValueError) as exc:
            raise UnavailableError("host returned an invalid store search candidate") from exc
        match = self._match(item, query) if query is not None else None
        url = repository.get("html_url")
        browser_url = (
            url
            if isinstance(url, str) and url.startswith("https://") and url.isascii() and url.lower() == location.url()
            else None
        )
        return StoreSearchHit(uri, match, browser_url)

    @staticmethod
    def _match(item: dict, query: StoreSearchQuery) -> MetadataMatch | None:
        fragments = item.get("text_matches", [])
        if not isinstance(fragments, list):
            raise UnavailableError("host returned invalid search evidence")
        for fragment in fragments:
            if not isinstance(fragment, dict):
                raise UnavailableError("host returned invalid search evidence")
            if fragment.get("property") != "content":
                continue
            text, matches = fragment.get("fragment"), fragment.get("matches", [])
            if not isinstance(text, str) or not isinstance(matches, list):
                raise UnavailableError("host returned invalid search evidence")
            try:
                text.encode("utf-8")
            except UnicodeError as exc:
                raise UnavailableError("host returned invalid search evidence") from exc
            terms = []
            for match in matches:
                if not isinstance(match, dict) or not isinstance(match.get("text"), str):
                    raise UnavailableError("host returned invalid search evidence")
                terms.append(match["text"])
            if evidence := store_match(text, terms or query.text.split()):
                return evidence
        return None
