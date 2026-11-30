"""Agent -> Workshop events: `skill.invoked` observations (SPEC §10 BL-04).

Only a service identity with a role on the skill may report, with a token holding
`events:write`. Workshop checks that the workspace, skill and revision agree and are
visible to that identity. `data` accepts only the client name, its version and the
observations its adapter supports, so prompt text, file contents and credentials
are rejected. Reports are deduplicated by (source identity, event_id).
"""

import re
import uuid

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils.dateparse import parse_datetime

from workshop.access import policy
from workshop.access.policy import Action, Forbidden, NotVisible
from workshop.skills.models import Skill

from . import adapters
from .events import SCHEMA_VERSION
from .models import AgentObservation

ENVELOPE_KEYS = {
    "event_id",
    "event_type",
    "schema_version",
    "occurred_at",
    "workspace_id",
    "skill_id",
    "package_digest",
    "data",
}
DATA_KEYS = {"client", "client_version", "observations"}
CLIENT_VERSION = re.compile(r"^[A-Za-z0-9._+-]{1,64}$")
MAX_DURATION_MS = 24 * 3600 * 1000


class InboundDisabled(LookupError):
    """Agent events are not enabled on this server."""


class ObservationInvalid(ValueError):
    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


class ObservationConflict(ValueError):
    """The same event ID was already reported with different content."""


