"""Malformed native documents always produce a complete JSON validation stream."""

import json
from pathlib import Path

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from typer.testing import CliRunner

from csp.cli import app


@given(st.binary(max_size=1024))
@settings(deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
def test_native_document_stream_is_parseable(tmp_path: Path, raw: bytes) -> None:
    path = tmp_path / "CRAFT.md"
    path.write_bytes(raw)
    result = CliRunner().invoke(app, ["--output", "json", "validate", str(path)])
    assert result.exit_code in (0, 1), result.output
    events = [json.loads(line) for line in result.stdout.splitlines()]
    assert [event["event_type"] for event in events] == ["result", "summary"]
    assert events[-1]["status"] in ("valid", "invalid")
