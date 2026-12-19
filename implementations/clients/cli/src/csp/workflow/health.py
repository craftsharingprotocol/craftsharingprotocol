"""Workspace and optional Claude Code plugin health findings."""

from __future__ import annotations

import json
import logging
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from enum import Enum
from pathlib import Path

from csp_sdk.errors import OperationError, UnauthenticatedError
from csp_sdk.model.errors import CspError
from pydantic import BaseModel

from csp import __version__
from csp.formats.auditors import AUDITORS_FILE
from csp.ops.identity import identity_host
from csp.ops.version import semver_gt
from csp.providers.auditor_process import resolve_executable
from csp.workflow.security_auditor import DEFAULT_AUDITOR, default_registry
from csp.workflow.validation import validate_standard_files
from csp.workspace import Workspace
from csp.workspace.env import is_csp_plugin_key, resolve_plugin_root
from csp.workspace.providers.claude_settings import load_claude_settings, missing_workspace_permissions
from csp.workspace.providers.plugins_fs import PluginsFileSystemProvider
from csp.workspace.vault import display_path

_log = logging.getLogger(__name__)

_PYTHON_MIN = (3, 11)

# Stable finding IDs shared by readiness reports and session-start guidance.
PYTHON_VERSION_ID = "python311"
CONFIG_PARSE_ID = "config"
PLUGIN_ACTIVE_ID = "csp-plugin"
DRAFT_IDENTITY_ID = "draft-identity"
LAYOUT_ID = "workspace-layout"


class Severity(str, Enum):
    ok = "ok"
    warning = "warning"
    error = "error"


class HealthCheck(BaseModel):
    """One environment health finding: a severity, a message, and how to fix it."""

    id: str
    severity: Severity
    message: str
    fix_command: str | None = None
    interactive: bool = False  # True: CSP reports this but never runs the fix itself.


def required_file_checks(ws: Workspace) -> list[tuple[str, Path]]:
    """Return ``(id, path)`` pairs for every file/directory `csp init` must create."""
    return [
        ("workspace", ws.root),
        ("vault", ws.vault.root),
        (ws.vault.stores_yml.name, ws.vault.stores_yml),
        ("analytics-dir", ws.analytics_dir),
        ("config.yml", ws.config_fs_provider().path),
        (AUDITORS_FILE, ws.auditors_fs_provider().path),
    ]


def old_layout_paths(ws: Workspace) -> list[Path]:
    """Configuration files from the layout that kept them beside the vault, which CSP no longer reads."""
    candidates = (
        ws.root / "config.yml",
        ws.root / "servers.yml",
        ws.root / "auditors.yml",
        ws.vault.root / "stores.yml",
        ws.vault.root / "ranker-preferences",
        ws.vault.root / "craft-state",
        ws.vault.root / "declines",
        ws.root / "analytics",
        ws.root / "fetched",
        ws.root / "local" / "drafts",
    )
    return [path for path in candidates if path.exists()]


def layout_message(ws: Workspace, found: list[Path]) -> str:
    names = ", ".join(display_path(path) for path in found)
    return (
        f"{display_path(ws.root)} holds files from an older workspace layout ({names}). "
        "CSP does not read or migrate them. Move the workspace aside, run `csp init workspace` for a fresh one, "
        "and copy over what you need"
    )


def _draft_identity_missing(ws: Workspace) -> bool:
    """Whether the config parses and names no draft identity. An unreadable config is reported elsewhere."""
    try:
        return ws.identity.draft_user_uri() is None
    except (OSError, ValueError):
        return False


def _check_required_files(ws: Workspace) -> list[HealthCheck]:
    checks: list[HealthCheck] = []
    for check_id, path in required_file_checks(ws):
        if check_id in {ws.vault.stores_yml.name, "config.yml", AUDITORS_FILE}:
            valid = path.is_file()
        else:
            valid = path.is_dir()
        if not valid:
            checks.append(
                HealthCheck(
                    id=check_id,
                    severity=Severity.error,
                    message=f"{check_id} is missing or has the wrong file type",
                    fix_command="csp init workspace",
                )
            )
    if _draft_identity_missing(ws):
        checks.append(
            HealthCheck(
                id=DRAFT_IDENTITY_ID,
                severity=Severity.error,
                message="draft_store.user_uri is not set",
                fix_command="csp init workspace",
            )
        )
    if sys.version_info < _PYTHON_MIN:
        checks.append(
            HealthCheck(
                id=PYTHON_VERSION_ID,
                severity=Severity.error,
                message=f"python {_PYTHON_MIN[0]}.{_PYTHON_MIN[1]}+ is required",
                fix_command=None,
                interactive=True,
            )
        )
    return checks


