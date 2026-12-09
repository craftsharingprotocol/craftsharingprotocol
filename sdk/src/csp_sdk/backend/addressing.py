"""Trusted local address semantics supplied by a backend implementation."""

import re
from collections.abc import Callable, Iterable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from ipaddress import ip_address
from typing import Protocol, TypeVar
from urllib.parse import urlsplit

from csp_sdk.errors import (
    ErrorReason,
    InvalidParameterError,
    OperationError,
    Resource,
    ResourceKind,
    UnsupportedSchemeError,
)
from csp_sdk.model._file_uri import HOST
from csp_sdk.model._uri_patterns import STORE_URI_PREFIX
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.identity import SEGMENT, StoreIdentity, StoreUri, exact_store, normalize_uri_scheme

SCOPE_PREFIX = (
    rf"(?:csp\+file://{HOST}/(?:{SEGMENT}/)*|csp\+https://(?=[^/:]){HOST}(?::[0-9]+)?/(?:{SEGMENT}/)*|"
    rf"csp\+[a-z][a-z0-9+.-]*://(?:{SEGMENT}/)*)"
)
T = TypeVar("T")


class BackendAddressing(Protocol):
    """Interpret backend locations without prescribing hosts, buckets or tenants."""

    @property
    def schemes(self) -> frozenset[str]:
        """Return the schemes accepted by this configured backend."""
        ...

    @property
    def scope(self) -> frozenset[str | StoreUri]:
        """Return canonical URI prefixes and exact StoreUris covering accepted store identities."""
        ...

    def validate_store(self, store: StoreUri) -> None:
        """Reject malformed addresses or locations outside the configured scope."""
        ...

    @property
    def store_identity(self) -> StoreIdentity:
        """Return a pure, idempotent store comparison function."""
        ...


def in_scope(store: StoreUri, scope: Iterable[str | StoreUri]) -> bool:
    """Match exact stores or canonical URI prefixes."""
    key = exact_store(store)
    remote_file = key.scheme == "csp+file" and not str(key).startswith("csp+file:///")
    return any(
        key == exact_store(item)
        if isinstance(item, StoreUri)
        else str(key).startswith(item) and not (remote_file and item == "csp+file://")
        for item in scope
    )


def canonical_scope(scope: str | StoreUri) -> str | StoreUri:
    """Normalize a trusted scope without applying backend location rules."""
    if isinstance(scope, StoreUri):
        return exact_store(scope)
    return next(iter(UriPrefixAddressing(scope).uri_prefixes))


def scopes_overlap(left: str | StoreUri, right: str | StoreUri) -> bool:
    """Detect an intersection without treating an exact store as a directory prefix."""
    return _scopes_intersect(canonical_scope(left), canonical_scope(right))


def _scopes_intersect(left: str | StoreUri, right: str | StoreUri) -> bool:
    if isinstance(left, StoreUri):
        return in_scope(left, (right,))
    if isinstance(right, StoreUri):
        return in_scope(right, (left,))
    return left.startswith(right) or right.startswith(left)


def validate_connection_scopes(connections: Mapping[str, T], *, addressing: Callable[[T], BackendAddressing]) -> None:
    """Require named, disjoint trusted scopes before opening or composing backends."""
    if not connections or any(not isinstance(name, str) or not name for name in connections):
        raise ValueError("connections require one or more nonempty names")
    scopes: dict[str | StoreUri, str] = {}
    for name, connection in connections.items():
        policy = addressing(connection)
        for prefix in policy.scope:
            if not isinstance(prefix, StoreUri) and (
                not isinstance(prefix, str) or re.fullmatch(SCOPE_PREFIX, prefix) is None
            ):
                raise ValueError(f"connection {name} declares an invalid scope prefix")
            canonical = canonical_scope(prefix)
            for other, owner in scopes.items():
                if owner != name and _scopes_intersect(canonical, other):
                    raise ValueError(f"connections {owner} and {name} have overlapping scopes")
            scopes[canonical] = name


def accepts_prefix(addressing: BackendAddressing, prefix: str) -> bool:
    """Report whether a store search prefix names one of the accepted schemes."""
    return normalize_uri_scheme(prefix).split("://", 1)[0] in addressing.schemes


def normalize_identity_prefix(value: str) -> str:
    """Validate an identity lookup prefix and normalize its scheme."""
    if not isinstance(value, str) or re.fullmatch(STORE_URI_PREFIX, value) is None:
        raise InvalidParameterError("expected a StoreUri prefix")
    return normalize_uri_scheme(value)


