"""Workspace local state does not depend on any remote host."""

from pathlib import Path
from unittest.mock import Mock

from csp.workspace import Workspace
from tests.fakes import FakeProviders


def test_workspace_local_state_does_not_inspect_github_hosts(tmp_path: Path) -> None:
    hosts = Mock(spec=FakeProviders)
    hosts.configured_hosts.side_effect = RuntimeError("GitHub configuration is unavailable")
    ws = Workspace(root=tmp_path, host_provider=hosts)
    assert ws.config_fs_provider().load().user_ids == {}
    assert ws.vault.stores_fs_provider().registrations() == ()
    assert ws.logs_dir == tmp_path / "logs"
    hosts.configured_hosts.assert_not_called()
