"""Search matching, bounded evidence and result selection."""

import json
import re
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from itertools import islice

from csp_sdk.backend.search import (
    MAX_EXCERPT_CHARS,
    MAX_MATCHES,
    MAX_STORE_MATCH_FIELD_CHARS,
    MAX_TEXT_BYTES,
    SEARCH_METADATA_FIELDS,
    ContentMatch,
    ContentSkipReason,
    MetadataMatch,
    SearchAccumulator,
    SearchHit,
    SearchRequest,
    SearchResult,
    SkippedContent,
)
from csp_sdk.errors import ErrorReason, InvalidParameterError
from csp_sdk.model.catalog import SearchEntry, search_summary
from csp_sdk.model.craft_document import CRAFT_DOCUMENT_FILENAME, split_craft_document
from csp_sdk.model.documents import load
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.identity import CraftUri, StoreIdentity, exact_store
from csp_sdk.model.revision import CRAFT_MANIFEST_FILENAME, File, VerifiedRevision, inspect_manifest

TEXT_MEDIA_TYPES = frozenset({"application/json", "application/xml", "application/yaml", "application/javascript"})


def store_match(text: str, terms: Sequence[str]) -> MetadataMatch | None:
    """Extract one bounded value or preserve an unattributed native fragment."""
    needles = tuple(term.casefold() for term in terms if term.strip())

    for field, value in _store_values(text):
        if (
            not 1 <= len(field) <= MAX_STORE_MATCH_FIELD_CHARS
            or not field.strip()
            or not isinstance(value, str)
            or not any(term in value.casefold() for term in needles)
        ):
            continue
        try:
            value.encode("utf-8")
            field.encode("utf-8")
        except UnicodeError:
            continue
        excerpt = _store_excerpt(value, needles)
        if excerpt:
            return MetadataMatch(field, excerpt)
    excerpt = _store_excerpt(text, needles)
    return MetadataMatch("metadata", excerpt) if excerpt else None


def _store_values(text: str) -> Iterator[tuple[str, object]]:
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        data = None
    if isinstance(data, dict):
        for field, value in data.items():
            if isinstance(value, dict):
                yield from ((f"{field}.{key}", child) for key, child in value.items())
            else:
                yield from ((field, child) for child in (value if isinstance(value, list) else [value]))
    else:
        # These keys are unique in store metadata. Partial JSON cannot distinguish
        # a top-level name or URI from a curator member with the same key.
        for candidate in re.finditer(r'(?:^|[{,\n])[ \t]*"(description|guidelines|tags)"\s*:\s*', text):
            try:
                value, _ = json.JSONDecoder().raw_decode(text[candidate.end() :])
            except (ValueError, RecursionError):
                continue
            yield from ((candidate[1], child) for child in (value if isinstance(value, list) else [value]))