def _int(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _check_observations(client: str, observations, errors: list[str]) -> dict:
    if not isinstance(observations, dict):
        errors.append("data.observations must be an object")
        return {}
    supported = set(adapters.INBOUND_CLIENTS[client].observations)
    for key in sorted(set(observations) - supported):
        if key in adapters.OBSERVATIONS:
            errors.append(f"client {client!r} cannot report {key!r}")
        else:
            errors.append(f"unknown observation {key!r}")
    if "outcome" in observations and observations["outcome"] not in adapters.OUTCOMES:
        errors.append(f"outcome must be one of {list(adapters.OUTCOMES)}")
    if "duration_ms" in observations:
        duration = _int(observations["duration_ms"])
        if duration is None or not 0 <= duration <= MAX_DURATION_MS:
            errors.append("duration_ms must be an integer of milliseconds")
    if "subagent" in observations and not isinstance(observations["subagent"], bool):
        errors.append("subagent must be true or false")
    return observations


def parse(payload) -> dict:
    """Check the envelope and data shape; return normalized fields or raise."""
    if not isinstance(payload, dict):
        raise ObservationInvalid(["the body must be a JSON object"])
    errors: list[str] = []
    missing = ENVELOPE_KEYS - set(payload)
    extra = set(payload) - ENVELOPE_KEYS
    if missing:
        errors.append(f"missing fields: {', '.join(sorted(missing))}")
    if extra:
        errors.append(f"unknown fields: {', '.join(sorted(extra))}")
    if errors:
        raise ObservationInvalid(errors)

    if payload["event_type"] != adapters.INVOKED:
        errors.append(f"event_type must be {adapters.INVOKED!r}")
    if payload["schema_version"] != SCHEMA_VERSION:
        errors.append(f"schema_version must be {SCHEMA_VERSION!r}")
    try:
        event_id = uuid.UUID(str(payload["event_id"]))
    except ValueError:
        event_id = None
        errors.append("event_id must be a UUID")
    occurred_at = (
        parse_datetime(payload["occurred_at"]) if isinstance(payload["occurred_at"], str) else None
    )
    if occurred_at is None or occurred_at.tzinfo is None:
        errors.append("occurred_at must be an ISO 8601 time with an offset")
    workspace_id, skill_id = _int(payload["workspace_id"]), _int(payload["skill_id"])
    if workspace_id is None or skill_id is None:
        errors.append("workspace_id and skill_id must be integers")
    if not isinstance(payload["package_digest"], str):
        errors.append("package_digest must be a string")

    data = payload["data"]
    clean_data: dict = {}
    if not isinstance(data, dict):
        errors.append("data must be an object")
    else:
        for key in sorted(set(data) - DATA_KEYS):
            errors.append(f"unknown data field {key!r}")
        client = data.get("client")
        if client not in adapters.INBOUND_CLIENTS:
            errors.append(f"data.client must be one of {sorted(adapters.INBOUND_CLIENTS)}")
        else:
            clean_data["client"] = client
            if "client_version" in data:
                version = data["client_version"]
                if not isinstance(version, str) or not CLIENT_VERSION.match(version):
                    errors.append("data.client_version must be a short version string")
                else:
                    clean_data["client_version"] = version
            clean_data["observations"] = _check_observations(
                client, data.get("observations", {}), errors
            )
    if errors:
        raise ObservationInvalid(errors)
    return {
        "event_id": event_id,
        "occurred_at": occurred_at,
        "workspace_id": workspace_id,
        "skill_id": skill_id,
        "package_digest": payload["package_digest"],
        "data": clean_data,
    }


def _target(actor, fields):
    """Resolve the skill and revision as this identity may see them."""
    skill = Skill.objects.filter(pk=fields["skill_id"]).select_related("workspace").first()
    if skill is None or not policy.visible_skills(actor).filter(pk=skill.pk).exists():
        raise NotVisible(fields["skill_id"])
    # A role on the skill is required; public visibility alone does not allow reporting.
    if not policy.can(actor, Action.READ, skill):
        raise Forbidden("this identity has no role on the skill")
    if skill.workspace_id != fields["workspace_id"]:
        raise ObservationInvalid(["workspace_id does not match the skill's workspace"])
    revision = policy.get_visible_revision(actor, skill, fields["package_digest"])
    return skill, revision


def _same(existing: AgentObservation, skill, revision, fields) -> bool:
    """A resend may carry a later occurred_at (the sender retried); the first one is kept."""
    return (
        existing.skill_id == skill.pk
        and existing.revision_id == revision.pk
        and existing.data == fields["data"]
    )


def record(actor, payload) -> tuple[AgentObservation, bool]:
    """Store one report. Returns (observation, created); a repeat returns the original."""
    if not settings.HOOK_INBOUND_ENABLED:
        raise InboundDisabled()
    if not policy.is_service(actor):
        raise Forbidden("agent events are accepted from service identities only")
    fields = parse(payload)
    skill, revision = _target(actor, fields)
    existing = AgentObservation.objects.filter(source=actor, event_id=fields["event_id"]).first()
    if existing is None:
        try:
            with transaction.atomic():
                observation = AgentObservation.objects.create(
                    source=actor,
                    event_id=fields["event_id"],
                    event_type=adapters.INVOKED,
                    client=fields["data"]["client"],
                    workspace_id=skill.workspace_id,
                    skill=skill,
                    revision=revision,
                    occurred_at=fields["occurred_at"],
                    data=fields["data"],
                )
            return observation, True
        except IntegrityError:  # reported concurrently
            existing = AgentObservation.objects.get(source=actor, event_id=fields["event_id"])
    if not _same(existing, skill, revision, fields):
        raise ObservationConflict(f"event {fields['event_id']} was reported with other content")
    return existing, False


def activity(actor, skill, limit: int = 50) -> list[dict]:
    """Recent observations for candidate viewers, with unavailable cells marked."""
    if not policy.can(actor, Action.READ_CANDIDATE, skill):
        return []
    rows = skill.observations.select_related("revision")[:limit]
    return [
        {
            "observation": row,
            "digest": row.revision.digest,
            "cells": adapters.observation_cells(row.client, row.data),
        }
        for row in rows
    ]


def as_json(observation: AgentObservation) -> dict:
    return {
        "event_id": str(observation.event_id),
        "event_type": observation.event_type,
        "skill_id": observation.skill_id,
        "workspace_id": observation.workspace_id,
        "package_digest": observation.revision.digest,
        "occurred_at": observation.occurred_at.isoformat(),
        "data": observation.data,
    }
