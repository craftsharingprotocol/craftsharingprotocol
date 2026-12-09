#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["requests>=2.33.0"]
# ///
"""Sync craft-cost pricing table from BerriAI/litellm model_prices_and_context_window.json.

Exits 0 with no output when pricing is already up to date.
Exits 1 when upstream pricing cannot be fetched or contains no tracked models.
Exits 0 and rewrites pricing.py when prices changed (caller should stage and commit).
Exits 1 on unrecoverable errors.

Only the TRACKED_MODELS set is updated; all other entries in pricing.py are left intact.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import requests  # pyrefly: ignore

REPO = "BerriAI/litellm"
FILE_PATH = "model_prices_and_context_window.json"
COMMITS_URL = f"https://api.github.com/repos/{REPO}/commits?path={FILE_PATH}&per_page=1"

PRICING_PY = Path(__file__).parent.parent / "implementations/clients/cli/src/csp/ops/model_pricing.py"

# Seed set: maps model key prefix -> canonical key used in PRICING dict.
# Prefixes are matched against bare claude-* keys; the script always prefers the
# global.anthropic.claude-* variant as the authoritative price source when available.
# New Claude models discovered in LiteLLM are added automatically (see _discover_models).
TRACKED_MODELS: dict[str, str] = {
    "claude-haiku-4-5": "claude-haiku-4-5-20251001",
    "claude-sonnet-4-6": "claude-sonnet-4-6",
    "claude-opus-4-6": "claude-opus-4-6",
    "claude-opus-4-7": "claude-opus-4-7",
}

# LiteLLM key prefix for Anthropic pricing (preferred over bare claude-* keys).
_GLOBAL_PREFIX = "anthropic."

# Matches claude-{family}-{major}[-{minor}], where minor (1-2 digits, not a date like
# 20250514) is optional: newer generations (e.g. claude-sonnet-5) version by a single
# number with no minor component.
_MODEL_KEY_RE = re.compile(r"^claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?(?:-|$)")


def _parse_model_key(key: str) -> tuple[str, int, int] | None:
    """Return (family, major, minor) from a model key, or None if unparseable.

    e.g. 'claude-opus-4-7' -> ('opus', 4, 7)
         'claude-haiku-4-5-20251001' -> ('haiku', 4, 5)
         'claude-sonnet-5' -> ('sonnet', 5, 0)
    """
    m = _MODEL_KEY_RE.match(key)
    if m is None:
        return None
    minor = int(m.group(3)) if m.group(3) is not None else 0
    return (m.group(1), int(m.group(2)), minor)


def _max_version_per_family() -> dict[str, tuple[int, int]]:
    """Return {family: (major, minor)} for the highest tracked version of each model family."""
    maxes: dict[str, tuple[int, int]] = {}
    for prefix in TRACKED_MODELS:
        parsed = _parse_model_key(prefix)
        if parsed is None:
            continue
        family, major, minor = parsed
        ver = (major, minor)
        if family not in maxes or ver > maxes[family]:
            maxes[family] = ver
    return maxes


def _discover_models(raw: dict, existing_keys: set[str]) -> dict[str, str]:
    """Return prefix->canonical for new claude-* models in *raw* newer than tracked per-family.

    A model is "new" when its (major, minor) exceeds the highest tracked version for
    its family. Each family (opus, sonnet, haiku, ...) is compared independently.

    Only undated canonical keys are added (e.g. 'claude-sonnet-4-7'), not dated variants,
    since the canonical covers all variants via prefix matching in _extract_prices.
    """
    family_max = _max_version_per_family()
    found: dict[str, str] = {}
    seen_canonicals: set[str] = set()

    for raw_key in sorted(raw):  # sorted for deterministic output
        # Accept both bare claude-* and global.anthropic.claude-* keys
        if raw_key.startswith(_GLOBAL_PREFIX):
            key = raw_key[len(_GLOBAL_PREFIX) :]
        elif raw_key.startswith("claude-"):
            key = raw_key
        else:
            continue
        if key in existing_keys:
            continue
        parsed = _parse_model_key(key)
        if parsed is None:
            continue
        family, major, minor = parsed
        threshold = family_max.get(family, (0, 0))
        if (major, minor) <= threshold:
            continue
        # Strip trailing date/version suffix to derive the canonical undated key
        canonical = re.sub(r"(-\d{8})?(-v[\d:.]+)?$", "", key)
        if canonical in seen_canonicals or canonical in existing_keys:
            continue
        seen_canonicals.add(canonical)
        found[canonical] = canonical
    return found


SHA_COMMENT_RE = re.compile(r"# Source: BerriAI/litellm@([0-9a-f]+).*")


def _latest_sha() -> str:
    resp = requests.get(COMMITS_URL, timeout=10, headers={"Accept": "application/vnd.github+json"})
    resp.raise_for_status()
    return resp.json()[0]["sha"]


def _fetch_raw(sha: str) -> dict:
    url = f"https://raw.githubusercontent.com/{REPO}/{sha}/{FILE_PATH}"
    resp = requests.get(url, timeout=15)  # pyrefly: ignore
    resp.raise_for_status()
    return resp.json()


def _to_per_million(data: dict) -> dict[str, float] | None:
    """Convert raw LiteLLM token cost fields to per-1M-token rates, or None if missing."""
    inp = data.get("input_cost_per_token")
    out = data.get("output_cost_per_token")
    if inp is None or out is None:
        return None
    per_m: dict[str, float] = {
        "input": round(inp * 1_000_000, 4),
        "output": round(out * 1_000_000, 4),
    }
    cache = data.get("cache_read_input_token_cost")
    if cache is not None:
        per_m["cache_read"] = round(cache * 1_000_000, 4)
    return per_m


def _extract_prices(raw: dict, model_map: dict[str, str]) -> dict[str, dict[str, float]]:
    """Extract per-1M-token pricing for all keys in *model_map* from the LiteLLM JSON.

    For each tracked prefix, prefers the global.anthropic.<prefix> entry as the
    authoritative price source. Falls back to the bare claude-* entry if absent.
    """
    result: dict[str, dict[str, float]] = {}
    for prefix, canonical in model_map.items():
        # Check global.anthropic.* first; fall back to bare claude-* variants
        candidates = [
            k
            for k in raw
            if k == _GLOBAL_PREFIX + prefix
            or k.startswith(_GLOBAL_PREFIX + prefix + "-")
            or k == _GLOBAL_PREFIX + prefix + "-v1"
        ]
        if not candidates:
            candidates = [k for k in raw if k == prefix or k.startswith(prefix + "-")]
        for litellm_key in sorted(candidates):
            per_m = _to_per_million(raw[litellm_key])
            if per_m is None:
                continue
            # Prefer the exact undated global key if present
            is_exact = litellm_key in (
                _GLOBAL_PREFIX + prefix,
                _GLOBAL_PREFIX + prefix + "-v1",
                prefix,
            )
            if canonical not in result or is_exact:
                result[canonical] = per_m
            if is_exact:
                break
    return result


def _replace_pricing_block(text: str, new_prices: dict[str, dict[str, float]]) -> str:
    """Update the PRICING dict: refresh known entries and append newly discovered ones.

    Lines whose key appears in *new_prices* are rewritten with the latest rates.
    Lines whose key is NOT in *new_prices* are preserved verbatim (historical aliases).
    Keys in *new_prices* not yet in the block are appended before the closing brace.
    """
    lines = text.splitlines(keepends=True)
    start = end = None
    for i, line in enumerate(lines):
        if re.match(r"^PRICING: dict\[", line):
            start = i
        if start is not None and i > start and line.strip() == "}":
            end = i
            break

    if start is None or end is None:
        raise ValueError("Could not locate PRICING block in pricing.py")

    def fmt(key: str, p: dict[str, float]) -> str:
        cache_part = f', "cache_read": {p["cache_read"]}' if "cache_read" in p else ""
        return f'    "{key}": {{"input": {p["input"]}, "output": {p["output"]}{cache_part}}},\n'

    new_body: list[str] = []
    written: set[str] = set()

    for line in lines[start + 1 : end]:
        m = re.match(r'\s+"([^"]+)":', line)
        if m and m.group(1) in new_prices:
            key = m.group(1)
            if key not in written:
                new_body.append(fmt(key, new_prices[key]))
                written.add(key)
        else:
            new_body.append(line)

    # Append models that weren't already in the block
    for key, p in new_prices.items():
        if key not in written:
            new_body.append(fmt(key, p))

    return "".join(lines[: start + 1] + new_body + lines[end:])


def _update_source_comment(text: str, sha: str, date: str) -> str:
    new_comment = f"# Source: BerriAI/litellm@{sha}, last synced {date}"
    if SHA_COMMENT_RE.search(text):
        return SHA_COMMENT_RE.sub(new_comment, text)
    # Insert the comment on the line immediately before the PRICING dict declaration
    return re.sub(
        r"^(PRICING: dict\[)",
        new_comment + "\n\\1",
        text,
        count=1,
        flags=re.MULTILINE,
    )


def main() -> None:
    from datetime import date

    text = PRICING_PY.read_text()
    m = SHA_COMMENT_RE.search(text)
    current_sha = m.group(1) if m else None

    try:
        latest_sha = _latest_sha()
    except Exception as exc:
        print(f"update-pricing: could not reach GitHub ({exc})", file=sys.stderr)
        sys.exit(1)

    if current_sha and latest_sha.startswith(current_sha):
        sys.exit(0)

    try:
        raw = _fetch_raw(latest_sha)
    except Exception as exc:
        print(f"update-pricing: could not fetch prices ({exc})", file=sys.stderr)
        sys.exit(1)

    # Existing keys in PRICING dict
    existing_keys = set(re.findall(r'^\s+"(claude-[^"]+)":', text, re.MULTILINE))

    # Auto-discover any new claude-* models not yet tracked
    new_models = _discover_models(raw, existing_keys)
    combined_map = {**TRACKED_MODELS, **new_models}

    new_prices = _extract_prices(raw, combined_map)
    if not new_prices:
        print("update-pricing: no tracked models found in LiteLLM data", file=sys.stderr)
        sys.exit(1)

    updated = _replace_pricing_block(text, new_prices)
    if updated == text:
        # Upstream SHA advanced but no tracked model's rate actually changed --
        # leave the source comment's stale SHA/date alone rather than forcing
        # a commit over a no-op price sync.
        sys.exit(0)

    updated = _update_source_comment(updated, latest_sha[:12], str(date.today()))

    PRICING_PY.write_text(updated)
    msgs = [f"update-pricing: pricing.py updated from litellm@{latest_sha[:12]}"]
    if new_models:
        msgs.append(f"  new models added: {', '.join(sorted(new_models.values()))}")
    print("\n".join(msgs))


if __name__ == "__main__":
    main()
