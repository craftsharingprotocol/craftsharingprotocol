"""Store input parsing and workspace path labels."""

from urllib.parse import unquote, urlsplit

from csp_sdk.model.errors import CspError
from csp_sdk.model.identity import StoreUri, exact_store

GITHUB_HOST = "github.com"
HTTPS_SCHEME = "csp+https"


def parse_store_input(text: str) -> StoreUri:
    """Expand a bare GitHub repository input and validate the resulting SDK address."""
    value = text.strip()
    if not value:
        raise ValueError("Empty store URI")
    if ":" not in value:
        value = f"csp+https://{GITHUB_HOST}/{value}"
    try:
        return exact_store(StoreUri(value))
    except CspError as exc:
        raise ValueError(str(exc)) from exc


def https_store_input(value: str) -> str:
    """Turn a store's plain https URL into its csp+https StoreUri; leave other input unchanged.

    A trailing slash is dropped except on the host root. GitHub clone URLs end in
    ``.git``, which GitHub repository names never do, so only github.com loses it.
    """
    if value[:8].lower() != "https://":
        return value
    authority, separator, path = value[8:].partition("/")
    path = path.rstrip("/")
    if authority.lower() == GITHUB_HOST:
        path = path.removesuffix(".git")
    return f"csp+https://{authority}{separator}{path}"


def store_location(uri: StoreUri) -> str:
    """Host-qualified workspace label, preserving the addressed path."""
    return str(uri).split("://", 1)[1]


def store_host(uri: StoreUri) -> str:
    return urlsplit(str(uri)).hostname or ""


def store_path_segments(uri: StoreUri) -> list[str]:
    return [part for part in urlsplit(str(uri)).path.split("/") if part]


def store_slug(uri: StoreUri) -> str | None:
    parts = store_path_segments(uri)
    return "/".join(parts) if parts else None


def store_org(uri: StoreUri) -> str | None:
    parts = store_path_segments(uri)
    return parts[0] if uri.scheme == HTTPS_SCHEME and parts else None


def normalize_store_path(path: str) -> str:
    """Return *path* as a canonical absolute directory path without a trailing slash.

    Raises ``ValueError`` when it is relative or has an empty, ``.`` or ``..`` segment.
    """
    if not path.startswith("/"):
        raise ValueError(f"{path!r} must be an absolute path")
    parts = path.split("/")[1:]
    if parts and parts[-1] == "":
        parts = parts[:-1]
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"{path!r} must not have empty, '.' or '..' segments")
    return "/" + "/".join(parts)


def store_path(uri: StoreUri) -> str:
    """Return the decoded filesystem path of a store with no host, such as a csp+file store."""
    return unquote(urlsplit(str(uri)).path)


def path_covers(prefix: str, path: str) -> bool:
    """Whether *path* is *prefix* or lies beneath it, at a path boundary."""
    return prefix == "/" or path == prefix or path.startswith(prefix + "/")
