"""Location and TypeID UUIDv4 identity rules."""

import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Self
from urllib.parse import urlsplit
from uuid import uuid4

from pydantic import GetCoreSchemaHandler
from pydantic_core import CoreSchema, core_schema

from csp_sdk.model._file_uri import FILE_URI_PATTERN, HOST, PATH, canonical_host, canonical_path, normalize_file_uri
from csp_sdk.model.errors import InvalidDataError

MAX_EXTENSION_DOMAIN_LENGTH = 253
MAX_EXTENSION_NAME_LENGTH = 63
ALPHABET = "0123456789abcdefghjkmnpqrstvwxyz"
HTTPS_PORT = 443
NAME = r"[a-z][a-z0-9]*(-[a-z0-9]+)*(__[a-z][a-z0-9]*(-[a-z0-9]+)*)?"
DIGEST = r"sha256:[0-9a-f]{64}"
_USER_SEGMENT = r"[^/\x00-\x20\x7f\x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+"
USER_URI = rf"{_USER_SEGMENT}/{_USER_SEGMENT}"
_DNS_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
EXTENSION = rf"{_DNS_LABEL}(?:\.{_DNS_LABEL})*/[A-Za-z0-9](?:[-A-Za-z0-9_.]*[A-Za-z0-9])?"
SEGMENT = r"(?:[A-Za-z0-9._~!$&'()*+,;=:@-]|%[0-9A-Fa-f]{2})+"
# UUIDv4 version and RFC 4122 variant bits constrain Base32 digits 10 and 13.
CRAFT_ID = rf"craft_[0-7][{ALPHABET}]{{9}}[89][{ALPHABET}]{{2}}[89abrstv][{ALPHABET}]{{12}}"
CSP_PREFIX = r"[cC][sS][pP]\+"
HTTPS_SCHEME = rf"{CSP_PREFIX}[hH][tT][tT][pP][sS]"
HTTPS_URI = rf"{HTTPS_SCHEME}://(?=[^/:]){HOST}(?::[0-9]+)?{PATH}"
STORE_URI = (
    rf"(?:{FILE_URI_PATTERN}|{HTTPS_URI}|"
    rf"(?!{CSP_PREFIX}(?:[fF][iI][lL][eE]|[hH][tT][tT][pP][sS]):)"
    rf"{CSP_PREFIX}[A-Za-z][A-Za-z0-9+.-]*://(?:{SEGMENT})?(?:/(?:{SEGMENT})?)+)"
)
UNPINNED_CRAFT_URI = rf"{STORE_URI}#{CRAFT_ID}"
PINNED_CRAFT_URI = rf"{UNPINNED_CRAFT_URI}@{DIGEST}"
CRAFT_URI = rf"{UNPINNED_CRAFT_URI}(?:@{DIGEST})?"


def matches(value: str, pattern: str, path: str = "value", *, show_pattern: bool = False) -> str:
    """Require a complete pattern match or raise a path-specific validation error."""
    if not isinstance(value, str) or re.fullmatch(pattern, value) is None:
        raise InvalidDataError(path, f"must fully match {pattern}" if show_pattern else "invalid syntax")
    return value


def craft_id(value: str) -> str:
    """Validate a canonical TypeID encoding of an RFC 4122 variant UUIDv4."""
    return matches(value, CRAFT_ID, "craft_id")


class UserUri(str):
    """A validated host/username identity claim with case-preserving string semantics."""

    __slots__ = ()

    def __new__(cls, value: str) -> Self:
        """Validate the canonical spelling before constructing the identity."""
        matches(value, USER_URI, "UserUri")
        return super().__new__(cls, value)

    @property
    def host(self) -> str:
        """Return the identity host without normalizing it."""
        return self.partition("/")[0]

    @property
    def username(self) -> str:
        """Return the exact account spelling claimed by this identity."""
        return self.partition("/")[2]

    @classmethod
    def __get_pydantic_core_schema__(cls, _source: object, _handler: GetCoreSchemaHandler) -> CoreSchema:
        string = core_schema.str_schema(strict=True, pattern=re.compile(rf"^{USER_URI}(?![\s\S])"))
        return core_schema.no_info_after_validator_function(
            cls, string, serialization=core_schema.plain_serializer_function_ser_schema(str, return_schema=string)
        )


