"""Tests for implementations/plugins/csp/bin/csp, the PATH-independent resolution shim.

Claude Code appends a plugin's bin/ directory to PATH for every process it
spawns (Bash tool calls, hooks, skill shell expansions), regardless of the
user's shell rc -- appended, not prepended, so this shim only ever runs when
nothing earlier on PATH already answers to `csp`; a real `csp` the user put
on PATH themselves wins by design. `uv tool install` puts the real `csp`
binary in `~/.local/bin` (or wherever `uv tool dir --bin` points) without
ever touching PATH, so when nothing else claims `csp` first, this shim
resolves it by absolute path instead -- the exact gap #529 reports. Because
of that append ordering, every test below builds a PATH with no `csp` on it
at all (see `isolated_path`): that's the only way the shim actually gets
reached, mirroring how it's reached for real.

The shim tries, in order, and each test below drives it down exactly one path
(plus one test proving the priority order between 1 and 2 holds):
1. `uv tool dir --bin`/csp, if `uv` is on PATH and a csp binary exists there.
2. `~/.local/bin/csp`, the conventional install location, if `uv` is missing.
3. Otherwise: print an actionable error naming the install script, exit 1.

Branches 1 and 2 below install a fake `csp` stub (`_write_fake_csp`) rather
than the real CLI. The shim just `exec`s whatever it resolves to and passes
its output straight through -- it makes no assumptions about the real
binary's output, so there's nothing about the real CLI these two tests need.
What they need to prove is that the shim resolved to *this exact file at
this exact location*, and a stub that echoes one fixed, made-up version
string proves exactly that, deterministically.
"""

from __future__ import annotations

from pathlib import Path


def _write_fake_csp(path: Path, version: str) -> None:
    """Install a minimal stand-in `csp` at `path` that only answers
    `--version`, with the given fixed string -- see module docstring for why
    a controlled fake, not the real CLI, is what branches 1 and 2 need."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f'#!/bin/bash\nif [ "$1" = "--version" ]; then echo "{version}"; '
        'else echo "unexpected args: $*" >&2; exit 1; fi\n'
    )
    path.chmod(0o755)


def test_uses_uv_tool_dir_bin_csp_even_though_csp_itself_is_not_on_path(isolated_path, run_script, isolated_home):
    """Shim branch 1: `uv` is on PATH, so the shim asks `uv tool dir --bin`
    where a uv-tool-installed csp would live, and finds one there -- even
    though `csp` itself is absent from PATH. With read-only shell rc files,
    `uv tool update-shell` cannot add the tool directory to PATH. The shim
    resolves the absolute path directly.

    `uv tool dir --bin` defaults to the same `~/.local/bin` branch 2 also
    checks, so this test points it elsewhere via `UV_TOOL_BIN_DIR` and
    leaves `~/.local/bin/csp` absent. Without that, branch 2 would silently
    catch the same file at the same path and this test would keep passing
    even if branch 1's `uv tool dir --bin` lookup were broken or removed."""
    uv_bin_dir = isolated_home / "uv-tool-bin"
    fake_version = "9.9.9-uv-tool-dir-bin"
    _write_fake_csp(uv_bin_dir / "csp", fake_version)

    path_without_csp = isolated_path("uv", "git")

    result = run_script("bin/csp", "--version", env={"PATH": path_without_csp, "UV_TOOL_BIN_DIR": str(uv_bin_dir)})

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == fake_version


def test_falls_back_to_home_local_bin_csp_when_uv_itself_is_missing(isolated_path, run_script, isolated_home):
    """Shim branch 2: `uv` is not on PATH, so the shim can't run
    `uv tool dir --bin` at all and instead checks the hardcoded
    `~/.local/bin/csp` fallback path directly, finding csp there."""
    fake_version = "9.9.9-home-local-bin"
    _write_fake_csp(isolated_home / ".local" / "bin" / "csp", fake_version)

    path_without_uv_or_csp = isolated_path("git")

    result = run_script("bin/csp", "--version", env={"PATH": path_without_uv_or_csp})

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == fake_version


def test_prefers_uv_tool_dir_bin_csp_over_home_local_bin_csp_when_both_exist(isolated_path, run_script, isolated_home):
    """When a csp exists at both locations, `uv tool dir --bin` wins: the
    shim's `if` checks it first and `exec`s immediately, never reaching the
    `~/.local/bin` fallback at all. Guards the priority order in bin/csp
    against a future edit silently reversing it."""
    uv_bin_dir = isolated_home / "uv-tool-bin"
    _write_fake_csp(uv_bin_dir / "csp", "9.9.9-uv-tool-dir-bin")
    _write_fake_csp(isolated_home / ".local" / "bin" / "csp", "9.9.9-home-local-bin")

    path_without_csp = isolated_path("uv", "git")

    result = run_script("bin/csp", "--version", env={"PATH": path_without_csp, "UV_TOOL_BIN_DIR": str(uv_bin_dir)})

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "9.9.9-uv-tool-dir-bin"


def test_error_message_names_a_real_resolved_install_script_path(isolated_path, run_script, isolated_home, plugin_root):
    """Shim branch 3: `uv` is on PATH but no csp binary exists under its
    `uv tool dir --bin`, and none exists at `~/.local/bin/csp` either, so
    both lookups fail and the shim falls through to its error message.
    `isolated_home` matters here even though nothing in this test reads it
    by name: without it, `$HOME` would be the real ambient one, and a
    genuine `uv tool install`ed csp on this machine would satisfy branch 2
    and mask the failure this test needs.

    That message must name a real, existing install script path -- not a
    literal, unexpanded `${CLAUDE_PLUGIN_ROOT}` -- so a user (or an agent)
    can copy-paste it as-is to fix the problem."""
    path = isolated_path("uv")

    result = run_script("bin/csp", "--version", env={"PATH": path, "CLAUDE_PLUGIN_ROOT": str(plugin_root)})

    assert result.returncode == 1
    install_script = plugin_root / "scripts" / "install_csp_cli.sh"
    assert install_script.exists()
    assert str(install_script) in result.stderr
    assert "${CLAUDE_PLUGIN_ROOT}" not in result.stderr
