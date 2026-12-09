"""CSP CLI command registration."""

from __future__ import annotations

import typer

from csp.commands._lazy import lazy_app, lazy_group


def register_all(app: typer.Typer) -> None:
    """Register command groups without importing their implementations."""
    app.info.cls = lazy_group(
        {
            "init": lazy_app(
                "init", "csp.commands.init_cmd", rich_help_panel="SYSTEM COMMANDS", help="Initialize workspace"
            ),
            "status": lazy_app(
                "status",
                "csp.commands.status_cmd",
                rich_help_panel="SYSTEM COMMANDS",
                short_help="Show workspace status, servers, and stores",
            ),
            "servers": lazy_app(
                "servers",
                "csp.commands.servers_cmd",
                rich_help_panel="SYSTEM COMMANDS",
                help="Configure backend servers",
            ),
            "config": lazy_app(
                "config", "csp.commands.config_cmd", rich_help_panel="SYSTEM COMMANDS", help="Manage configuration"
            ),
            "craft": lazy_app("craft", "csp.commands.crafts_rpc_cmd", rich_help_panel="COMMANDS", help="Manage crafts"),
            "store": lazy_app("store", "csp.commands.stores_cmd", rich_help_panel="COMMANDS", help="Manage stores"),
            "sessions": lazy_app(
                "sessions", "csp.commands.sessions_cmd", rich_help_panel="COMMANDS", help="Manage sessions"
            ),
            "validate": lazy_app(
                "validate",
                "csp.commands.validate_cmd",
                rich_help_panel="INSPECTION COMMANDS",
                short_help="Validate crafts, preferences, and store metadata",
            ),
            "schema": lazy_app(
                "schema", "csp.commands.schema_cmd", rich_help_panel="INSPECTION COMMANDS", short_help="Inspect schemas"
            ),
            "analytics": lazy_app(
                "analytics",
                "csp.commands.analytics_cmd",
                help="Record analytics events",
                hidden=True,
            ),
            "usage": lazy_app(
                "usage",
                "csp.commands.usage_cmd",
                rich_help_panel="INSPECTION COMMANDS",
                help="Inspect CSP usage metrics",
            ),
            "workspace": lazy_app(
                "workspace",
                "csp.commands.workspace_cmd",
                rich_help_panel="SYSTEM COMMANDS",
                help="Upgrade the workspace format",
            ),
            "telemetry": lazy_app(
                "telemetry",
                "csp.commands.telemetry_cmd",
                rich_help_panel="SYSTEM COMMANDS",
                help="Control product telemetry",
            ),
        }
    )