def _check_auditors(ws: Workspace) -> list[HealthCheck]:
    """Report an auditor registry that cannot run. A missing one is a required-file finding.

    Auditors are edited by hand, so each finding names the file and, where CSP knows it,
    the exact line to write.
    """
    provider = ws.auditors_fs_provider()
    if not provider.path.is_file():
        return []
    try:
        registry = provider.load()
    except ValueError as exc:
        return [
            HealthCheck(
                id=AUDITORS_FILE,
                severity=Severity.error,
                message=f"{exc}. Edit {provider.path}",
                interactive=True,
            )
        ]
    default = default_registry().auditors[DEFAULT_AUDITOR].command
    checks = []
    for name, registration in sorted(registry.auditors.items()):
        executable = registration.command[0]
        if resolve_executable(executable, provider.path.parent) is not None:
            continue
        message = f"auditor {name!r} cannot start: {executable} is not an executable program"
        if registration.command[1 : len(default)] == default[1:]:
            fixed = [default[0], *registration.command[1:]]
            message += f". In {provider.path}, set its command to {json.dumps(fixed)}"
        else:
            message += f". Edit its command in {provider.path}"
        checks.append(HealthCheck(id=f"auditor-{name}", severity=Severity.error, message=message, interactive=True))
    return checks


def run_workspace_checks(ws: Workspace) -> list[HealthCheck]:
    """Inspect local setup without writing files, resolving accounts, or starting backends."""
    checks = _check_required_files(ws)
    if found := old_layout_paths(ws):
        checks.append(
            HealthCheck(id=LAYOUT_ID, severity=Severity.error, message=layout_message(ws, found), interactive=True)
        )
    checks.extend(_check_auditors(ws))
    config_check = _check_config_parses(ws)
    if config_check is not None:
        checks.append(config_check)
        return checks
    for check_id, inspect in (
        (ws.vault.stores_yml.name, ws.vault.stores_fs_provider().registrations),
        ("servers.yml", ws.servers_fs_provider().load),
        ("draft-store", ws.draft_store_fs_provider().validate),
    ):
        try:
            inspect()
        except (OperationError, CspError, OSError, ValueError) as exc:
            checks.append(
                HealthCheck(
                    id=check_id,
                    severity=Severity.error,
                    message=str(exc),
                    fix_command="csp init workspace" if check_id == "draft-store" else None,
                )
            )
    return checks


def _plugin_active(ws: Workspace) -> bool:
    """Return ``True`` if the csp plugin is resolvable or enabled in Claude settings."""
    if resolve_plugin_root(os.environ.get("CLAUDE_PLUGIN_ROOT")) is not None:
        return True
    try:
        data = load_claude_settings(ws.claude_settings)
        plugins = data.get("plugins") or []
        enabled = data.get("enabledPlugins") or {}
        return "csp" in plugins or any(is_csp_plugin_key(k) and enabled[k] for k in enabled)
    except (OSError, KeyError, ValueError):
        return False


def _check_plugin_active(ws: Workspace) -> HealthCheck | None:
    if _plugin_active(ws):
        return None
    return HealthCheck(
        id=PLUGIN_ACTIVE_ID,
        severity=Severity.error,
        message="csp plugin is not active for this Claude Code session",
        fix_command=None,
        interactive=True,
    )