def _store_excerpt(text: str, terms: Sequence[str]) -> str:
    folded = text.casefold()
    position = min((folded.index(term) for term in terms if term in folded), default=0)
    offset = 0
    for index, char in enumerate(text):
        if offset >= position:
            position = index
            break
        offset += len(char.casefold())
    left, right = 0, len(text)
    for boundary in re.finditer(r"[.!?](?:\s+|$)", text):
        if boundary.end() <= position:
            left = boundary.end()
        else:
            right = boundary.end()
            break
    if right - left > MAX_EXCERPT_CHARS:
        left = max(0, position - MAX_EXCERPT_CHARS // 4)
        right = left + MAX_EXCERPT_CHARS
    return text[left:right].strip()


@dataclass(frozen=True)
class PreparedFile:
    """Decoded payload lines or an explicit reason the file cannot be searched."""

    path: str
    lines: tuple[str, ...]
    folded: tuple[str, ...]
    reason: ContentSkipReason | None = None
    start_line: int = 1


@dataclass(frozen=True)
class PreparedContent:
    """Reusable searchable text bound to one verified Craft revision."""

    digest: str
    identity: str
    files: tuple[PreparedFile, ...]


def prepare_content(revision: VerifiedRevision) -> PreparedContent:
    """Decode searchable files once while preserving exact source lines and omissions."""
    manifest = inspect_manifest(revision.files.get(CRAFT_MANIFEST_FILENAME), revision.digest)
    prepared = tuple(
        prepare_file(file, manifest.files[file.path].media_type)
        for file in sorted(revision.files.files, key=lambda file: file.path)
        if file.path != CRAFT_MANIFEST_FILENAME
    )
    return PreparedContent(revision.digest, revision.metadata.id, prepared)


def prepare_file(file: File, media_type: str) -> PreparedFile:
    """Decode one integrity-verified payload with the search omission rules."""
    media_type = media_type.split(";", 1)[0].strip().lower()
    reason = None
    lines: tuple[str, ...] = ()
    start_line = 1
    if not (media_type.startswith("text/") or media_type in TEXT_MEDIA_TYPES):
        reason = "unsupported_media_type"
    elif len(file.content) > MAX_TEXT_BYTES:
        reason = "file_too_large"
    else:
        try:
            text = file.content.decode("utf-8")
            if file.path == CRAFT_DOCUMENT_FILENAME:
                _, text, start_line = split_craft_document(file.content)
            lines = tuple(text.split("\n"))
        except UnicodeError:
            reason = "invalid_utf8"
    return PreparedFile(file.path, lines, tuple(line.casefold() for line in lines), reason, start_line)


class LiteralSearch:
    """Search independent metadata values and payload lines without storage access."""

    def __init__(self, request: SearchRequest) -> None:
        self.request = request
        self.query = request.query
        self.needles = () if self.query is None else self.query.terms()

    def _fold(self, text: str) -> str:
        return text if self.query is not None and self.query.case_sensitive else text.casefold()

    def scan_entries(
        self,
        entries: Iterable[SearchEntry],
        content: Callable[[SearchEntry], PreparedContent | VerifiedRevision],
        *,
        store_identity: StoreIdentity = exact_store,
    ) -> SearchAccumulator:
        """Scan a complete store with lazy verified content and common result selection."""
        results = SearchAccumulator(self.request.limit, query=self.query, store_identity=store_identity)
        for entry in entries:
            if not self.eligible(entry):
                continue
            revision = content(entry) if self.query is not None and self.request.target != "metadata" else None
            results.add(*self.scan(entry, revision))
        return results

    def eligible(self, entry: SearchEntry) -> bool:
        """Apply exact filters and default revision revocation before reading payloads."""
        if self.request.craft_id is not None and entry.uri.id != self.request.craft_id:
            return False
        data = load(entry.raw, "catalog entry")
        return not data["default_revision_revoked"] and all(
            value is None or value in data.get(name, [])
            for name, value in (
                ("authors", self.request.author),
                ("kinds", self.request.kind),
                ("tags", self.request.tag),
            )
        )

    def scan(
        self, entry: SearchEntry, revision: VerifiedRevision | PreparedContent | None = None
    ) -> tuple[SearchHit | None, tuple[SkippedContent, ...]]:
        """Collect bounded evidence while examining the complete supplied text scope."""
        if not self.eligible(entry):
            return None, ()
        if self.query is None:
            return SearchHit(search_summary(entry)), ()
        evidence: list[MetadataMatch | ContentMatch] = []
        skipped: list[SkippedContent] = []
        if self.request.target != "content":
            evidence.extend(islice(self._metadata(entry), MAX_MATCHES + 1))
        if self.request.target != "metadata":
            content = prepare_content(revision) if isinstance(revision, VerifiedRevision) else revision
            if content is None or content.digest != entry.default_revision_digest or content.identity != entry.uri.id:
                raise InvalidDataError("search", "content search requires the selected verified revision")
            skipped = self._content(entry, content, evidence)
        hit = (
            SearchHit(search_summary(entry), tuple(evidence[:MAX_MATCHES]), len(evidence) > MAX_MATCHES)
            if evidence
            else None
        )
        return hit, tuple(skipped)

    def _metadata(self, entry: SearchEntry) -> Iterator[MetadataMatch]:
        data = load(entry.raw, "catalog entry")
        for name in SEARCH_METADATA_FIELDS:
            value = entry.name if name == "name" else data.get(name, [])
            values = [value] if isinstance(value, str) else value
            for text in values:
                folded = self._fold(text)
                if any(needle in folded for needle in self.needles):
                    yield MetadataMatch(name, self._clip(text))

    def _content(
        self, entry: SearchEntry, content: PreparedContent, evidence: list[MetadataMatch | ContentMatch]
    ) -> list[SkippedContent]:
        pinned = CraftUri(entry.uri.store, entry.uri.id, entry.default_revision_digest)
        skipped = []
        for file in content.files:
            if file.reason is not None:
                skipped.append(SkippedContent(pinned, file.path, file.reason))
                continue
            candidates = file.lines if self.query is not None and self.query.case_sensitive else file.folded
            for index, (line, candidate) in enumerate(zip(file.lines, candidates, strict=True)):
                if len(evidence) <= MAX_MATCHES and any(needle in candidate for needle in self.needles):
                    evidence.append(
                        ContentMatch(file.path, index + file.start_line, index + file.start_line, self._clip(line))
                    )
        return skipped

    def _position(self, text: str) -> int:
        folded_text = self._fold(text)
        position = min(folded_text.index(needle) for needle in self.needles if needle in folded_text)
        if self.query is not None and self.query.case_sensitive:
            return position
        folded = 0
        for index, char in enumerate(text):
            folded += len(char.casefold())
            if folded > position:
                return index
        return 0

    def _clip(self, text: str) -> str:
        start = max(0, self._position(text) - MAX_EXCERPT_CHARS // 4)
        return text[start : start + MAX_EXCERPT_CHARS]


def metadata_search(
    entries: Iterable[SearchEntry], request: SearchRequest, *, store_identity: StoreIdentity = exact_store
) -> SearchResult:
    """Search complete catalog summaries by metadata only, for backends without content search."""
    if request.target != "metadata" and request.query is not None:
        raise InvalidParameterError("content search is not supported", reason=ErrorReason.INVALID_CHOICE)
    selected = (entry for entry in entries if request.stores is None or entry.uri.store in request.stores)

    def unsupported(_entry: SearchEntry) -> PreparedContent:
        raise InvalidParameterError("content search is not supported", reason=ErrorReason.INVALID_CHOICE)

    return LiteralSearch(request).scan_entries(selected, unsupported, store_identity=store_identity).result()
