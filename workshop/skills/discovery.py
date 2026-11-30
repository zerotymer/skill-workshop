"""Agent Skills well-known discovery index, v0.2.0 (SPEC §10 BL-05).

The `skills` CLI (`npx skills add https://<host>[/skills/<name>]`) reads
`/.well-known/agent-skills/index.json` under the URL it is given and downloads each
entry's archive, checking its SHA-256. The CLI sends no credentials, so the index
lists only what an anonymous caller may read: for each skill, its current release
if that is public, otherwise its most recent public revision.
"""

import re

from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.urls import reverse

from workshop.access import policy

from . import services
from .models import PackageArchive, PackageRevision, Skill

SCHEMA = "https://schemas.agentskills.io/discovery/0.2.0/schema.json"
# The CLI's entry-name rule; the Workshop's own skill-name policy matches it since M3.
CLI_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
MAX_DESCRIPTION = 1024


def public_release(skill: Skill) -> PackageRevision | None:
    anonymous = AnonymousUser()
    current = policy.visible_current_release(anonymous, skill)
    if current is not None:
        return current
    return policy.visible_revisions(anonymous, skill).order_by("-created_at", "-id").first()


def entry(skill: Skill, revision: PackageRevision) -> dict | None:
    if not CLI_NAME.fullmatch(skill.name) or len(skill.name) > 64:
        return None
    # The CLI requires SKILL.md at the archive root, so entries use the flat layout.
    archive = services.package_archive(revision, PackageArchive.Layout.FLAT)
    path = reverse("web:version_skill_zip", kwargs={"name": skill.name, "digest": revision.digest})
    return {
        "name": skill.name,
        "type": "archive",
        "description": services.skill_description(revision)[:MAX_DESCRIPTION],
        "url": f"{settings.WORKSHOP_ORIGIN}{path}",
        "digest": f"sha256:{archive.sha256}",
    }


def site_index() -> dict:
    skills = []
    for skill in policy.visible_skills(AnonymousUser()).order_by("name"):
        revision = public_release(skill)
        item = entry(skill, revision) if revision else None
        if item:
            skills.append(item)
    return {"$schema": SCHEMA, "skills": skills}


def skill_index(name: str) -> dict | None:
    """The index scoped to one skill, or None when it publishes nothing anonymously."""
    skill = policy.visible_skills(AnonymousUser()).filter(name=name).first()
    revision = public_release(skill) if skill else None
    item = entry(skill, revision) if revision else None
    return {"$schema": SCHEMA, "skills": [item]} if item else None