def _check_plugin_version() -> HealthCheck | None:
    """Report a plugin whose ``plugin.json`` version differs from the installed csp.

    The plugin and the CLI update separately, so they can drift. Skills then
    call commands the CLI lacks, or CLI-run agents get prompts that disagree
    with the paths and permissions the CLI grants (#907). The SessionStart
    hook ``sync_cli_version.sh`` reinstalls the CLI to match the plugin, so a
    mismatch that survives it means that sync failed or the plugin cache is
    stale.
    """
    root = resolve_plugin_root(os.environ.get("CLAUDE_PLUGIN_ROOT"))
    if root is None:
        return None
    plugin_version = PluginsFileSystemProvider().plugin_version(root)
    if plugin_version in ("unknown", __version__):
        return None
    if semver_gt(__version__, plugin_version):
        advice = "update the csp plugin"
        fix_command = None
    else:
        advice = "reinstall csp to match the plugin"
        fix_command = f"bash {root / 'scripts' / 'install_csp_cli.sh'} --force"
    return HealthCheck(
        id="plugin-version",
        severity=Severity.error,
        message=f"csp plugin is at {plugin_version!r}, installed csp is {__version__!r}: {advice}",
        fix_command=fix_command,
        interactive=True,
    )


def _check_auth(ws: Workspace, store_host: str | None) -> HealthCheck | None:
    """Auth is ``ok`` iff the local identity resolves -- via the 24h identity
    cache, or a live ``gh api user`` on a cache miss. Shares the cache with
    ``csp status``'s namespace lookup and ``csp config get``, so this never
    triggers its own separate ``gh auth status`` round trip.
    """
    try:
        ws.identity.resolve(host=store_host)
    except UnauthenticatedError:
        return HealthCheck(
            id="auth",
            severity=Severity.error,
            message="not authenticated with the store backend",
            fix_command="gh auth login",
            interactive=True,
        )
    return None


def _check_identity_coverage(ws: Workspace) -> HealthCheck | None:
    """Summarize how many gh-authenticated hosts have a pinned identity in config.yml.

    The identity cache and ``gh api user`` fallback resolve unpinned identities.
    Network search uses ``identity_hosts`` from config.yml's ``user_ids`` map
    rather than ``gh``'s ambient auth state. Its fallback covers a single host;
    multi-host setups benefit from pinning. Reports a count across every host
    ``gh`` knows about, mirroring ``_check_validation``.
    """
    discoverable = ws.identity.discoverable()
    if len(discoverable) <= 1:
        return None
    configured = ws.identity.configured()
    missing = {host: uri for host, uri in discoverable.items() if host not in configured}
    if not missing:
        return None
    total = len(discoverable)
    covered = total - len(missing)
    return HealthCheck(
        id="identity-coverage",
        severity=Severity.warning,
        message=(
            f"{covered} of {total} gh-authenticated {_plural('host', total)} have a pinned identity "
            f"(config.yml user_ids) -- network discovery won't cover: {', '.join(missing)}"
        ),
        fix_command="; ".join(f"csp config set-user-id {uri}" for uri in missing.values()),
    )


def _plugin_dir_in_environment() -> bool:
    """The scratch environment names a ``--plugin-dir`` plugin here, because it has no ``enabledPlugins`` entry."""
    value = os.environ.get("CSP_PLUGIN_DIR")
    return bool(value) and Path(value).is_dir()


def _check_hook_enabled(ws: Workspace) -> HealthCheck | None:
    if _plugin_dir_in_environment():
        return None
    try:
        settings = load_claude_settings(ws.claude_settings)
        plugins_list = settings.get("plugins") or []
        enabled_map = settings.get("enabledPlugins") or {}
        enabled = "csp" in plugins_list or any(is_csp_plugin_key(k) and enabled_map[k] for k in enabled_map)
    except (OSError, ValueError):
        enabled = False
    if enabled:
        return None
    return HealthCheck(
        id="hook-enabled",
        severity=Severity.warning,
        message=f"csp plugin hooks are not enabled in Claude settings ({display_path(ws.claude_settings)})",
        fix_command=None,
        interactive=True,
    )


def _workspace_permissions_declined(ws: Workspace) -> bool:
    """Whether the user declined the permissions. An unreadable config is reported elsewhere."""
    try:
        return not ws.config_fs_provider().load().plugin.workspace_permissions.enabled
    except (OSError, ValueError):
        return False


def _check_workspace_permissions(ws: Workspace) -> HealthCheck | None:
    """Check workspace permissions inherited by native CSP subagents, unless the user declined them."""
    if _workspace_permissions_declined(ws):
        return None
    missing = missing_workspace_permissions(ws.claude_settings, display_path(ws.root))
    if not missing:
        return None
    workspace_path = display_path(ws.root)
    return HealthCheck(
        id="workspace-permissions",
        severity=Severity.warning,
        message=(
            f"Claude settings are missing workspace permissions CSP subagents need on {workspace_path}: "
            f"{', '.join(missing)}"
        ),
        fix_command="csp init plugin",
        interactive=True,
    )


