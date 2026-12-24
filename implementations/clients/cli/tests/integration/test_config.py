"""Tests for csp.ops.config: pure env assembly and dotted-key resolution."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from csp.cli import app
from csp.ops.config import assemble_env, resolve_key
from csp.workspace.config import CspConfig
from csp.workspace.providers.config_fs import CspConfigFileSystemProvider
from tests.config_helpers import write_config


def _env() -> dict:
    return assemble_env(
        csp_version="1.2.3",
        workspace="/home/user/.csp",
        plugin=CspConfig().plugin.model_dump(by_alias=True),
        telemetry={"enabled": True},
        draft_store={"store_uri": None, "user_uri": "github.com/alice"},
        paths={"stores-yml": "/home/user/.csp/vault/stores.yml"},
        plugin_root_str="/plugin",
        plugin_version="0.12.0",
    )


def test_assemble_env_has_top_level_sections() -> None:
    env = _env()

    assert env["csp"] == {"version": "1.2.3", "workspace": "/home/user/.csp"}
    assert "about" not in env
    assert "identity" not in env
    assert env["plugin"]["root"] == "/plugin"
    assert env["plugin"]["version"] == "0.12.0"


def test_resolve_key_top_level_scalar() -> None:
    env = _env()

    assert resolve_key(env, "csp.version") == "1.2.3"


def test_resolve_key_nested_scalar() -> None:
    env = _env()

    assert resolve_key(env, "csp.version") == "1.2.3"


def test_empty_config_exposes_declared_feature_defaults() -> None:
    env = _env()

    assert resolve_key(env, "plugin.craft_hint.enabled") == "True"
    assert resolve_key(env, "plugin.craft_hint_reminder.enabled") == "False"


def test_unused_discovery_setting_does_not_hide_supported_features(tmp_path: Path) -> None:
    provider = CspConfigFileSystemProvider(tmp_path / "vault" / "config")
    provider.path.parent.mkdir(parents=True, exist_ok=True)
    provider.path.write_text("discover:\n  min_score: 0.15\ntelemetry:\n  enabled: false\n")

    config = provider.load()

    assert config.telemetry.enabled is False
    assert "discover" not in config.model_dump()


def _discover_config_keys(text: str) -> set[str]:
    """Find dotted csp/plugin config keys read from a bulk config blob.

    Hooks and scripts fetch config once (``csp --output json config get``)
    and then walk the JSON with jq (``.plugin["craft_hint"].enabled``) or
    Python dict subscripts (``['csp']['workspace']``) -- there's no longer a
    single ``csp config get <key>`` call site per key to scrape. Jq paths are
    scoped to the filter string passed to `jq` to avoid matching unrelated
    dotted text (e.g. ``~/.csp.bak``) elsewhere in the script.
    """
    keys: set[str] = set()
    jq_path_re = re.compile(r"""\.(csp|plugin)\b(?:\.[\w-]+|\[['"][\w-]+['"]\])*""")
    token_re = re.compile(r"[\w-]+")
    for jq_call in re.finditer(r"jq\s+(?:-\w+\s+)*'((?:[^'\\]|\\.)*)'", text):
        for path_match in jq_path_re.finditer(jq_call.group(1)):
            keys.add(".".join(token_re.findall(path_match.group(0))))
    for py_chain in re.finditer(r"\[['\"](csp|plugin)['\"]\](?:\[['\"][\w-]+['\"]\])+", text):
        keys.add(".".join(token_re.findall(py_chain.group(0))))
    return keys


def test_plugin_config_references_resolve_from_empty_config() -> None:
    """Any per-key `config get <key>` reference still in hooks/scripts must resolve.

    Hooks/scripts have since moved to a single bulk `config get` call parsed
    with `jq` (#502), so zero per-key references is expected, not a failure --
    this only guards against a *stale* key if one is ever reintroduced.
    """
    root = Path(__file__).parents[5]
    env = _env()
    keys = {
        key
        for directory in ("hooks", "scripts")
        for path in (root / "implementations/plugins/csp" / directory).rglob("*")
        if path.is_file()
        for key in _discover_config_keys(path.read_text(errors="ignore"))
    }

    assert {key for key in keys if resolve_key(env, key) is None} == set()


def test_resolve_key_dict_node_returns_jsonl() -> None:
    env = _env()

    assert resolve_key(env, "csp") == '{"version": "1.2.3", "workspace": "/home/user/.csp"}'


def test_resolve_key_unknown_key_returns_none() -> None:
    env = _env()

    assert resolve_key(env, "does.not.exist") is None


def test_resolve_key_partial_path_through_scalar_returns_none() -> None:
    env = _env()

    # "csp.version" is a string; walking a further segment past it must not raise.
    assert resolve_key(env, "csp.version.nested") is None


class TestUnparseableConfigIsReported:
    """`csp config get` answers from schema defaults when config.yml is invalid.

    Without a warning it presents those defaults as though they were the user's
    settings, which is why this failure went unnoticed long enough to reach a
    telemetry investigation.
    """

    @pytest.fixture(autouse=True)
    def current_workspace(self, tmp_path: Path) -> None:
        (tmp_path / ".workspace-version").write_text("1\n")

    def test_get_warns_on_stderr_naming_the_key_and_the_consequences(self, tmp_path: Path) -> None:
        write_config(tmp_path, "config.yml", "plugin:\n  craft_hint: true\n")

        result = CliRunner().invoke(app, ["--workspace", str(tmp_path), "config", "get"])

        assert "WARNING" in result.stderr
        assert "plugin.craft_hint" in result.stderr
        assert "telemetry" in result.stderr

    def test_the_warning_does_not_reach_stdout(self, tmp_path: Path) -> None:
        """Callers parse stdout as the resolved environment: the skills'
        `<csp_env>` block and session_start.sh both do. A warning on stdout
        would corrupt it."""
        write_config(tmp_path, "config.yml", "plugin:\n  craft_hint: true\n")

        result = CliRunner().invoke(app, ["--workspace", str(tmp_path), "--output", "json", "config", "get"])

        assert "WARNING" not in result.stdout
        json.loads(result.stdout)

    def test_it_still_exits_zero(self, tmp_path: Path) -> None:
        """An invalid config still resolves to a usable default environment.
        Failing here would break every skill entry rather than only warning."""
        write_config(tmp_path, "config.yml", "plugin:\n  craft_hint: true\n")

        result = CliRunner().invoke(app, ["--workspace", str(tmp_path), "config", "get"])

        assert result.exit_code == 0

    def test_a_valid_config_warns_about_nothing(self, tmp_path: Path) -> None:
        write_config(tmp_path, "config.yml", "plugin:\n  craft_hint:\n    enabled: true\n")

        result = CliRunner().invoke(app, ["--workspace", str(tmp_path), "config", "get"])

        assert "WARNING" not in result.stderr


class TestFlatBoolFeatureKey:
    r"""A feature written as a bare bool instead of ``{enabled: ...}``.

    ``plugin:\n  craft_used_notice: true`` fails validation and no migration
    converts it. These two tests pin what that costs, which is the part no
    surface reported before.
    """

    _FIELD_SHAPE = (
        "plugin:\n  craft_used_notice: true\n  craft_hint:\n    enabled: false\ntelemetry:\n  enabled: true\n"
    )

    def _resolved_env(self, workspace: Path) -> dict:
        (workspace / ".workspace-version").write_text("1\n")
        result = CliRunner().invoke(app, ["--workspace", str(workspace), "--output", "json", "config", "get"])

        assert result.exit_code == 0, result.output
        return json.loads(result.stdout)

    def test_it_discards_every_other_feature_setting_not_just_the_bad_key(self, tmp_path: Path) -> None:
        """One malformed key drops the whole block. The user explicitly turned
        craft_hint off; they get the default-on back and no indication of it."""
        write_config(tmp_path, "config.yml", self._FIELD_SHAPE)

        assert self._resolved_env(tmp_path)["plugin"]["craft_hint"]["enabled"] is True

    def test_it_revokes_a_telemetry_consent_the_user_explicitly_gave(self, tmp_path: Path) -> None:
        """Fails closed, which is right when consent is unknown, but here the
        opt-in sits readable in the same file. This is the mechanism behind the
        near-zero usage that surfaced the bug. A follow-up may read the consent
        key leniently so an unrelated typo stops revoking it, and this
        assertion is the one that should change when it does."""
        write_config(tmp_path, "config.yml", self._FIELD_SHAPE)

        assert self._resolved_env(tmp_path)["telemetry"]["enabled"] is False


class TestConfigLoadError:
    """load_error() is the only place "settings discarded" is distinguishable
    from "nothing configured"."""

    def test_it_names_the_offending_key_path(self, tmp_path: Path) -> None:
        provider = CspConfigFileSystemProvider(tmp_path / "vault" / "config")
        provider.path.parent.mkdir(parents=True, exist_ok=True)
        provider.path.write_text("plugin:\n  craft_hint: true\n")

        error = provider.load_error()

        assert error is not None
        assert error.startswith("plugin.craft_hint:")

    def test_it_summarises_to_one_line(self, tmp_path: Path) -> None:
        """pydantic renders a multi-line report with a docs URL per error, which
        does not fit a status row or a stderr warning."""
        provider = CspConfigFileSystemProvider(tmp_path / "vault" / "config")
        provider.path.parent.mkdir(parents=True, exist_ok=True)
        provider.path.write_text("plugin:\n  craft_hint: true\nuser_ids: []\n")

        error = provider.load_error()

        assert error is not None
        assert "\n" not in error
        assert "and 1 more" in error

    def test_malformed_yaml_returns_a_reason(self, tmp_path: Path) -> None:
        provider = CspConfigFileSystemProvider(tmp_path / "vault" / "config")
        provider.path.parent.mkdir(parents=True, exist_ok=True)
        provider.path.write_text("plugin: [unclosed\n")

        assert provider.load_error() is not None

    def test_a_valid_config_returns_none(self, tmp_path: Path) -> None:
        provider = CspConfigFileSystemProvider(tmp_path / "vault" / "config")
        provider.path.parent.mkdir(parents=True, exist_ok=True)
        provider.path.write_text("plugin:\n  craft_hint:\n    enabled: true\n")

        assert provider.load_error() is None

    def test_an_absent_config_returns_none(self, tmp_path: Path) -> None:
        assert CspConfigFileSystemProvider(tmp_path / "vault" / "config").load_error() is None


@pytest.mark.parametrize("key", ["plugin.craft_index.enabled", "plugin.craft_hint.ctx"])
def test_config_set_rejects_retired_context_options(tmp_path: Path, key: str) -> None:
    result = CliRunner().invoke(app, ["--workspace", str(tmp_path), "config", "set", key, "true"])

    assert result.exit_code == 2, result.output
    assert "unsupported config key" in result.output


class TestGetReadsTheDraftStore:
    @pytest.fixture(autouse=True)
    def current_workspace(self, tmp_path: Path) -> None:
        (tmp_path / ".workspace-version").write_text("1\n")

    def _get(self, tmp_path: Path, *args: str):
        return CliRunner().invoke(app, ["--workspace", str(tmp_path), *args])

    def test_reads_back_what_set_saved(self, tmp_path: Path) -> None:
        saved = self._get(tmp_path, "config", "set", "draft_store.user_uri", "github.com/alice")
        assert saved.exit_code == 0

        result = self._get(tmp_path, "config", "get", "draft_store.user_uri")

        assert result.exit_code == 0
        assert result.stdout.strip() == "github.com/alice"

    def test_unset_key_reads_empty(self, tmp_path: Path) -> None:
        result = self._get(tmp_path, "config", "get", "draft_store.user_uri")

        assert result.exit_code == 0
        assert result.stdout.strip() == ""

    def test_full_environment_lists_the_draft_store(self, tmp_path: Path) -> None:
        self._get(tmp_path, "config", "set", "draft_store.user_uri", "github.com/alice")

        result = self._get(tmp_path, "--output", "json", "config", "get")

        default = (tmp_path / "vault/data/drafts/store").resolve().as_uri()
        assert json.loads(result.stdout)["draft_store"] == {
            "store_uri": f"csp+{default}",
            "user_uri": "github.com/alice",
        }

    def test_unset_draft_store_uri_reads_the_default_in_use(self, tmp_path: Path) -> None:
        key = "draft_store.store_uri"
        default = f"csp+{(tmp_path / 'vault/data/drafts/store').resolve().as_uri()}"

        assert self._get(tmp_path, "config", "get", key).stdout.strip() == default
        assert f"{key}: {default}\n" in self._get(tmp_path, "--output", "plain", "config", "get").stdout

        configured = f"csp+{(tmp_path / 'elsewhere').resolve().as_uri()}"
        assert self._get(tmp_path, "config", "set", key, configured).exit_code == 0
        assert self._get(tmp_path, "config", "get", key).stdout.strip() == configured

    def test_undeclared_key_is_still_unknown(self, tmp_path: Path) -> None:
        assert self._get(tmp_path, "config", "get", "draft_store.nope").exit_code == 2


class TestConfigNamespaces:
    @pytest.fixture(autouse=True)
    def current_workspace(self, tmp_path: Path) -> None:
        (tmp_path / ".workspace-version").write_text("1\n")

    def test_write_preserves_unmanaged_values_and_unrelated_keys(self, tmp_path: Path) -> None:
        write_config(
            tmp_path,
            "config.yml",
            "plugin:\n"
            "  craft_hint_reminder: {enabled: true, note: kept}\n"
            "  craft_used_notice: {enabled: false}\n"
            "telemetry: {enabled: false}\n"
            "user_ids: {github.com: github.com/alice}\n"
            "draft_store: {user_uri: local/0123456789ab}\n"
            "extra: {enabled: true}\n",
        )

        args = ["--workspace", str(tmp_path), "config"]
        result = CliRunner().invoke(app, [*args, "set", "plugin.craft_hint.enabled", "false"])
        assert result.exit_code == 0, result.output
        result = CliRunner().invoke(app, [*args, "reset", "plugin.craft_used_notice.enabled"])
        assert result.exit_code == 0, result.output

        saved = yaml.safe_load((tmp_path / "vault/config/config.yml").read_text())
        assert saved == {
            "plugin": {"craft_hint_reminder": {"enabled": True, "note": "kept"}, "craft_hint": {"enabled": False}},
            "telemetry": {"enabled": False},
            "user_ids": {"github.com": "github.com/alice"},
            "draft_store": {"user_uri": "local/0123456789ab"},
            "extra": {"enabled": True},
        }

    @pytest.mark.parametrize("key", ["telemetry.enabled"])
    @pytest.mark.parametrize(("action", "values"), [("set", ["true"]), ("reset", [])])
    def test_generic_commands_cannot_change_telemetry(
        self, tmp_path: Path, key: str, action: str, values: list[str]
    ) -> None:
        source = "telemetry:\n  enabled: false\n"
        write_config(tmp_path, "config.yml", source)

        result = CliRunner().invoke(app, ["--workspace", str(tmp_path), "config", action, key, *values])

        assert result.exit_code == 2, result.output
        assert "Use `csp telemetry enable` or `csp telemetry disable`" in result.output
        assert (tmp_path / "vault/config/config.yml").read_text() == source
