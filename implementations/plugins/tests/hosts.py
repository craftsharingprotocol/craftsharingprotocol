"""The agent hosts that run the CSP plugin, and how to ask each what it loaded.

A host's own introspection command is the only reliable way to learn what it
parsed from the plugin. Reading the files tells you what we wrote; these commands
tell you what the host kept, which is how the `allowed-tools` collapse and the
duplicate hook registration were both found.

`CSP_TEST_HOSTS` turns the default skip-when-absent behavior into a requirement.
Without it, a machine with neither host installed passes every host test by
skipping, which looks identical to coverage. `make test-hosts` sets it.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
PLUGIN_NAME = "csp"


@dataclass(frozen=True)
class Host:
    """One agent host, with the argv that makes it describe an installed plugin."""

    name: str
    binary: str
    inventory: tuple[str, ...]
    #: Regex proving the host reported the plugin's lifecycle hooks.
    hooks_pattern: str
    #: Regex with one group capturing the plugin version the host has installed.
    version_pattern: str
    #: How to install the plugin from a local checkout, for the failure hint.
    install_hint: str
    #: argv (after the binary) that actually runs that install, from
    #: REPO_ROOT. Empty when no such one-shot command exists for this host
    #: -- Claude's dev-testing route is `--plugin-dir`, a per-invocation
    #: flag, not a persistent install step, so there's nothing to automate
    #: here. Keep in sync with install_hint by hand; there are only two
    #: entries and they rarely change.
    install_argv: tuple[str, ...] = ()


HOSTS: dict[str, Host] = {
    "claude": Host(
        name="claude",
        binary="claude",
        inventory=("plugin", "details"),
        hooks_pattern=r"Hooks \(\d+\)",
        version_pattern=r"^csp (\S+)",
        install_hint="claude plugin install csp",
    ),
    "devin": Host(
        name="devin",
        binary="devin",
        inventory=("plugins", "info"),
        hooks_pattern=r"on session_start",
        version_pattern=r"version:\s*(\S+)",
        install_hint="devin plugins install --local -y ./implementations/plugins/csp",
        install_argv=("plugins", "install", "--local", "-y", "./implementations/plugins/csp"),
    ),
}

SUPPORTED = tuple(HOSTS)


def required_hosts() -> set[str]:
    """Hosts the caller insists on testing, from CSP_TEST_HOSTS."""
    raw = os.environ.get("CSP_TEST_HOSTS", "").strip()
    if not raw:
        return set()
    names = {part.strip() for part in raw.split(",") if part.strip()}
    unknown = names - set(SUPPORTED)
    if unknown:
        raise ValueError(f"CSP_TEST_HOSTS names unsupported hosts: {sorted(unknown)}")
    return names


def wanted(host: Host) -> bool:
    """Whether *host* should run at all, given CSP_TEST_HOSTS.

    Distinct from `require()`'s fail-vs-skip question ("is this host
    installed, and does that matter"). This is "did the caller ask for this
    host specifically" -- e.g. `make test-hosts-live HOSTS=claude` sets
    CSP_TEST_HOSTS=claude, and a devin-only test module or a devin-
    parametrized instance of a shared test should skip outright rather than
    still running (and spending real quota) just because devin happens to
    be installed on the machine. Unset CSP_TEST_HOSTS means every host is
    wanted, matching `required_hosts()`'s own "nothing insisted" default.
    """
    req = required_hosts()
    return not req or host.name in req


def resolve(host: Host) -> str | None:
    return shutil.which(host.binary)


def require(host: Host) -> str:
    """Return the host's binary path, or skip unless the caller required it.

    A required host that is missing is a failure, because the whole point of
    requiring it is to refuse a green run with no coverage.
    """
    found = resolve(host)
    if found:
        return found
    if host.name in required_hosts():
        pytest.fail(f"CSP_TEST_HOSTS requires {host.name}, but {host.binary!r} is not on PATH")
    pytest.skip(f"{host.binary} not installed")


def run(
    host: Host,
    *args: str,
    cwd: Path | None = None,
    timeout: float = 90,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """*env*, if given, is merged on top of the real environment -- for
    e.g. the isolated XDG_CONFIG_HOME/XDG_DATA_HOME overrides
    test_devin_live.py uses so plugin state doesn't leak to or from
    whatever else is installed on the real machine.
    """
    binary = require(host)
    return subprocess.run(  # noqa: S603
        [binary, *args],
        capture_output=True,
        text=True,
        cwd=str(cwd or REPO_ROOT),
        timeout=timeout,
        env={**os.environ, **env} if env else None,
    )


def inventory(host: Host) -> str:
    """What the host says the installed CSP plugin contains.

    Skips when the plugin is not installed for that host. That is a machine
    state, not a defect in the plugin, and the tests below cannot tell the two
    apart from the output alone.
    """
    proc = run(host, *host.inventory, PLUGIN_NAME)
    if proc.returncode != 0:
        pytest.skip(f"{host.name} has no {PLUGIN_NAME} plugin installed; install with: {host.install_hint}")
    return proc.stdout


def ensure_installed(host: Host, *, env: dict[str, str] | None = None) -> None:
    """Force-(re)install the plugin from this exact local checkout.

    For tests where installation is a setup precondition, not the thing
    under test (test_devin_live.py's agent-behavior tests) -- unlike
    `inventory()`, which skips and asks a human to run a command first,
    this actively fixes that machine state instead.

    Always (re)installs rather than checking first: a prior install can
    point at a stale location, e.g. the main checkout instead of this
    worktree (a documented trap -- see the plan doc's "Environment notes
    worth keeping"), and `--local -y` is cheap and idempotent, so there's
    no reason to trust "something with this name is already installed" as
    proof it points here.

    *env*, if given, is passed straight to `run()` -- pass the isolated
    XDG_CONFIG_HOME/XDG_DATA_HOME override from
    test_devin_live.py's `_isolated_devin_env` so this installs into a
    scratch location rather than the real, globally-shared one. Without
    it, this collides with whatever else happens to already be installed
    there (confirmed live: two worktrees' checkouts of this same plugin,
    both named `csp`, made Devin's own `run_subagent` tool fail outright
    with an ambiguous-name error -- isolation, not detection-and-warn, is
    the actual fix, since a test should not depend on or mutate a real
    machine's global state at all).

    Skips if the host binary itself isn't present (`require()`'s existing
    semantics) or if this host has no local-install command at all.
    Fails, rather than skips, if `install_argv` is non-empty and the
    install itself errors -- that's an actionable problem, not a
    documented gap.
    """
    require(host)
    if not host.install_argv:
        pytest.skip(f"{host.name} has no local-install command; install manually: {host.install_hint}")
    proc = run(host, *host.install_argv, timeout=60, env=env)
    if proc.returncode != 0:
        pytest.fail(
            f"{host.name} plugin install failed (tried: {host.install_hint}):\n"
            f"{(proc.stdout + proc.stderr).strip()[:800]}"
        )


def checkout_version() -> str:
    return json.loads(
        (REPO_ROOT / "implementations/plugins/csp/.claude-plugin/plugin.json").read_text(encoding="utf-8")
    )["version"]
