"""Session search through the public CLI, over the sessions the hosts keep."""

import json
import time
from pathlib import Path

import pytest
from typer.testing import CliRunner

from csp.cli import app
from tests.config_helpers import is_bookkeeping
from tests.host_session_helpers import HostDirs, host_env, write_claude, write_devin

runner = CliRunner()
HOUR = 3600


def entry(text: str) -> str:
    return json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}})


@pytest.fixture
def hosts(tmp_path: Path, monkeypatch) -> HostDirs:
    return host_env(monkeypatch, tmp_path)


def transcript(hosts: HostDirs, session_id: str, text: str, *, age: float = HOUR, project: str = "-work") -> Path:
    return write_claude(
        hosts.projects, session_id, project=project, data=(text + "\n").encode(), age=age, now=time.time()
    )


def invoke(root: Path, *args: str, output: str = "json"):
    return runner.invoke(app, ["--workspace", str(root), "--output", output, "sessions", "search", *args])


@pytest.mark.parametrize("output", ["json", "plain", "rich"])
def test_search_matches_decoded_regex_without_backend_io(
    tmp_path: Path, hosts: HostDirs, monkeypatch, output: str
) -> None:
    def forbidden(*args, **kwargs):
        pytest.fail("Session search attempted backend access")

    monkeypatch.setattr("subprocess.Popen", forbidden)
    monkeypatch.setattr("socket.create_connection", forbidden)
    path = transcript(
        hosts, "the-session", "\n".join((entry("Nothing relevant here"), entry("Retry\nconnection after timeout")))
    )

    result = invoke(tmp_path, r"retry\s+connection", output=output)

    assert result.exit_code == 0, result.output
    assert "Retry connection after timeout" in result.stdout
    if output == "json":
        report = json.loads(result.stdout)
        assert report == {
            "pattern": r"retry\s+connection",
            "truncated": False,
            "total_matches": 1,
            "files": [
                {
                    "session": path.stem,
                    "path": str(path.resolve()),
                    "matches": [{"lineno": 2, "snippet": "Retry connection after timeout"}],
                    "overflow": 0,
                }
            ],
        }
    elif output == "plain":
        assert f"{path.resolve()}:2:" in result.stdout


def test_search_reads_the_hosts_files_and_writes_nothing(tmp_path: Path, hosts: HostDirs) -> None:
    transcript(hosts, "first", entry("The needle is here"))
    before = sorted(tmp_path.rglob("*"))

    result = invoke(tmp_path, "needle")

    assert result.exit_code == 0, result.output
    assert [p for p in sorted(tmp_path.rglob("*")) if not is_bookkeeping(tmp_path, p)] == before


def test_search_finds_the_same_session_id_kept_by_two_hosts(tmp_path: Path, hosts: HostDirs) -> None:
    claude = transcript(hosts, "session-one", entry("Claude has the needle"))
    devin = write_devin(hosts.agent_logs, age=2 * HOUR, now=time.time())

    files = json.loads(invoke(tmp_path, "needle|timeout|retry|connect|error").stdout)["files"]

    assert {Path(file["path"]) for file in files} <= {claude.resolve(), devin.resolve()}
    assert str(claude.resolve()) in {file["path"] for file in files}


def test_search_filters_mined_sessions(tmp_path: Path, hosts: HostDirs) -> None:
    done = transcript(hosts, "done", entry("Already mined needle session"), age=3 * HOUR)
    pending = transcript(hosts, "pending", entry("An unmined needle session"), age=2 * HOUR)
    revision = json.loads(
        runner.invoke(app, ["--workspace", str(tmp_path), "--output", "json", "sessions", "show", done.stem]).stdout
    )["revision"]
    marked = runner.invoke(
        app, ["--workspace", str(tmp_path), "sessions", "mark-processed", done.stem, "--revision", revision]
    )
    assert marked.exit_code == 0, marked.output

    unprocessed = json.loads(invoke(tmp_path, "--unprocessed", "needle").stdout)["files"]
    everything = json.loads(invoke(tmp_path, "needle").stdout)["files"]

    assert [file["session"] for file in unprocessed] == [pending.stem]
    assert len(everything) == 2


def test_search_line_numbers_follow_jsonl_records_with_unicode_separators(tmp_path: Path, hosts: HostDirs) -> None:
    text = json.dumps({"text": "The first record has a paragraph separator and a needle"}, ensure_ascii=False)
    transcript(hosts, "unicode-session", text + "\n" + entry("The next record also contains a needle"))

    result = invoke(tmp_path, "needle")

    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report["total_matches"] == 2
    assert [match["lineno"] for match in report["files"][0]["matches"]] == [1, 2]


