"""Outbound hook events and their envelope (SPEC §10 hook contract).

Every payload carries the common envelope: event_id, event_type, schema_version,
occurred_at, workspace_id, skill_id and package_digest, plus event-specific `data`.
Consumers deduplicate by source and event_id.
"""

import uuid
from dataclasses import dataclass

from django.utils import timezone

SCHEMA_VERSION = "1"


@dataclass(frozen=True)
class EventType:
    name: str
    description: str


EVENTS = {
    "release.published": EventType(
        "release.published", "A revision became the current release of a skill."
    ),
    "release.rolled_back": EventType(
        "release.rolled_back", "A skill's release pointer moved back to an earlier revision."
    ),
}
EXAMPLE_DIGEST = "sha256:" + "0" * 64
EXAMPLE_PREVIOUS = "sha256:" + "1" * 64


def envelope(
    event_type: str,
    *,
    workspace_id: int,
    skill_id: int,
    package_digest: str,
    data: dict,
    event_id: str | None = None,
    occurred_at=None,
) -> dict:
    return {
        "event_id": event_id or str(uuid.uuid4()),
        "event_type": event_type,
        "schema_version": SCHEMA_VERSION,
        "occurred_at": (occurred_at or timezone.now()).isoformat(),
        "workspace_id": workspace_id,
        "skill_id": skill_id,
        "package_digest": package_digest,
        "data": data,
    }


def example_payload(event_type: str, workspace, skill=None) -> dict:
    """A realistic fixture for dry runs, using the real scope and current release if any."""
    current = getattr(skill, "published_revision", None) if skill is not None else None
    digest = current.digest if current is not None else EXAMPLE_DIGEST
    name = skill.name if skill is not None else "example-skill"
    data = {"skill": name, "action": event_type.split(".", 1)[1]}
    if event_type == "release.rolled_back":
        data["previous_digest"] = EXAMPLE_PREVIOUS
    else:
        data["previous_digest"] = None
    return envelope(
        event_type,
        workspace_id=workspace.pk,
        skill_id=skill.pk if skill is not None else 0,
        package_digest=digest,
        data=data,
        event_id="00000000-0000-4000-8000-000000000000",
    )
