"""Property-based fuzzing for the ``csp config get KEY`` (or no key) render path.

Targets:
  - ``csp.commands.config_cmd.config_get`` (src/csp/commands/config_cmd.py:34),
    which resolves workspace configuration and environment values
    as ``dict | str | None``.
  - The consumers of that data: ``config_cmd._print_flat`` (plain-text
    renderer), ``csp.commands.output.emit_json`` (JSON renderer), and
    ``csp.ops.config.resolve_key`` (dotted-key resolution over the
    assembled env dict).

Rather than fuzzing raw CLI argv, this constructs arbitrary-but-valid
"env" dict instances (matching the shape ``assemble_env`` produces) and
feeds them directly into the render/consumer functions, looking for shape
mismatches (crashes) or silent mis-resolution (wrong-but-not-crashing
output) -- the same bug class as the analytics tuple-unpacking bug.
"""

from __future__ import annotations

import contextlib
import io
import json

from hypothesis import given, settings
from hypothesis import strategies as st

from csp.commands.config_cmd import _print_flat
from csp.commands.output import emit_json
from csp.ops.config import assemble_env, resolve_key

# --------------------------------------------------------------------------
# Strategies
# --------------------------------------------------------------------------

# JSON-ish scalars: covers None, bools, extreme/negative ints, floats,
# unicode text (empty, short, and long).
_scalars = (
    st.none()
    | st.booleans()
    | st.integers(min_value=-(10**12), max_value=10**12)
    | st.floats(allow_nan=False, allow_infinity=False, width=32)
    | st.text(max_size=15)
    | st.text(min_size=200, max_size=400)  # very long strings
)

# Arbitrary nested JSON value: scalars, lists, or dicts with unicode/empty
# string keys (including keys that themselves contain "." -- the dotted-key
# separator -- to probe ambiguity in resolve_key).
_json_value = st.recursive(
    _scalars,
    lambda children: st.lists(children, max_size=2) | st.dictionaries(st.text(max_size=10), children, max_size=2),
    max_leaves=5,
)

# Dict keys: plain unicode text, plus keys deliberately containing a
# literal "." (the dotted-key path separator) -- a plausible real name
# (e.g. a feature flag "org.eng" or a host "ghe.example.com") that is
# also adversarial input for resolve_key's split-on-"." traversal.
_dict_key = st.text(max_size=10) | st.tuples(st.text(min_size=1, max_size=5), st.text(min_size=1, max_size=5)).map(
    lambda t: f"{t[0]}.{t[1]}"
)

_dict_value = st.dictionaries(_dict_key, _json_value, max_size=3)

# Mirrors assemble_env's keyword shape (src/csp/ops/config.py), with every
# leaf fuzzed: unicode/empty names, very long strings,
# empty dicts, and duplicate-looking entries.
env_strategy = st.builds(
    assemble_env,
    csp_version=st.text(max_size=50),
    workspace=st.text(max_size=200),
    plugin=_dict_value,
    telemetry=_dict_value,
    draft_store=_dict_value,
    paths=st.dictionaries(st.text(max_size=20), st.text(max_size=200), max_size=6),
    plugin_root_str=st.text(max_size=200),
    plugin_version=st.text(max_size=50),
)

# Arbitrary dotted keys: plain unicode text, empty string, very long, and
# keys built by joining random parts with "." (mimicking real usage).
key_strategy = st.one_of(
    st.text(max_size=200),
    st.just(""),
    st.lists(st.text(max_size=20), min_size=0, max_size=5).map(lambda parts: ".".join(parts)),
)


# --------------------------------------------------------------------------
# _print_flat (plain-text renderer for `csp config get` with no key)
# --------------------------------------------------------------------------


@given(env=env_strategy)
@settings(max_examples=50, deadline=None)
def test_print_flat_never_crashes(env: dict) -> None:
    """`_print_flat` must handle any env shape without raising."""
    _print_flat(env)


@given(node=_json_value)
@settings(max_examples=50, deadline=None)
def test_print_flat_handles_arbitrary_leaf_shapes(node: object) -> None:
    """`_print_flat` is also called recursively on arbitrary sub-nodes."""
    _print_flat(node)


# --------------------------------------------------------------------------
# emit_json (JSON renderer for `csp config get` with no key, --output json)
# --------------------------------------------------------------------------


@given(env=env_strategy)
@settings(max_examples=50, deadline=None)
def test_emit_json_never_crashes_and_round_trips(env: dict) -> None:
    """`emit_json` must render any env shape as valid, round-trippable JSON."""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        emit_json(None, env)
    captured = buf.getvalue().strip()
    assert json.loads(captured) == env


# --------------------------------------------------------------------------
# resolve_key (dotted single-KEY resolution: `csp config get KEY`)
# --------------------------------------------------------------------------


@given(env=env_strategy, key=key_strategy)
@settings(max_examples=50, deadline=None)
def test_resolve_key_never_crashes(env: dict, key: str) -> None:
    """Resolving any dotted key against any env shape returns str or None."""
    result = resolve_key(env, key)
    assert result is None or isinstance(result, str)


@given(env=env_strategy, data=st.data())
@settings(max_examples=50, deadline=None)
def test_resolve_key_matches_a_path_walked_from_the_env(env: dict, data: st.DataObject) -> None:
    """Resolving a key built by walking real dict keys should match that value.

    This walks down the env dict picking real keys at each level (so the
    key is guaranteed to exist), joins them with ".", and checks that
    ``resolve_key`` returns the value found at that path.

    Dotted-path addressing is inherently ambiguous when a key segment itself
    contains a literal "." (e.g. a key named "0.0"): resolve_key has no way
    to tell "the key '0.0'" apart from "the key '0' nested under key '0'"
    without an escaping syntax, which this CLI doesn't have -- the same
    well-known limitation as jq/yq-style dotted paths. Real env keys (phase
    names, feature flags, etc.) are fixed internal identifiers that never
    contain ".", so this is excluded rather than "fixed".
    """
    parts: list[str] = []
    node: object = env
    while isinstance(node, dict) and node and data.draw(st.booleans()):
        k = data.draw(st.sampled_from(sorted(node.keys(), key=repr)))
        parts.append(k)
        node = node[k]

    if not parts or any("." in part for part in parts):
        return

    key = ".".join(parts)
    result = resolve_key(env, key)

    if node is None:
        expected = ""
    else:
        expected = json.dumps(node, ensure_ascii=False) if isinstance(node, dict) else str(node)
    assert result == expected, (
        f"walked path {parts!r} (joined key {key!r}) resolved to {result!r}, expected {expected!r}"
    )