def test_search_bounds_excerpts_and_counts_one_match_per_jsonl_record(tmp_path: Path, hosts: HostDirs) -> None:
    text = "\n".join(
        json.dumps(
            {"message": {"content": [{"text": f"needle {number} " + "x" * 300}, {"text": "another needle fragment"}]}}
        )
        for number in range(8)
    )
    transcript(hosts, "many-hits", text)

    result = invoke(tmp_path, "needle.*")

    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report["total_matches"] == 8
    file = report["files"][0]
    assert len(file["matches"]) == 5
    assert file["overflow"] == 3
    assert [match["lineno"] for match in file["matches"]] == [1, 2, 3, 4, 5]
    assert all(len(match["snippet"]) <= 240 for match in file["matches"])


@pytest.mark.parametrize("output", ["json", "plain", "rich"])
def test_files_only_hides_excerpts_and_reports_session_limit(tmp_path: Path, hosts: HostDirs, output: str) -> None:
    transcript(hosts, "old", entry("A needle in the old session"), age=3 * HOUR)
    latest = transcript(hosts, "new", entry("A needle in the new session"), age=2 * HOUR)

    result = invoke(tmp_path, "--files-only", "--limit", "1", "needle", output=output)

    assert result.exit_code == 0, result.output
    assert "A needle" not in result.stdout
    if output == "json":
        assert json.loads(result.stdout) == {"pattern": "needle", "truncated": True, "files": [str(latest.resolve())]}
    else:
        assert result.stdout.strip() == str(latest.resolve())
        assert "Result limit reached" in result.stderr


def test_limit_does_not_report_truncation_for_nonmatching_sessions(tmp_path: Path, hosts: HostDirs) -> None:
    transcript(hosts, "old", entry("Nothing relevant in this session"), age=3 * HOUR)
    transcript(hosts, "new", entry("A needle in the new session"), age=2 * HOUR)

    result = invoke(tmp_path, "--limit", "1", "needle")

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["truncated"] is False


@pytest.mark.parametrize("options", [["["], [""], ["--limit", "0", "needle"], ["--limit", "-1", "needle"]])
def test_bad_query_fails_before_reading_sessions(
    tmp_path: Path, hosts: HostDirs, monkeypatch, options: list[str]
) -> None:
    from csp.workspace.providers.host_sessions_fs import HostSessionsFileSystemProvider

    def forbidden(*args, **kwargs):
        pytest.fail("Invalid search read a transcript")

    monkeypatch.setattr(HostSessionsFileSystemProvider, "snapshot", forbidden)
    transcript(hosts, "any", entry("needle"))

    result = invoke(tmp_path, *options)

    assert result.exit_code == 2, result.output


def test_an_unreadable_transcript_fails_visibly(tmp_path: Path, hosts: HostDirs) -> None:
    unreadable = transcript(hosts, "unreadable", entry("A needle hidden in this session"))
    unreadable.chmod(0)
    try:
        result = invoke(tmp_path, "needle")
    finally:
        unreadable.chmod(0o600)

    assert result.exit_code == 1, result.output
    assert "Could not search sessions" in json.loads(result.stdout)["error"]
    assert result.stderr == ""


def test_missing_sessions_return_no_matches_without_creating_directories(tmp_path: Path, hosts: HostDirs) -> None:
    result = invoke(tmp_path, "needle")

    assert result.exit_code == 1, result.output
    assert json.loads(result.stdout) == {"pattern": "needle", "truncated": False, "total_matches": 0, "files": []}
    assert not (tmp_path / "vault" / "sessions").exists()
    assert not hosts.projects.exists()


def test_rich_output_treats_transcript_and_path_as_literal_text(tmp_path: Path, hosts: HostDirs) -> None:
    transcript(hosts, "styled", entry("needle [not-a-style] and [link=bad]markup[/link]"), project="[not-a-style]")

    result = invoke(tmp_path, "needle", output="rich")

    assert result.exit_code == 0, result.output
    assert "[not-a-style]" in result.stdout
    assert "[link=bad]markup[/link]" in result.stdout


def test_a_devin_export_is_searched_as_converted_conversation_records(tmp_path: Path, hosts: HostDirs) -> None:
    path = write_devin(hosts.agent_logs, age=HOUR, now=time.time())

    result = invoke(tmp_path, ".")

    assert result.exit_code == 0, result.output
    files = json.loads(result.stdout)["files"]
    assert [file["path"] for file in files] == [str(path.resolve())]
