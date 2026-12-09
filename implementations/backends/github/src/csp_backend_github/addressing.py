"""GitHub address forms, configured host scope and store comparison keys."""

from dataclasses import dataclass
from urllib.parse import quote

from csp_sdk.errors import (
    ErrorReason,
    InvalidParameterError,
    InvalidParameterReason,
    Resource,
    ResourceKind,
)
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.identity import StoreIdentity, StoreUri, matches

HOST = r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?"


@dataclass(frozen=True)
class GitHubLocation:
    """A parsed repository location independent of its input address form."""

    host: str
    repository: str

    def uri(self) -> StoreUri:
        """Render the configured host as a CSP HTTPS location."""
        return StoreUri(_root(self.host) + self.repository)

    def url(self, path: str = "") -> str:
        """Address a repository page on the configured GitHub host."""
        return f"https://{self.host}/{self.repository}" + ("/" + quote(path, safe="/") if path else "")


def _root(host: str) -> str:
    return f"csp+https://{host}/"


def _reject(reason: InvalidParameterReason, *, parameter: str | None = None) -> InvalidParameterError:
    return InvalidParameterError(
        "invalid or unsupported GitHub store address for this registered backend",
        reason=reason,
        parameter=parameter,
        resource=Resource(kind=ResourceKind.STORE),
    )


def _parse(store: StoreUri) -> GitHubLocation:
    if store.scheme != "csp+https":
        raise _reject(ErrorReason.BACKEND_SCOPE_MISMATCH)
    host, *parts = str(store).split("://", 1)[1].split("/")
    try:
        matches(host.lower(), HOST, "GitHub host")
        location = "/".join(parts)
        matches(location, r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+", "GitHub repository")
        if parts[-1] in {".", ".."}:
            raise ValueError("invalid repository")
    except (InvalidDataError, ValueError) as exc:
        raise _reject(ErrorReason.INVALID_STORE_URI) from exc
    return GitHubLocation(host.lower(), location.lower())


def store_identity(store: StoreUri) -> StoreUri:
    """Compare GitHub locations without case while preserving other address schemes."""
    if store.scheme != "csp+https":
        return store
    return StoreUri(str(store).lower())


@dataclass(frozen=True, init=False)
class GitHubAddressing:
    """Declare valid scheme and host combinations for one configured backend."""

    hosts: frozenset[str]

    def __init__(self, host: str = "github.com", *hosts: str) -> None:
        hosts = (host, *hosts)
        if any(not isinstance(host, str) for host in hosts):
            raise ValueError("GitHub addressing requires valid hosts")
        try:
            for configured_host in hosts:
                matches(configured_host.lower(), HOST, "GitHub host")
        except InvalidDataError as exc:
            raise ValueError("GitHub addressing requires valid hosts") from exc
        object.__setattr__(self, "hosts", frozenset(host.lower() for host in hosts))

    @property
    def schemes(self) -> frozenset[str]:
        """Accept CSP HTTPS addresses on the configured hosts."""
        return frozenset({"csp+https"})

    @property
    def scope(self) -> frozenset[str]:
        """Contain each configured host's canonical repository root."""
        return frozenset(_root(host) for host in self.hosts)

    @property
    def store_identity(self) -> StoreIdentity:
        """Return comparison semantics independently of the configured host scope."""
        return store_identity

    def parse(self, store: StoreUri) -> GitHubLocation:
        """Select an already configured host before any repository access."""
        location = _parse(store)
        if location.host not in self.hosts:
            raise _reject(ErrorReason.BACKEND_SCOPE_MISMATCH)
        return location

    def validate_store(self, store: StoreUri) -> None:
        """Require GitHub syntax and membership in the configured host scope."""
        self.parse(store)

    def root(self, host: str) -> str:
        """Render a CSP HTTPS prefix for a configured host."""
        host = host.lower()
        if host not in self.hosts:
            raise _reject(ErrorReason.BACKEND_SCOPE_MISMATCH)
        return _root(host)

    def store_search_prefix(self, host: str, prefix: str | None) -> str | None:
        """Translate a literal prefix for the selected repository host."""
        if prefix is None:
            return None
        root = self.root(host)
        if not (prefix.lower().startswith(root) or root.startswith(prefix.lower())):
            raise _reject(ErrorReason.BACKEND_SCOPE_MISMATCH, parameter="/store_uri_prefix")
        suffix = prefix[len(root) :] if prefix.lower().startswith(root) else ""
        return self.root(host) + suffix
