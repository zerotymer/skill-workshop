"""Synchronous, policy-checked reads behind the MCP tools (SPEC §7).

MCP serves published skills: a revision is offered only if the caller can see it
and it has been published at some point. Callers learn nothing about skills or
revisions they cannot see; missing and invisible both raise `NotFound`.
"""

from django.contrib.auth import get_user_model
from skills_ref.errors import ParseError
from skills_ref.parser import parse_frontmatter

from workshop.access import policy
from workshop.access.policy import NotVisible
from workshop.skills.models import PackageRevision, Skill

ENTRY_POINT = "SKILL.md"
MAX_TEXT_BYTES = 1024 * 1024


class NotFound(LookupError):
    pass


def actor_for(subject: str | None):
    user = get_user_model().objects.filter(pk=subject, is_active=True).first() if subject else None
    if user is None:
        raise NotFound("unknown caller")
    return user


def _published_revisions(actor, skill: Skill):
    return policy.visible_revisions(actor, skill).filter(
        digest__in=skill.release_events.values("new_digest")
    )


def _latest_release(actor, skill: Skill) -> PackageRevision | None:
    current = policy.visible_current_release(actor, skill)
    if current is not None:
        return current
    return _published_revisions(actor, skill).order_by("-created_at", "-id").first()


def _file(revision: PackageRevision, path: str) -> bytes | None:
    row = revision.files.select_related("blob").filter(path=path).first()
    return bytes(row.blob.content) if row else None


def _description(revision: PackageRevision) -> str:
    content = _file(revision, ENTRY_POINT)
    try:
        metadata, _ = parse_frontmatter((content or b"").decode("utf-8"))
    except ParseError, UnicodeDecodeError:
        return ""
    return str(metadata.get("description", ""))


def search(actor, query: str, limit: int, offset: int) -> dict:
    """Visible published skills matching `query`, filtered before pagination."""
    needle = query.strip().lower()
    matches = []
    for skill in policy.visible_skills(actor).select_related("workspace").order_by("name"):
        release = _latest_release(actor, skill)
        if release is None:
            continue
        description = _description(release)
        if needle and needle not in skill.name and needle not in description.lower():
            continue
        matches.append(
            {
                "name": skill.name,
                "description": description,
                "digest": release.digest,
                "public": release.is_public,
            }
        )
    limit = max(1, min(limit, 100))
    offset = max(0, offset)
    return {"total": len(matches), "skills": matches[offset : offset + limit]}


def _revision(actor, name: str, digest: str | None) -> PackageRevision:
    try:
        skill = policy.get_visible_skill(actor, name)
    except NotVisible as exc:
        raise NotFound(f"no skill named {name!r}") from exc
    if digest:
        revision = _published_revisions(actor, skill).filter(digest=digest).first()
    else:
        revision = _latest_release(actor, skill)
    if revision is None:
        raise NotFound(f"no published revision {digest or ''} for {name!r}".replace("  ", " "))
    return revision


def get_skill(actor, name: str, digest: str | None) -> dict:
    revision = _revision(actor, name, digest)
    instructions = (_file(revision, ENTRY_POINT) or b"").decode("utf-8", errors="replace")
    references = [
        {"path": row.path, "size": row.blob.size, "sha256": row.blob_id}
        for row in revision.files.select_related("blob").order_by("path")
        if row.path != ENTRY_POINT
    ]
    return {
        "name": name,
        "digest": revision.digest,
        "public": revision.is_public,
        "instructions": instructions,
        "references": references,
    }


def read_reference(actor, name: str, digest: str, path: str) -> dict:
    revision = _revision(actor, name, digest)
    content = _file(revision, path)
    if content is None:
        raise NotFound(f"no file {path!r} in {revision.digest}")
    if len(content) > MAX_TEXT_BYTES:
        raise NotFound(f"{path!r} is too large for MCP; download it over REST")
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise NotFound(f"{path!r} is not text; download it over REST") from exc
    return {"name": name, "digest": revision.digest, "path": path, "content": text}
