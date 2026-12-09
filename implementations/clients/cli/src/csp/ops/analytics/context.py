"""Build optional attribution from values observed by an application adapter."""

import re
from collections.abc import Mapping

from csp.formats.events import CallerContext, ClientName


def observed_context(
    client_name: ClientName,
    client_version: str,
    *,
    agent_host_name: object = None,
    agent_host_version: object = None,
    agent_name: object = None,
    agent_version: object = None,
    conversation_id: object = None,
) -> CallerContext:
    values = {
        "agent_host_name": agent_host_name,
        "agent_host_version": agent_host_version,
        "agent_name": agent_name,
        "agent_version": agent_version,
        "conversation_id": conversation_id,
    }
    observed = {
        key: value for key, value in values.items() if isinstance(value, str) and value.strip() and len(value) <= 120
    }
    return CallerContext.model_validate({"client_name": client_name, "client_version": client_version, **observed})


def environment_context(client_version: str, environ: Mapping[str, str]) -> CallerContext:
    """Resolve attribution from unambiguous host-provided metadata."""
    session_keys = {"codex": "CODEX_THREAD_ID", "claude-code": "CLAUDE_CODE_SESSION_ID"}
    agent_host_name = agent_host_version = None
    identity = environ.get("AI_AGENT", "")
    if identity:
        match = re.fullmatch(r"(claude-code|devin)_([^_]+)_(agent|harness)", identity)
        if match:
            agent_host_name, agent_host_version = match.group(1, 2)
    else:
        sessions = {name: environ[key] for name, key in session_keys.items() if environ.get(key, "").strip()}
        if len(sessions) == 1:
            agent_host_name = next(iter(sessions))
        elif not sessions and environ.get("CLAUDECODE") == "1":
            agent_host_name = "claude-code"
    session_key = session_keys.get(agent_host_name or "")
    return observed_context(
        "cli",
        client_version,
        agent_host_name=agent_host_name,
        agent_host_version=agent_host_version,
        conversation_id=environ.get(session_key) if session_key else None,
    )
