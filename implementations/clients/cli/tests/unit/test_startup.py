"""Tests for the pure argv/environ resolvers in ``csp.commands._startup``.

Each resolver takes its inputs explicitly (no ``sys.argv``/``os.environ``
reads), so these exercise them directly rather than through the CLI.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from csp.commands._startup import (
    debug_requested,
    resolve_mode,
    resolve_workspace,
    resolve_workspace_override,
    strip_global_argv,
)


class TestOutputMode:
    def test_resolve_mode_defaults_to_rich_with_no_flag_or_env(self) -> None:
        assert resolve_mode([], {}) == "rich"

    def test_resolve_mode_reads_output_flag_with_separate_value(self) -> None:
        assert resolve_mode(["--output", "plain"], {}) == "plain"

    def test_resolve_mode_reads_output_flag_with_equals_form(self) -> None:
        assert resolve_mode(["--output=json"], {}) == "json"

    def test_resolve_mode_ignores_invalid_flag_value_and_falls_through(self) -> None:
        assert resolve_mode(["--output", "bogus"], {}) == "rich"

    def test_resolve_mode_ignores_output_flag_with_no_trailing_value(self) -> None:
        assert resolve_mode(["--output"], {}) == "rich"

    def test_resolve_mode_reads_csp_output_env_var_case_insensitively(self) -> None:
        assert resolve_mode([], {"CSP_OUTPUT": "JSON"}) == "json"

    def test_resolve_mode_ignores_invalid_csp_output_env_var(self) -> None:
        assert resolve_mode([], {"CSP_OUTPUT": "bogus"}) == "rich"

    def test_resolve_mode_flag_wins_over_env_var(self) -> None:
        assert resolve_mode(["--output", "plain"], {"CSP_OUTPUT": "json"}) == "plain"


class TestWorkspaceSelection:
    def test_resolve_workspace_override_absent_is_none(self) -> None:
        assert resolve_workspace_override(["craft", "search"]) is None

    def test_resolve_workspace_override_reads_flag_with_separate_value(self) -> None:
        assert resolve_workspace_override(["--workspace", "/sandbox"]) == Path("/sandbox")

    def test_resolve_workspace_override_reads_flag_with_equals_form(self) -> None:
        assert resolve_workspace_override(["--workspace=/sandbox"]) == Path("/sandbox")

    def test_resolve_workspace_override_ignores_flag_with_no_trailing_value(self) -> None:
        assert resolve_workspace_override(["--workspace"]) is None

    def test_resolve_workspace_override_wins_over_env_var(self) -> None:
        override = Path("/sandbox")
        assert resolve_workspace(override, {"CSP_WORKSPACE": "/other"}) == override

    def test_resolve_workspace_falls_back_to_env_var(self) -> None:
        assert resolve_workspace(None, {"CSP_WORKSPACE": "/sandbox"}) == Path("/sandbox")

    def test_resolve_workspace_defaults_to_home_dot_csp(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        assert resolve_workspace(None, {}) == tmp_path / ".csp"


class TestDebugFlag:
    def test_debug_requested_true_when_flag_present(self) -> None:
        assert debug_requested(["craft", "search", "--debug"]) is True

    def test_debug_requested_false_when_flag_absent(self) -> None:
        assert debug_requested(["craft", "search"]) is False


class TestGlobalArguments:
    def test_strip_global_argv_removes_output_workspace_and_debug(self) -> None:
        args = ["--output", "plain", "--workspace", "/sandbox", "--debug", "craft", "search", "needle"]
        assert strip_global_argv(args) == ["craft", "search", "needle"]

    def test_strip_global_argv_removes_equals_forms(self) -> None:
        args = ["--output=json", "--workspace=/sandbox", "craft", "search"]
        assert strip_global_argv(args) == ["craft", "search"]

    def test_strip_global_argv_leaves_unrelated_args_in_order(self) -> None:
        args = ["craft", "search", "--limit", "10"]
        assert strip_global_argv(args) == args

    def test_strip_global_argv_keeps_trailing_workspace_flag_with_no_value(self) -> None:
        # Mirrors resolve_workspace_override's own handling of this edge case: a
        # `--workspace` with nothing after it isn't a valid flag use, so it isn't
        # consumed here either -- it's left for Click to reject as a leaf-command arg.
        assert strip_global_argv(["craft", "search", "--workspace"]) == ["craft", "search", "--workspace"]
