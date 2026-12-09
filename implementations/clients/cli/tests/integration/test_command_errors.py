"""Expected command failures preserve SDK details without rewriting stderr."""

import json
import subprocess
import sys
from contextlib import contextmanager

import pytest
import yaml
from csp_sdk.backend.addressing import scope_mismatch
from csp_sdk.errors import BackendDetail, Resource, UnavailableError, describe, document
from typer.testing import CliRunner

from csp.cli import app
from tests.config_helpers import write_config

URI = "csp+https://store.example/team/crafts#craft_4z3gq4mysx9j79mr9dby5grfgq"


@pytest.mark.parametrize("output", ["plain", "rich", "json"])
@pytest.mark.parametrize("surface", ["clean", "audit", "store"])
def test_commands_render_complete_sdk_errors(tmp_path, monkeypatch, surface, output):
    error = UnavailableError(
        "backend temporarily unavailable",
        retry_after=42,
        resource=Resource(kind="store"),
        backend=BackendDetail(namespace="github", reason="rate_limited", metadata={"httpStatus": 429}),
    )

    def fail(*args, **kwargs):
        raise error

    if surface == "clean":
        monkeypatch.setattr("csp.commands.crafts_clean_cmd.prepare_snapshot", fail)
        args = ["craft", "clean", URI, "--store", "csp+https://store.example/work/crafts"]
    elif surface == "audit":
        monkeypatch.setattr("csp.commands.crafts_audit_cmd.audit_remote_craft", fail)
        args = ["craft", "audit", URI]
    else:
        write_config(
            tmp_path,
            "servers.yml",
            yaml.safe_dump({"servers": {"github": {"command": ["never-run"], "uri_prefixes": ["csp+https://"]}}}),
        )

        @contextmanager
        def connect(*args, **kwargs):
            raise error
            yield

        monkeypatch.setattr("csp.commands.stores_cmd.connect_backends", connect)
        args = ["store", "resolve", "csp+https://store.example/team/crafts"]

    result = CliRunner().invoke(app, ["--workspace", str(tmp_path), "--output", output, *args])

    assert result.exit_code == 1
    if output == "json":
        payload = json.loads(result.stdout)
        assert payload == {"error": document(error)}
        assert payload["error"]["backend"] == {
            "namespace": "github",
            "reason": "rate_limited",
            "metadata": {"httpStatus": 429},
        }
        assert result.stderr == ""
    else:
        assert f"ERROR: {describe(error)}" in result.stderr
        assert result.stdout == ""


@pytest.mark.parametrize(
    ("args", "exit_code", "sdk_error", "notes"),
    [
        (
            ["store", "resolve", "csp+https://store.example/team/crafts"],
            1,
            document(scope_mismatch()),
            ["Register a GitHub backend for this host: csp servers add github --host store.example"],
        ),
        (["store", "search"], 1, document(scope_mismatch()), None),
        (["craft", "publish"], 2, None, None),
        (["schema", "get", "unknown"], 1, None, None),
        (["analytics", "record", "csp.skill.read", "--payload", "not JSON"], 2, None, None),
        (["sessions", "show", "unknown-session"], 1, None, None),
        (["config", "get", "unknown.key"], 2, None, None),
    ],
)
def test_installed_entrypoint_emits_one_json_failure(tmp_path, args, exit_code, sdk_error, notes):
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from csp.cli import run; run()",
            "--workspace",
            str(tmp_path),
            "--output",
            "json",
            *args,
        ],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == exit_code, result.stderr
    payload = json.loads(result.stdout)
    if sdk_error is None:
        assert isinstance(payload["error"], str)
    else:
        assert payload == {"error": sdk_error, **({"notes": notes} if notes else {})}
    assert result.stderr == ""
    assert not (tmp_path / "logs" / "csp_stderr.log").exists()


def test_warnings_stay_on_stderr_in_json_mode(tmp_path):
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; from csp.commands.output import emit_json; "
            "sys.stderr.write('Warning: review upstream state.\\n'); emit_json(None, {'ok': True})",
            "--workspace",
            str(tmp_path),
            "--output",
            "json",
        ],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"ok": True}
    assert result.stderr == "Warning: review upstream state.\n"
    assert not (tmp_path / "logs").exists()
