"""RFC 8089 syntax and local store identity normalization without filesystem access."""

import re
from ipaddress import IPv6Address
from urllib.parse import quote_from_bytes, unquote_to_bytes

from csp_sdk.model.errors import InvalidDataError

PCHAR = r"(?:[A-Za-z0-9._~!$&'()*+,;=:@-]|%[0-9A-Fa-f]{2})"
REG_NAME = r"(?:[A-Za-z0-9._~!$&'()*+,;=-]|%[0-9A-Fa-f]{2})*"
IP_LITERAL = r"\[[A-Za-z0-9:._~!$&'()*+,;=-]+\]"
IP_FUTURE = r"[vV][0-9A-Fa-f]+\.[A-Za-z0-9._~!$&'()*+,;=:-]+"
PATH = rf"/(?:{PCHAR}+(?:/{PCHAR}*)*)?"
FILE_URI = rf"(?i:csp\+file):(?://(?P<host>{REG_NAME}|{IP_LITERAL}))?(?P<path>{PATH})"


def canonical_path(path: str, *, file: bool = False) -> str:
    """Reject ambiguous path boundaries before canonicalizing individual segments."""
    parts = path.split("/")[1:]
    if path != "/" and any(not part or part in {".", ".."} for part in parts):
        raise InvalidDataError("StoreUri", "empty and dot path segments are forbidden")
    result = []
    for part in parts:
        decoded = unquote_to_bytes(part)
        if b"/" in decoded or b"\\" in decoded or b"\x00" in decoded or decoded in {b".", b".."}:
            raise InvalidDataError("StoreUri", "encoded separators, NUL and dot segments are forbidden")
        result.append(
            quote_from_bytes(decoded, safe="") if file else re.sub(r"%[0-9A-Fa-f]{2}", _canonical_escape, part)
        )
    return "/" + "/".join(result)


def _canonical_escape(match: re.Match[str]) -> str:
    char = chr(int(match[0][1:], 16))
    return char if char in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~" else match[0].upper()


def _compressed_ipv6(address: IPv6Address) -> str:
    """Compress to hexadecimal groups only.

    Recent Python patch releases print IPv4-mapped addresses in dotted form, so the standard library
    would give one store two identities across machines.
    """
    mapped = address.ipv4_mapped
    if mapped is None:
        return address.compressed
    packed = int(mapped)
    return f"::ffff:{packed >> 16:x}:{packed & 0xFFFF:x}"


def canonical_host(host: str) -> str:
    """Use an ASCII DNS host or a canonical IP literal without percent escapes."""
    if host.startswith("["):
        if re.fullmatch(IP_FUTURE, host[1:-1]):
            return host.lower()
        try:
            return f"[{_compressed_ipv6(IPv6Address(host[1:-1]))}]"
        except ValueError as exc:
            raise InvalidDataError("StoreUri", "invalid IP literal") from exc
    if re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?", host) is None:
        raise InvalidDataError("StoreUri", "expected an ASCII host without percent encoding")
    if any(not label or label.startswith("-") or label.endswith("-") for label in host.split(".")):
        raise InvalidDataError("StoreUri", "invalid host label")
    return host.lower()


def normalize_file_uri(value: str) -> str:
    """Validate file syntax and canonicalize local aliases while preserving path boundaries."""
    match = re.fullmatch(FILE_URI, value)
    if match is None:
        raise InvalidDataError("StoreUri", "invalid RFC 8089 file URI")
    host = canonical_host(match["host"]) if match["host"] else ""
    if host == "localhost":
        host = ""
    return "csp+file://" + host + canonical_path(match["path"], file=True)


H16 = r"[0-9A-Fa-f]{1,4}"
OCTET = r"(?:25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])"
IPV4 = rf"(?:{OCTET}\.){{3}}{OCTET}"
LS32 = rf"(?:{H16}:{H16}|{IPV4})"
_IPV6_PARTS = [rf"(?:{H16}:){{6}}{LS32}", rf"::(?:{H16}:){{5}}{LS32}"]
for _leading, _tail in enumerate(
    [rf"(?:{H16}:){{4}}{LS32}", rf"(?:{H16}:){{3}}{LS32}", rf"(?:{H16}:){{2}}{LS32}", rf"{H16}:{LS32}", LS32, H16, ""]
):
    _IPV6_PARTS.append(rf"(?:(?:{H16}:){{0,{_leading}}}{H16})?::{_tail}")
IPV6 = "(?:" + "|".join(_IPV6_PARTS) + ")"
HOST = rf"(?:{REG_NAME}|\[(?:{IPV6}|{IP_FUTURE})\])"
FILE_URI_PATTERN = rf"[cC][sS][pP]\+[fF][iI][lL][eE]:(?://{HOST})?{PATH}"
