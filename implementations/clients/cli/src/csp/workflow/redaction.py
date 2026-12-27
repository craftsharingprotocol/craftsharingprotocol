"""Deterministic local redaction of craft content before the clean and audit agents read it.

``csp craft clean`` and ``csp craft audit`` send what their agent reads to the model
provider. ``Redactor`` replaces known secret and private values with placeholders such
as ``⟦csp-host-1⟧`` and keeps the map in memory. ``restore`` puts back only the allowed
categories and fails on any other placeholder, so a redacted value is never published.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass
from typing import Any

#: Restorable when every destination is ``personal``, ``shared`` or ``organization``.
#: Secret categories are never restorable.
PRIVATE_CATEGORIES = frozenset({"email", "host", "ip"})
SECRET_CATEGORIES = frozenset({"key", "token", "credential", "user"})
ALL_CATEGORIES = PRIVATE_CATEGORIES | SECRET_CATEGORIES

_KEEPS_PRIVATE = frozenset({"personal", "shared", "organization"})
_PLACEHOLDER_BODY = r"csp-(?:" + "|".join(sorted(ALL_CATEGORIES)) + r")-\d+"
_PLACEHOLDER = re.compile(rf"⟦{_PLACEHOLDER_BODY}⟧?|{_PLACEHOLDER_BODY}⟧")


class RedactionError(RuntimeError):
    """A placeholder that may not be restored, or was never issued, is left in the content."""


def restorable(scopes: Iterable[str | None]) -> frozenset[str]:
    """Return the categories every one of *scopes* may keep. An unknown scope is treated as public."""
    return PRIVATE_CATEGORIES if all(scope in _KEEPS_PRIVATE for scope in scopes) else frozenset()


_CONSTANT = re.compile(r"[A-Z][A-Z0-9_]*")


def _is_reference(value: str) -> bool:
    """A preference token, variable, template, constant-style placeholder or earlier placeholder."""
    return value.startswith(("{{", "$", "<", "%")) or "⟦" in value or _CONSTANT.fullmatch(value) is not None


def _looks_secret(value: str) -> bool:
    """Skip words in prose such as ``Password: required`` and keep literal credentials."""
    return not _is_reference(value) and len(value) >= 6 and not value.isalpha()


_GENERIC_USERS = frozenset(
    {"default", "example", "guest", "me", "name", "public", "runner", "shared", "ubuntu", "user", "username", "you"}
)
_RESERVED_DOMAINS = frozenset({"example.com", "example.net", "example.org", "localhost"})
_RESERVED_SUFFIXES = (".example", ".test", ".invalid", ".localhost")
_DOCUMENTATION_NETS = tuple(
    ipaddress.ip_network(net) for net in ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24", "2001:db8::/32")
)


def _is_private_email(value: str) -> bool:
    local, _, domain = value.rpartition("@")
    domain = domain.lower()
    return local != "git" and domain not in _RESERVED_DOMAINS and not domain.endswith(_RESERVED_SUFFIXES)


def _is_private_ip(value: str) -> bool:
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return False
    return (
        address.is_private
        and not address.is_loopback
        and not address.is_unspecified
        and not any(address in net for net in _DOCUMENTATION_NETS)
    )


@dataclass(frozen=True)
class _Rule:
    category: str
    pattern: re.Pattern[str]
    keep: Callable[[str], bool]


_CREDENTIAL_KEY = r"[\w.-]*(?:password|passwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key)[\w.-]*"

# Applied in order. A later rule skips a value that an earlier rule already replaced.
_RULES = (
    _Rule(
        "key",
        re.compile(
            r"(?P<value>-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----.*?-----END (?:[A-Z0-9]+ )*PRIVATE KEY-----)",
            re.DOTALL,
        ),
        lambda value: True,
    ),
    _Rule(
        "token",
        re.compile(
            r"(?<![A-Za-z0-9_])(?P<value>"
            r"(?:AKIA|ASIA)[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,}|"
            r"glpat-[A-Za-z0-9_-]{20,}|xox[abprs]-[A-Za-z0-9-]{10,}|sk-(?:ant-)?[A-Za-z0-9_-]{20,}|"
            r"AIza[0-9A-Za-z_-]{35}|npm_[A-Za-z0-9]{36}|"
            r"eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"
            r")(?![A-Za-z0-9_])"
        ),
        lambda value: True,
    ),
    _Rule(
        "credential",
        re.compile(
            r"(?i)(?<![\w-])(?:(?:proxy-)?authorization|x-[\w-]*(?:token|key|secret)[\w-]*)[ \t]*:[ \t]*"
            r"(?:(?:bearer|basic|digest|token)[ \t]+)?(?P<value>[^\s\"'`\\,;]+)"
        ),
        _looks_secret,
    ),
    _Rule(
        "credential",
        re.compile(r"(?i)\b[a-z][a-z0-9+.-]*://(?P<value>[^\s/@:\"'<>]+:[^\s/@\"'<>]+)@"),
        lambda value: not _is_reference(value),
    ),
    _Rule(
        "credential",
        re.compile(r"(?<![\w-])(?:-u|--user)(?:[ \t]+|=)[\"']?(?P<value>[^\s\"':]+:[^\s\"']+)"),
        lambda value: not _is_reference(value),
    ),
    _Rule(
        "credential",
        re.compile(rf"(?i)(?<![\w.-]){_CREDENTIAL_KEY}[\"']?[ \t]*[:=][ \t]*[\"']?(?P<value>[^\s\"'`#,;)}}\]]+)"),
        _looks_secret,
    ),
    _Rule(
        "user",
        re.compile(r"(?:(?<![\w/])/Users/|(?<![\w/])/home/|\b[A-Za-z]:\\Users\\)(?P<value>[^/\\\s\"'`<>$]+)"),
        lambda value: value.lower() not in _GENERIC_USERS and not _is_reference(value),
    ),
    _Rule(
        "email",
        re.compile(
            r"(?<![\w.+-])(?P<value>[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,})(?![\w-])"
        ),
        _is_private_email,
    ),
    _Rule(
        "host",
        re.compile(
            r"(?i)(?<![\w.-])(?P<value>(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+(?:internal|corp|lan|intranet|home\.arpa))"
            r"(?![\w-]|\.[a-z0-9])"
        ),
        lambda value: True,
    ),
    _Rule(
        "ip",
        re.compile(
            r"(?<![\w:.%])(?P<value>(?:[0-9A-Fa-f]{0,4}:){2,7}"
            r"(?:[0-9A-Fa-f]{1,4}|(?:\d{1,3}\.){3}\d{1,3})?(?:%[\w.-]+)?)(?![\w:%]|\.\w)"
        ),
        _is_private_ip,
    ),
    _Rule(
        "ip",
        re.compile(r"(?<![\d.])(?P<value>(?:\d{1,3}\.){3}\d{1,3})(?!\d|\.\d)"),
        _is_private_ip,
    ),
)


class Redactor:
    """Replace secret and private values with placeholders, and put back the allowed ones.

    One value gets one placeholder, numbered per category in first-seen order, so the same
    content always redacts the same way.
    """

    def __init__(self) -> None:
        self._placeholders: dict[tuple[str, str], str] = {}
        self._values: dict[str, tuple[str, str]] = {}
        self._counts: dict[str, int] = {}

    def redact(self, text: str) -> str:
        """Return *text* with every matched value replaced by its placeholder."""
        for rule in _RULES:
            text = rule.pattern.sub(lambda match, rule=rule: self._replace(rule, match), text)
        return text

    def redact_data(self, value: Any) -> Any:
        """Redact every string in a YAML-like structure. Mapping keys are left unchanged."""
        return _walk(value, self.redact)

    def restore(self, text: str, *, where: str, categories: Collection[str]) -> str:
        """Put back the values in *categories*. Raise ``RedactionError`` for any other placeholder left."""

        def put_back(match: re.Match[str]) -> str:
            entry = self._values.get(match.group(0))
            if entry is None:
                raise RedactionError(f"the clean agent changed or invented the placeholder {match.group(0)} in {where}")
            category, value = entry
            if category not in categories:
                raise RedactionError(
                    f"the clean agent kept {match.group(0)} in {where}, a redacted {category} value "
                    "that the destinations' readers may not see"
                )
            return value

        return _PLACEHOLDER.sub(put_back, text)

    def restore_data(self, value: Any, *, where: str, categories: Collection[str]) -> Any:
        """Restore every string in a YAML-like structure, as ``restore`` does."""
        return _walk(value, lambda text: self.restore(text, where=where, categories=categories))

    def count_redactions(self, text: str) -> dict[str, int]:
        """Count the placeholders this redactor issued that occur in *text*, by category."""
        counts: dict[str, int] = {}
        for placeholder in _PLACEHOLDER.findall(text):
            if entry := self._values.get(placeholder):
                counts[entry[0]] = counts.get(entry[0], 0) + 1
        return counts

    def _replace(self, rule: _Rule, match: re.Match[str]) -> str:
        value = match.group("value")
        if not rule.keep(value):
            return match.group(0)
        start, end = match.start("value") - match.start(), match.end("value") - match.start()
        return match.group(0)[:start] + self._placeholder(rule.category, value) + match.group(0)[end:]

    def _placeholder(self, category: str, value: str) -> str:
        placeholder = self._placeholders.get((category, value))
        if placeholder is None:
            self._counts[category] = self._counts.get(category, 0) + 1
            placeholder = f"⟦csp-{category}-{self._counts[category]}⟧"
            self._placeholders[(category, value)] = placeholder
            self._values[placeholder] = (category, value)
        return placeholder


def _walk(value: Any, change: Callable[[str], str]) -> Any:
    if isinstance(value, str):
        return change(value)
    if isinstance(value, list):
        return [_walk(item, change) for item in value]
    if isinstance(value, dict):
        return {key: _walk(item, change) for key, item in value.items()}
    return value
