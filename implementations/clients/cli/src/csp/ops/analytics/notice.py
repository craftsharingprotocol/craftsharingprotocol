"""The telemetry disclosure, rendered from the definitions that build each batch."""

from __future__ import annotations

from csp.ops.analytics.definitions import EventDefinition, all_event_definitions

NOTICE_VERSION = 1

EVENT_SUMMARIES: dict[str, str] = {
    "csp.operation.completed": "How often each CSP command ran, and whether it succeeded",
    "csp.skill.read": "Which plugin skill files an agent read",
    "csp.craft.loaded": "How often a craft was loaded into a session",
    "csp.error.captured": "An unexpected CSP error, as a diagnostic report",
}

DIMENSION_DESCRIPTIONS: dict[str, str] = {
    "csp.operation.name": "the command name, never its arguments",
    "csp.client.name": "which CSP client ran it",
    "csp.client.version": "the CSP version",
    "csp.agent_host.name": "which agent host ran it, such as claude-code or codex",
    "csp.agent_host.version": "the agent host version",
    "csp.telemetry.environment": "whether the activity was development or test activity",
    "gen_ai.skill.name": "the skill name",
    "gen_ai.skill.resource.name": "the file read within a CSP skill",
    "csp.craft.id": "the craft's opaque ID, not its name or content",
}

ERROR_PROPERTIES: dict[str, str] = {
    "$exception_list": "the exception type names, and the CSP source files, functions and lines they passed through",
    "$exception_level": "a fixed severity label",
    "$exception_handled": "a fixed flag marking the error as unhandled",
    "$exception_fingerprint": "a hash that groups identical errors",
    "csp.error.truncated": "whether the report was shortened",
    "$python_version": "the Python version",
    "$os": "the operating system family: linux, darwin, win32 or other",
}

BATCH_PROPERTIES: dict[str, str] = {
    "distinct_id": "a random ID for this workspace",
    "$lib": "the fixed label csp-cli",
    "csp.agg.date": "the day, with no time of day",
    "$process_person_profile": "a fixed flag that stops the service building a person profile",
    "$geoip_disable": "a fixed flag that turns off location lookup",
}

NEVER_SENT = (
    "craft names or content",
    "search terms",
    "paths to your own files, folders or projects",
    "store addresses",
    "command arguments",
    "error messages",
    "conversation text or IDs",
    "usernames, email addresses or GitHub identities",
    "the time of day of any event",
)

CONTROLS = (
    "`csp telemetry status` shows whether telemetry is on.",
    "`csp telemetry preview` shows the exact batch before it is sent.",
    "`csp telemetry disable` turns it off and discards anything queued.",
    "`CSP_TELEMETRY=0` turns it off for one process and its children.",
)


def event_properties(spec: EventDefinition) -> dict[str, str]:
    """Plain-language description of each property an event of this kind carries, by wire key."""
    properties = {name: DIMENSION_DESCRIPTIONS[name] for name in spec.dimensions if name != "csp.error.fingerprint"}
    if spec.event_name == "csp.error.captured":
        properties.update(ERROR_PROPERTIES)
    return properties


def count_keys(spec: EventDefinition) -> tuple[str, ...]:
    return tuple(f"csp.agg.{key}" for key in spec.tally.properties(spec.tally.seed()))


def documented_keys() -> set[str]:
    """Every wire property key the disclosure accounts for."""
    keys = set(BATCH_PROPERTIES)
    for spec in all_event_definitions():
        keys.update(event_properties(spec))
        keys.update(count_keys(spec))
    return keys


def render_events() -> str:
    """The per-event list of what is sent."""
    lines: list[str] = []
    for spec in all_event_definitions():
        lines.append(f"- {EVENT_SUMMARIES[spec.event_name]}.")
        lines.extend(f"  - {description}" for description in event_properties(spec).values())
    return "\n".join(lines)


def render_body() -> str:
    return "\n".join(
        [
            "What is sent, grouped by day:",
            render_events(),
            "",
            "Every batch also carries:",
            *(f"- {description}" for description in BATCH_PROPERTIES.values()),
            "",
            "The workspace ID links one workspace's activity across days. It is not a name or an account.",
            "",
            "What is never sent:",
            *(f"- {item}" for item in NEVER_SENT),
            "",
            "Telemetry goes to PostHog, a hosted analytics service, in its US region.",
            "PostHog receives the IP address of each request, as any web service does.",
            "The project is set not to store IP addresses with events.",
            "",
            "Control:",
            *(f"- {item}" for item in CONTROLS),
        ]
    )


def render_notice() -> str:
    return "\n".join(
        [
            "CSP product telemetry",
            "",
            "CSP can send daily usage statistics and error reports to the CSP team.",
            "This text is generated from the code that builds each batch.",
            "",
            render_body(),
        ]
    )