def identity_prefix_in_scope(prefix: str, scope: Iterable[str | StoreUri]) -> bool:
    """Match a validated identity prefix wholly inside a trusted scope."""
    scheme, location = prefix.split("://", 1)
    if scheme == "csp+https" and location and "/" not in location:
        prefix += "/"
    return any(
        prefix == str(root)
        if isinstance(root, StoreUri)
        else prefix.startswith(root) and (root != "csp+file://" or not location or location.startswith("/"))
        for root in scope
    )


def scope_mismatch() -> OperationError:
    """Reject a store that no trusted local registration accepts."""
    return UnsupportedSchemeError(
        "store has no matching trusted registration",
        reason=ErrorReason.BACKEND_SCOPE_MISMATCH,
        resource=Resource(kind=ResourceKind.STORE),
    )


@dataclass(frozen=True, init=False)
class UriPrefixAddressing:
    """Accept stores at or beneath explicitly configured URI path boundaries."""

    uri_prefixes: frozenset[str]
    store_identity: StoreIdentity = field(default=exact_store, repr=False)
    _scope: frozenset[str | StoreUri]

    def __init__(self, *uri_prefixes: str, store_identity: StoreIdentity = exact_store) -> None:
        if not uri_prefixes or any(
            not isinstance(prefix, str) or re.fullmatch(SCOPE_PREFIX, prefix) is None for prefix in uri_prefixes
        ):
            raise ValueError("addressing requires one or more canonical URI prefixes ending in '/'")
        prefixes: set[str] = set()
        scope: set[str | StoreUri] = set()
        for prefix in uri_prefixes:
            if prefix == f"{prefix.split(':', 1)[0]}://":
                prefixes.add(prefix)
                scope.add(prefix)
                continue
            try:
                base = prefix if urlsplit(prefix).path == "/" else prefix.removesuffix("/")
                canonical = str(exact_store(StoreUri(base))).removesuffix("/") + "/"
            except InvalidDataError as exc:
                raise ValueError(f"invalid URI prefix: {prefix!r}") from exc
            prefixes.add(canonical)
            scope.add(canonical)
            with suppress(InvalidDataError):
                scope.add(exact_store(StoreUri(canonical.removesuffix("/"))))
        object.__setattr__(self, "uri_prefixes", frozenset(prefixes))
        object.__setattr__(self, "store_identity", store_identity)
        object.__setattr__(self, "_scope", frozenset(scope))

    @property
    def schemes(self) -> frozenset[str]:
        """Derive supported schemes from the configured URI prefixes."""
        return frozenset(prefix.split(":", 1)[0] for prefix in self.uri_prefixes)

    @property
    def scope(self) -> frozenset[str | StoreUri]:
        """Include each prefix's location and descendants without neighboring paths."""
        return self._scope

    def validate_store(self, store: StoreUri) -> None:
        """Reject addresses outside the configured URI prefixes."""
        if store.scheme not in self.schemes:
            raise scope_mismatch()
        if not in_scope(store, self.scope):
            raise scope_mismatch()
        if store.scheme == "csp+https":
            host = urlsplit(str(store)).hostname or ""
            explicit_host = any(urlsplit(prefix).hostname == host for prefix in self.uri_prefixes)
            if not explicit_host:
                literal = False
                with suppress(ValueError):
                    ip_address(host)
                    literal = True
                if (
                    literal
                    or host == "localhost"
                    or host.endswith((".localhost", ".local", ".internal"))
                    or "." not in host
                ):
                    raise scope_mismatch()


@dataclass(frozen=True, init=False)
class StoreAddressing:
    """Accept only explicitly registered stores, including nested filesystem roots."""

    scope: frozenset[StoreUri]
    store_identity: StoreIdentity = field(default=exact_store, repr=False)

    def __init__(self, *stores: StoreUri) -> None:
        if not stores or any(not isinstance(store, StoreUri) for store in stores):
            raise ValueError("addressing requires one or more StoreUris")
        object.__setattr__(self, "scope", frozenset(exact_store(store) for store in stores))
        object.__setattr__(self, "store_identity", exact_store)

    @property
    def schemes(self) -> frozenset[str]:
        """Return the schemes used by the registered stores."""
        return frozenset(store.scheme for store in self.scope)

    def validate_store(self, store: StoreUri) -> None:
        """Reject every location outside the exact registration."""
        if exact_store(store) not in self.scope:
            raise scope_mismatch()
