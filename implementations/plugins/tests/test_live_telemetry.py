"""Live telemetry-path tests, run against a real agent session on each host.

These tests verify which environment variables the host sets, whether the
tracking hooks fire, and whether SessionEnd imports the transcript for Claude
Code and Devin.

Same rules as test_devin_live.py: real sessions cost quota and can fail
because the model did not comply, not because CSP broke. Evidence never
comes from what the model says -- every assertion reads a file CSP itself
wrote (a `csp analytics record` record, the vault, a hook capture), never
the session's own narration. `pytest.skip` when the capture shows the model
never ran the step under test; that is non-compliance, not a finding.

One session per host, shared across every test in this module (the
`telemetry_session` fixture, module-scoped), to keep quota down -- the
findings doc's own point 16/5.2/3.1/1 are all checkable from the
*same* four-step run, so there is no reason to pay for five sessions when
one covers it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hosts import HOSTS, ensure_installed, require, wanted
from live_sessions import (
    PLUGIN_ROOT,
    _captured,
    isolated_env,
    read_stream,
    seeded_workspace,
    session,
)

pytestmark = pytest.mark.live

CLAUDE = HOSTS["claude"]
DEVIN = HOSTS["devin"]
HOST_NAMES = ("claude", "devin")

SKILL_DOC = ("discover", "ranking.md")


def _telemetry_prompt(workspace: Path, plugin_doc: Path) -> str:
    from csp.workspace import Workspace

    ws = Workspace(root=workspace)
    entries = {entry.name: entry for entry in ws.draft_store_fs_provider().catalog()}
    loaded = entries["hello-world-craft"]
    reader = entries["reader-craft"]
    reader_path = (
        ws.draft_store_fs_provider().path()
        / ".csp_store"
        / "crafts"
        / reader.uri.id
        / "revisions"
        / reader.default_revision_digest.removeprefix("sha256:")
        / "CRAFT.md"
    )
    return f"""Run exactly these four steps with your own tools, then stop.
