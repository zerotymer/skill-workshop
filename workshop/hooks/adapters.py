"""Hook adapter compatibility table (SPEC §10 BL-04).

One row per adapter: direction, events, payload schema version, the permission it
needs and, for agent adapters, which observations the client can actually report.
Observations an adapter does not list are shown as unavailable, never as zero.
The web page `/hooks/compatibility` and the docs render this table.
"""

from dataclasses import dataclass, field

from .events import SCHEMA_VERSION

OUTBOUND, INBOUND = "outbound", "inbound"
INVOKED = "skill.invoked"

# Every observation key any adapter may send, with how to validate it. Nothing else is
# accepted, so prompt text, file contents and credentials have nowhere to go.
OBSERVATIONS = {
    "outcome": "success or error",
    "duration_ms": "tool run time in milliseconds",
    "subagent": "true when a subagent invoked the skill",
}
OUTCOMES = ("success", "error")


@dataclass(frozen=True)
class Adapter:
    id: str
    name: str
    direction: str
    events: tuple[str, ...]
    permission: str
    observations: tuple[str, ...] = field(default=())
    template: str = ""
    schema_version: str = SCHEMA_VERSION


ADAPTERS = {
    "webhook": Adapter(
        id="webhook",
        name="Signed webhook",
        direction=OUTBOUND,
        events=("release.published", "release.rolled_back"),
        permission=(
            "Author creates, another Reviewer approves, Maintainer activates; "
            "destination listed in HOOK_ALLOWED_DESTINATIONS"
        ),
        template="Workshop-Signature: t=<unix>,v1=<hmac-sha256 hex>",
    ),
    "claude-code": Adapter(
        id="claude-code",
        name="Claude Code (PostToolUse hook, Skill tool)",
        direction=INBOUND,
        events=(INVOKED,),
        permission="service identity with a role on the skill; token scope events:write",
        observations=("outcome", "duration_ms", "subagent"),
        template="adapters/claude-code/",
    ),
    "generic": Adapter(
        id="generic",
        name="Generic client (curl)",
        direction=INBOUND,
        events=(INVOKED,),
        permission="service identity with a role on the skill; token scope events:write",
        observations=(),
        template="adapters/generic/",
    ),
}

INBOUND_CLIENTS = {a.id: a for a in ADAPTERS.values() if a.direction == INBOUND}


def observation_cells(client: str, data: dict) -> list[dict]:
    """One cell per known observation: its value, or unavailable if the client
    cannot report it."""
    adapter = INBOUND_CLIENTS.get(client)
    supported = set(adapter.observations) if adapter else set()
    observed = data.get("observations", {})
    return [
        {
            "key": key,
            "available": key in supported,
            "value": observed.get(key) if key in supported else None,
        }
        for key in OBSERVATIONS
    ]
