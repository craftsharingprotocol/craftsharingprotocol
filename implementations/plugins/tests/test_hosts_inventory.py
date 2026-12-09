"""The packaged runner's host table covers the plugin's host inventory."""

from __future__ import annotations

import json
import subprocess
import sys


def test_cli_list_hosts_covers_plugin_hosts_and_codex() -> None:
    """Plugin inventory hosts and the Codex script runner are all reachable."""
    proc = subprocess.run(  # noqa: S603
        [sys.executable, "-m", "csp.workflow.isolated_agent", "--list-hosts"],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert proc.returncode == 0
    binaries = json.loads(proc.stdout)

    from hosts import HOSTS

    assert set(binaries) == set(HOSTS) | {"codex"}
    assert binaries["codex"] == "codex"
    for name, host in HOSTS.items():
        assert binaries[name] == host.binary
