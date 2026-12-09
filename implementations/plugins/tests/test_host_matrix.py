"""What each supported agent host reports about the installed CSP plugin.

One plugin package serves both hosts, so the shared contract is worth asserting
against each of them: the host finds the skills, and it registers the hooks.

Tool-grant conformance is not here. Only Devin narrows a skill's declared tools,
and only Devin reports the result, so that check lives in
test_devin_skill_conformance.py.

Run against every host with `make test-hosts`, which sets CSP_TEST_HOSTS so a
missing host fails instead of skipping.
"""

from __future__ import annotations

import re

import pytest

from hosts import HOSTS, SUPPORTED, Host, checkout_version, required_hosts
from hosts import inventory as installed_inventory

CSP_SKILLS = ("capture", "discover")


def inventory(host: Host) -> str:
    """Inspect this checkout's plugin version before asserting its features."""
    out = installed_inventory(host)
    match = re.search(host.version_pattern, out, re.M)
    expected = checkout_version()
    installed = match.group(1) if match else "unknown"
    if installed != expected:
        reason = (
            f"{host.name} has csp {installed} installed but the checkout is {expected}; "
            f"reinstall with: {host.install_hint}"
        )
        if host.name in required_hosts():
            pytest.fail(reason)
        pytest.skip(reason)
    return out


@pytest.mark.parametrize("required", [False, True])
def test_inventory_rejects_stale_plugin(monkeypatch, required: bool) -> None:
    monkeypatch.setattr(f"{__name__}.installed_inventory", lambda host: "version: 0.0.0\n")
    monkeypatch.setenv("CSP_TEST_HOSTS", "devin" if required else "")
    outcome = pytest.fail.Exception if required else pytest.skip.Exception
    with pytest.raises(outcome, match="reinstall with"):
        inventory(HOSTS["devin"])


def test_inventory_accepts_checkout_version(monkeypatch) -> None:
    out = f"version: {checkout_version()}\n"
    monkeypatch.setattr(f"{__name__}.installed_inventory", lambda host: out)
    assert inventory(HOSTS["devin"]) == out


@pytest.fixture(params=SUPPORTED)
def host(request: pytest.FixtureRequest) -> Host:
    return HOSTS[request.param]


def test_host_reports_the_plugin_skills(host: Host) -> None:
    """A host that cannot see the skills cannot run CSP at all."""
    out = inventory(host)
    missing = [name for name in CSP_SKILLS if name not in out]
    assert not missing, f"{host.name} did not report skills {missing}:\n{out[:400]}"


def test_host_reports_the_plugin_hooks(host: Host) -> None:
    out = inventory(host)
    assert re.search(host.hooks_pattern, out, re.M), (
        f"{host.name} reported no lifecycle hooks (pattern {host.hooks_pattern!r}):\n{out[:400]}"
    )


def test_host_has_the_checkout_version_installed(host: Host) -> None:
    out = inventory(host)
    match = re.search(host.version_pattern, out, re.M)
    assert match and match.group(1) == checkout_version()