def new_craft_id() -> str:
    """Generate a random UUIDv4 identity in the canonical craft TypeID format."""
    number = uuid4().int
    chars = []
    for _ in range(26):
        chars.append(ALPHABET[number & 31])
        number >>= 5
    return "craft_" + "".join(reversed(chars))


def extension(value: str) -> str:
    """Validate a namespaced extension identifier and its component lengths."""
    matches(value, EXTENSION, "extension")
    domain, name = value.split("/")
    if len(domain) > MAX_EXTENSION_DOMAIN_LENGTH or len(name) > MAX_EXTENSION_NAME_LENGTH:
        raise InvalidDataError("extension", "domain or name is too long")
    return value


@dataclass(frozen=True, order=True)
class StoreUri:
    """A store location with canonical local file identities and opaque unknown schemes."""

    value: str

    def __post_init__(self) -> None:
        if isinstance(self.value, str) and self.scheme == "csp+file":
            object.__setattr__(self, "value", normalize_file_uri(self.value))
            return
        matches(self.value, STORE_URI, "StoreUri")
        if self.scheme == "csp+https":
            location = urlsplit(self.value)
            host = location.netloc
            authority = canonical_host(host[: host.index("]") + 1] if host.startswith("[") else host.split(":")[0])
            try:
                port = location.port
            except ValueError as exc:
                raise InvalidDataError("StoreUri", "invalid HTTPS port") from exc
            if port == 0:
                raise InvalidDataError("StoreUri", "invalid HTTPS port")
            if port is not None and port != HTTPS_PORT:
                authority += f":{port}"
            object.__setattr__(self, "value", "csp+https://" + authority + canonical_path(location.path))

    @classmethod
    def from_path(cls, path: Path) -> Self:
        """Address an absolute local directory without resolving filesystem links."""
        return cls("csp+" + path.as_uri())

    @property
    def scheme(self) -> str:
        """Return the canonical CSP resource scheme without interpreting its location."""
        return self.value.split(":", 1)[0].lower()

    def __str__(self) -> str:
        return self.value


StoreIdentity = Callable[[StoreUri], StoreUri]


def normalize_uri_scheme(value: str) -> str:
    """Lowercase a URI's scheme without interpreting its location."""
    scheme, separator, location = value.partition(":")
    return scheme.lower() + separator + location


def exact_store(store: StoreUri) -> StoreUri:
    """Compare schemes and HTTPS authorities without case, preserving paths."""
    value = normalize_uri_scheme(str(store))
    if store.scheme == "csp+https":
        authority, separator, path = value.removeprefix("csp+https://").partition("/")
        value = "csp+https://" + authority.lower() + separator + path
    return store if value == str(store) else StoreUri(value)


@dataclass(frozen=True)
class CraftUri:
    """A store-scoped craft identity with an optional pinned revision digest."""

    store: StoreUri
    id: str
    digest: str | None = None

    def __post_init__(self) -> None:
        craft_id(self.id)
        if self.digest is not None:
            matches(self.digest, DIGEST, "digest")

    @classmethod
    def parse(cls, value: str) -> Self:
        """Parse a craft address while validating its store, typed identity, and optional digest."""
        store, separator, fragment = value.partition("#")
        if not separator:
            raise InvalidDataError("CraftUri", "missing typed ID fragment")
        identity, pinned, digest = fragment.partition("@")
        return cls(StoreUri(store), identity, digest if pinned else None)

    def __str__(self) -> str:
        return f"{self.store}#{self.id}" + (f"@{self.digest}" if self.digest else "")


def craft_identity(uri: CraftUri, store_identity: StoreIdentity = exact_store) -> CraftUri:
    """Derive a comparison key without changing the original address."""
    return CraftUri(store_identity(uri.store), uri.id, uri.digest)