# Display labels for `ValidationResult.type`, so health messages name the CSP
# entity (Craft, Stores, ...) rather than the generic "file" it happens to be
# stored as.
_KIND_LABELS = {
    "craft": "Craft",
    "stores": "Stores",
    "store_metadata": "Store Metadata",
    "preferences": "Preferences",
}


def _kind_label(kind: str | None) -> str:
    return _KIND_LABELS.get(kind or "", (kind or "file").replace("-", " ").title())


def _plural(word: str, n: int) -> str:
    """Pluralize *word* for *n*, skipping words already plural (e.g. "Stores")."""
    if n == 1 or word.endswith("s"):
        return word
    return f"{word}s"


def _describe_failed_files(failed_files: list) -> list[str]:
    """One "N Kind(s) failed validation" part per distinct entity kind."""
    counts: dict[str | None, int] = {}
    for r in failed_files:
        counts[r.type] = counts.get(r.type, 0) + 1
    return [f"{n} {_plural(_kind_label(kind), n)} failed validation" for kind, n in counts.items()]


def _check_validation(ws: Workspace) -> HealthCheck | None:
    """Summarize workspace file checks into one health entry."""
    failed_files = [result for result in validate_standard_files(ws) if result.status != "valid"]
    if not failed_files:
        return None
    return HealthCheck(
        id="validate",
        severity=Severity.error,
        message=", ".join(_describe_failed_files(failed_files)),
    )


def _check_config_parses(ws: Workspace) -> HealthCheck | None:
    """Report a present-but-invalid config.yml, which is otherwise silent.

    No ``fix_command``: `csp config set` loads the file before writing, so it
    refuses to run until the file already parses, and there is no other command
    that repairs it. Marked interactive with the offending key named in the
    message, which is what actually makes the hand-edit a one-liner.
    """
    error = ws.config_fs_provider().load_error()
    if error is None:
        return None
    return HealthCheck(
        id=CONFIG_PARSE_ID,
        severity=Severity.error,
        message=(
            f"config.yml could not be read ({error}); until it parses, every feature "
            f"setting in it is ignored in favour of defaults and anonymous telemetry "
            f"stays off. Edit {ws.config_fs_provider().path}"
        ),
        fix_command=None,
        interactive=True,
    )


def run_health_checks(ws: Workspace, *, network: bool = True, plugin: bool = False) -> list[HealthCheck]:
    """Run every environment health check and return the ones that are not clean.

    With ``network=False``, skip GitHub authentication and identity coverage checks.
    """
    destinations = ws.identity.github_destinations() if network else ()
    target_host = identity_host(destinations) if destinations else None
    github_configured = network and any(entry.is_github for entry in ws.rpc_servers().values())

    if target_host is not None:
        with ThreadPoolExecutor(max_workers=3) as pool:
            fut_auth = pool.submit(_check_auth, ws, target_host)
            fut_identity_coverage = pool.submit(_check_identity_coverage, ws)
            fut_validate = pool.submit(_check_validation, ws)
            auth_check = fut_auth.result()
            identity_coverage_check = fut_identity_coverage.result()
            validate_check = fut_validate.result()
    else:
        auth_check = None
        identity_coverage_check = _check_identity_coverage(ws) if github_configured else None
        validate_check = _check_validation(ws)

    checks: list[HealthCheck] = []
    checks.extend(_check_required_files(ws))
    checks.extend(_check_auditors(ws))
    config_check = _check_config_parses(ws)
    if config_check is not None:
        checks.append(config_check)
    if auth_check is not None:
        checks.append(auth_check)
    if identity_coverage_check is not None:
        checks.append(identity_coverage_check)
    if plugin:
        checks.extend(run_plugin_checks(ws))
    if validate_check is not None:
        checks.append(validate_check)
    return checks


def run_plugin_checks(ws: Workspace) -> list[HealthCheck]:
    """Read Claude plugin readiness without initializing workspace or host state."""
    return [
        check
        for check in (
            _check_plugin_version(),
            _check_plugin_active(ws),
            _check_hook_enabled(ws),
            _check_workspace_permissions(ws),
        )
        if check is not None
    ]
