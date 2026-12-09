"""Installed version reporting and source provenance."""

from __future__ import annotations

import json
import subprocess
from importlib.metadata import PathDistribution
from pathlib import Path

import pytest
from typer.testing import CliRunner

import csp
from csp import cli
from csp.providers import installation


@pytest.fixture
def installed_metadata(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    metadata = tmp_path / "csp-0.1.0.dist-info"
    metadata.mkdir()
    monkeypatch.setattr(installation, "distribution", lambda name: PathDistribution(metadata))
    return metadata


class TestVersionCommand:
    def test_package_version_never_runs_git(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def fail(*args: object, **kwargs: object) -> None:
            raise AssertionError("Package version must not launch subprocesses")

        monkeypatch.setattr(subprocess, "run", fail)

        result = CliRunner().invoke(cli.app, ["--version"])

        assert result.exit_code == 0, result.output
        assert result.stdout == f"{csp.__version__}\n"
        assert result.stderr == ""

    @pytest.mark.parametrize("output", ["plain", "json"])
    @pytest.mark.parametrize("origin", ["index", "wheel", "git", "editable"])
    def test_verbose_reads_installed_metadata_without_git(
        self, installed_metadata, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, origin: str, output: str
    ) -> None:
        source = tmp_path / "local checkout"
        source.mkdir()
        commit = "a" * 40
        if origin != "index":
            metadata = {
                "wheel": {"url": "https://example.test/csp.whl", "archive_info": {}},
                "git": {
                    "url": "https://user:secret@ghe.example.com/dev/csp.git",
                    "vcs_info": {"vcs": "git", "commit_id": commit},
                },
                "editable": {"url": source.as_uri(), "dir_info": {"editable": True}},
            }[origin]
            (installed_metadata / "direct_url.json").write_text(json.dumps(metadata))

        def fail(*args: object, **kwargs: object) -> None:
            pytest.fail("Version reporting must not launch subprocesses")

        monkeypatch.setattr(subprocess, "run", fail)
        result = CliRunner().invoke(cli.app, ["--output", output, "--version", "--verbose"])

        assert result.exit_code == 0, result.output
        assert result.stderr == ""
        details = (
            json.loads(result.stdout)
            if output == "json"
            else dict(line.split(": ", 1) for line in result.stdout.splitlines())
        )
        assert details["version"] == csp.__version__
        assert details["location"] == str(Path(csp.__file__).resolve().parent)
        assert details["python"]
        assert (details.get("source_path") == str(source)) if origin == "editable" else "source_path" not in details
        if origin == "git":
            assert details["commit"] == commit
            assert details["repository"] == "ghe.example.com/dev/csp"
        else:
            assert "commit" not in details
        assert "secret" not in result.stdout

    @pytest.mark.parametrize(
        "recorded",
        [
            "not json",
            "[]",
            '{"url": null}',
            '{"url":"file:///tmp","dir_info":[]}',
            '{"url":"https://example.test/csp.git","vcs_info":{"vcs":"git","commit_id":"short"}}',
            '{"url":"https://example.test/source","dir_info":{"editable":true}}',
        ],
    )
    def test_invalid_metadata_is_reported_without_breaking_package_version(self, installed_metadata, recorded: str):
        (installed_metadata / "direct_url.json").write_text(recorded)
        simple = CliRunner().invoke(cli.app, ["--version"])
        detailed = CliRunner().invoke(cli.app, ["--version", "--verbose"])
        assert simple.exit_code == 0
        assert simple.stdout == f"{csp.__version__}\n"
        assert detailed.exit_code == 1
        assert detailed.stdout == ""
        assert "Could not read installation metadata" in detailed.stderr

    def test_git_file_url_provenance(self, installed_metadata, tmp_path: Path):
        repo = tmp_path / "local repository.git"
        commit = "b" * 40
        (installed_metadata / "direct_url.json").write_text(
            json.dumps(
                {
                    "url": repo.as_uri(),
                    "vcs_info": {"vcs": "git", "commit_id": commit},
                }
            )
        )
        result = CliRunner().invoke(cli.app, ["--output", "json", "--version", "--verbose"])
        assert result.exit_code == 0, result.output
        details = json.loads(result.stdout)
        assert details["commit"] == commit
        assert details["repository"] == repo.as_uri().removesuffix(".git")
        assert "source_path" not in details

    def test_json_version(self):
        result = CliRunner().invoke(cli.app, ["--output", "json", "--version"])
        assert result.exit_code == 0
        assert json.loads(result.stdout) == {"version": csp.__version__}

    @pytest.mark.parametrize("args", [["--verbose"], ["--verbose", "status"]])
    def test_verbose_requires_version(self, args: list[str]) -> None:
        result = CliRunner().invoke(cli.app, args)

        assert result.exit_code == 2
        assert result.stdout == ""
        assert "--verbose requires --version" in result.stderr

    def test_installed_entry_point_never_runs_git(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        def fail(*args: object, **kwargs: object) -> None:
            pytest.fail("Package version must not launch subprocesses")

        monkeypatch.setattr(subprocess, "run", fail)
        monkeypatch.setattr("sys.argv", ["csp", "--version"])
        monkeypatch.setattr(cli, "WORKSPACE", tmp_path / "workspace")

        with pytest.raises(SystemExit) as exc:
            cli.run()

        assert exc.value.code == 0
        output = capsys.readouterr()
        assert output.out == f"{csp.__version__}\n"
        assert output.err == ""