1. Run: csp craft show '{loaded.uri}@{loaded.default_revision_digest}'
2. Use your file-read tool to read {reader_path}
3. Use your file-read tool to read {plugin_doc}
4. Run: env | cut -d= -f1 | grep -E '^(CLAUDE|DEVIN|AI_AGENT)' > envnames.txt
"""


class TelemetrySession:
    def __init__(self, host, project, workspace, proc) -> None:  # noqa: ANN001
        self.host = host
        self.project = project
        self.workspace = workspace
        self.proc = proc


@pytest.fixture(scope="module", params=HOST_NAMES)
def telemetry_session(request, tmp_path_factory) -> TelemetrySession:  # noqa: ANN001
    host = HOSTS[request.param]
    if not wanted(host):
        pytest.skip(f"CSP_TEST_HOSTS excludes {host.name}")
    require(host)
    base = tmp_path_factory.mktemp(f"telemetry-{host.name}")
    project = base / "project"
    project.mkdir()
    if host.name == "devin":
        (project / ".devin" / "agents").mkdir(parents=True)
        # Installs into the same isolated location session() will run
        # against -- both must derive their XDG dirs from `project`, not
        # `base`, or the install lands somewhere the session never looks
        # (confirmed live: this exact mismatch made Devin's plugin never
        # load for the shared telemetry session at all, so none of its
        # hooks fired -- track_usage.sh, session_start.sh, save-devin-
        # session.sh -- which looked like several unrelated CSP defects
        # until this was found).
        ensure_installed(host, env=isolated_env(host, project))
    workspace = seeded_workspace(base)
    proc = session(host, project, _telemetry_prompt(workspace, _plugin_doc(host, project)), workspace=workspace)
    return TelemetrySession(host, project, workspace, proc)


def _plugin_doc(host, project: Path) -> Path:  # noqa: ANN001
    """The plugin doc the model is told to read. Claude loads this checkout
    directly, so its hooks see this checkout's path. Devin registers the
    plugin under `cache/<name>/<version>` and hands hooks that path as the
    root, so the doc has to be read through it for the hook's path
    comparison to match."""
    relative = Path("skills") / "discover" / "ranking.md"
    if host.name != "devin":
        return PLUGIN_ROOT / relative
    cache = Path(isolated_env(host, project)["XDG_DATA_HOME"]) / "devin" / "cli" / "plugins" / "cache"
    found = sorted(cache.glob(f"*/*/{relative}"))
    if not found:
        pytest.fail(f"no installed copy of {relative} under {cache}")
    return found[0]


def _exec_calls(ts: TelemetrySession) -> list[dict]:
    """Bash/exec tool calls recorded by capture hooks."""
    return _captured(ts.project, "exec.jsonl")


def _skip_unless_complied(ts: TelemetrySession, *, condition: bool, why: str) -> None:
    if not condition:
        pytest.skip(f"{ts.host.name}: {why}; the run proves nothing")


def _show_events(ts: TelemetrySession) -> list[dict]:
    records = read_stream(ts.workspace, "csp.operation.completed")
    return [r for r in records if r.get("attributes", {}).get("csp.operation.name") == "craft show"]


# -- defect 16: CLAUDECODE gates the surface label ---------------------------


# -- defect 5/6, §5.2: render's self-reported usage ---------------------------


def test_show_records_usage_with_optional_real_session(telemetry_session: TelemetrySession) -> None:
    from csp.workspace import Workspace

    calls = [
        c for c in _exec_calls(telemetry_session) if "csp craft show " in c.get("tool_input", {}).get("command", "")
    ]
    _skip_unless_complied(telemetry_session, condition=bool(calls), why="no show command was captured")
    assert any(e["attributes"].get("csp.operation.success") for e in _show_events(telemetry_session))
    ws = Workspace(root=telemetry_session.workspace)
    entries = {entry.name: entry for entry in ws.draft_store_fs_provider().catalog()}
    usage = read_stream(telemetry_session.workspace, "csp.craft.loaded")
    assert len(usage) == 1
    record = usage[0]
    entry = entries["hello-world-craft"]
    assert record["attributes"]["csp.craft.uri"] == f"{entry.uri}@{entry.default_revision_digest}"
    assert record["attributes"]["csp.craft.id"] == entry.uri.id
    if record["attributes"].get("gen_ai.conversation.id"):
        assert record["attributes"]["gen_ai.conversation.id"] == calls[0].get("session_id")
    assert all(row.get("attributes", {}).get("csp.craft.id") != entries["reader-craft"].uri.id for row in usage)


# -- §3.1: skill instruction reads ------------------------------------------


def test_reading_a_plugin_doc_records_a_skill_read(telemetry_session: TelemetrySession) -> None:
    """track_usage.sh's `_track_skill_read` needs `CSP_PLUGIN_ROOT` or
    `CLAUDE_PLUGIN_ROOT` set in the hook's own env to recognize a read under
    the plugin's `skills/` tree -- step 3 of the shared session reads
    `skills/discover/ranking.md` under the plugin root this host's own hooks
    resolve (see `_plugin_doc`).
    """
    records = read_stream(telemetry_session.workspace, "csp.skill.read")
    topics = {
        (r.get("attributes", {}).get("gen_ai.skill.name"), r.get("attributes", {}).get("gen_ai.skill.resource.name"))
        for r in records
    }
    assert SKILL_DOC in topics, (
        f"{telemetry_session.host.name}: expected a skill_read record for topic={SKILL_DOC!r}, "
        f"got topics={topics} -- either the model didn't read the file, or this host's hook env "
        f"resolves the plugin root somewhere other than where the file was read"
    )
    read_results = "read_results.jsonl" if telemetry_session.host.name == "claude" else "read-results.jsonl"
    observed_sessions = {
        call["session_id"] for call in _captured(telemetry_session.project, read_results) if call.get("session_id")
    }
    assert observed_sessions, "expected read-hook captures with real conversation IDs"
    for record in records:
        attributes = record["attributes"]
        assert attributes["gen_ai.conversation.id"] in observed_sessions


def test_load_invocation_records_its_cli_entrypoint(telemetry_session: TelemetrySession) -> None:
    events = _show_events(telemetry_session)
    _skip_unless_complied(telemetry_session, condition=bool(events), why="no show command was run")
    assert all(event["attributes"]["csp.client.name"] == "cli" for event in events)
