"""Single entry point for visibility and permission decisions (SPEC §6, §7).

Every adapter resolves objects through the `visible_*` / `get_visible_*` functions
and checks actions with `require()`. Invisible resources surface as 404
(`NotVisible`) and forbidden actions on visible resources as 403 (`Forbidden`).

Effective permissions are the union of the actor's direct and team grants, at
workspace scope (covering every skill in it) and at skill scope (that skill only).
Grants are read from the database on every call, so revocation takes effect on
the next request.

Explicitly public revisions (SPEC §7) are readable by everyone, including
anonymous callers, together with their files and published reader editions.
Service identities never hold Owner, Reviewer or Maintainer powers.
"""

from enum import StrEnum

from django.db.models import Q, QuerySet

from workshop.accounts.models import Workspace
from workshop.skills.models import PackageRevision, Skill

from .models import CONTENT_ROLES, Role, RoleGrant


class Action(StrEnum):
    READ = "read"  # published revisions, packages, files
    READ_CANDIDATE = "read_candidate"  # drafts and unpublished frozen revisions
    IMPORT = "import"
    EDIT_TRANSLATION = "edit_translation"  # summaries and building reader editions
    EDIT_HOOK = "edit_hook"  # hook subscriptions and their versions
    EVALUATE = "evaluate"  # request a runtime evaluation of a candidate
    FREEZE = "freeze"  # submit for review
    REVIEW = "review"
    PUBLISH = "publish"  # publish an approved revision or roll back
    CREATE_SKILL = "create_skill"  # workspace scope only
    MANAGE_ACCESS = "manage_access"  # workspace scope only


ALLOWED_ROLES: dict[Action, frozenset[str]] = {
    Action.READ: CONTENT_ROLES,
    Action.READ_CANDIDATE: frozenset({Role.AUTHOR, Role.REVIEWER, Role.MAINTAINER}),
    Action.IMPORT: frozenset({Role.AUTHOR}),
    Action.EDIT_TRANSLATION: frozenset({Role.AUTHOR}),
    Action.EDIT_HOOK: frozenset({Role.AUTHOR}),
    Action.EVALUATE: frozenset({Role.AUTHOR, Role.REVIEWER, Role.MAINTAINER}),
    Action.FREEZE: frozenset({Role.AUTHOR}),
    Action.REVIEW: frozenset({Role.REVIEWER}),
    Action.PUBLISH: frozenset({Role.MAINTAINER}),
    Action.CREATE_SKILL: frozenset({Role.AUTHOR}),
    Action.MANAGE_ACCESS: frozenset({Role.OWNER}),
}
WORKSPACE_ACTIONS = frozenset({Action.CREATE_SKILL, Action.MANAGE_ACCESS})
SERVICE_DENIED_ROLES = frozenset({Role.OWNER, Role.REVIEWER, Role.MAINTAINER})


class NotVisible(LookupError):
    """The resource does not exist for this caller (maps to 404)."""


class Forbidden(PermissionError):
    """The resource is visible but the action is not allowed (maps to 403)."""


def _active(actor) -> bool:
    return bool(actor is not None and actor.is_authenticated and actor.is_active)


def is_service(actor) -> bool:
    """True for non-human identities (Git import, CI, agent adapters)."""
    return _active(actor) and _is_service(actor)


def _is_service(actor) -> bool:
    from workshop.accounts.models import ServiceIdentity

    return ServiceIdentity.objects.filter(user_id=actor.pk).exists()


def _grants(actor) -> QuerySet[RoleGrant]:
    if not _active(actor):
        return RoleGrant.objects.none()
    grants = RoleGrant.objects.filter(Q(user=actor) | Q(team__members=actor))
    if _is_service(actor):
        grants = grants.exclude(role__in=SERVICE_DENIED_ROLES)
    return grants


def skill_roles(actor, skill: Skill) -> set[str]:
    grants = _grants(actor).filter(
        Q(skill=skill) | Q(skill__isnull=True, workspace_id=skill.workspace_id)
    )
    return set(grants.values_list("role", flat=True))


def workspace_roles(actor, workspace: Workspace) -> set[str]:
    grants = _grants(actor).filter(workspace=workspace, skill__isnull=True)
    return set(grants.values_list("role", flat=True))


def can(actor, action: Action, obj: Skill | Workspace) -> bool:
    if action in WORKSPACE_ACTIONS:
        if not isinstance(obj, Workspace):
            raise TypeError(f"{action} applies to a workspace")
        roles = workspace_roles(actor, obj)
    else:
        if not isinstance(obj, Skill):
            raise TypeError(f"{action} applies to a skill")
        roles = skill_roles(actor, obj)
    return bool(roles & ALLOWED_ROLES[action])


def require(actor, action: Action, obj: Skill | Workspace) -> None:
    if not can(actor, action, obj):
        raise Forbidden(action)


def permissions(actor, skill: Skill) -> dict[str, bool]:
    """All skill-scope actions at once, for templates."""
    roles = skill_roles(actor, skill)
    return {
        action.value: bool(roles & ALLOWED_ROLES[action])
        for action in Action
        if action not in WORKSPACE_ACTIONS
    }


# Visibility -----------------------------------------------------------------


def _public_revisions() -> QuerySet[PackageRevision]:
    return PackageRevision.objects.filter(is_public=True)


def visible_skills(actor) -> QuerySet[Skill]:
    """Skills with a content role for the actor, or with a public revision.

    Ownership alone shows no content.
    """
    content = _grants(actor).filter(role__in=CONTENT_ROLES)
    return Skill.objects.filter(
        Q(workspace_id__in=content.filter(skill__isnull=True).values("workspace_id"))
        | Q(id__in=content.filter(skill__isnull=False).values("skill_id"))
        | Q(id__in=_public_revisions().values("skill_id"))
    )


def get_visible_skill(actor, name: str) -> Skill:
    try:
        return visible_skills(actor).get(name=name)
    except Skill.DoesNotExist as exc:
        raise NotVisible(name) from exc


def visible_revisions(actor, skill: Skill) -> QuerySet[PackageRevision]:
    """All frozen revisions for candidate viewers; otherwise only ever-published ones."""
    revisions = PackageRevision.objects.filter(skill=skill)
    if can(actor, Action.READ_CANDIDATE, skill):
        return revisions
    if can(actor, Action.READ, skill):
        return revisions.filter(
            Q(digest__in=skill.release_events.values("new_digest")) | Q(is_public=True)
        )
    return revisions.filter(is_public=True)


def get_visible_revision(actor, skill: Skill, digest: str) -> PackageRevision:
    try:
        return visible_revisions(actor, skill).get(digest=digest)
    except PackageRevision.DoesNotExist as exc:
        raise NotVisible(digest) from exc


def get_visible_edition(actor, digest: str):
    """Resolve an edition through its skill and publication state (SPEC §6).

    Candidate viewers see every edition of a visible revision; readers and
    anonymous callers only editions published for a revision they can see.
    """
    from workshop.editions.models import ReaderEdition

    try:
        edition = ReaderEdition.objects.select_related("revision__skill").get(digest=digest)
    except ReaderEdition.DoesNotExist as exc:
        raise NotVisible(digest) from exc
    skill = edition.revision.skill
    if not visible_skills(actor).filter(pk=skill.pk).exists():
        raise NotVisible(digest)
    # visible_revisions() already limits anonymous callers to public revisions.
    if not visible_revisions(actor, skill).filter(pk=edition.revision_id).exists():
        raise NotVisible(digest)
    if can(actor, Action.READ_CANDIDATE, skill):
        return edition
    if edition.revision.edition_events.filter(new_digest=digest).exists():
        return edition
    raise NotVisible(digest)


def visible_workspaces(actor) -> QuerySet[Workspace]:
    """Workspaces where the actor holds any grant, at any scope or role."""
    return Workspace.objects.filter(id__in=_grants(actor).values("workspace_id"))


def get_visible_workspace(actor, slug: str) -> Workspace:
    try:
        return visible_workspaces(actor).get(slug=slug)
    except Workspace.DoesNotExist as exc:
        raise NotVisible(slug) from exc


def visible_history(actor, skill: Skill) -> list[dict]:
    """Release events limited to visible revisions; invisible old digests are masked.

    Only authorized revisions may appear in history (SPEC §6), so callers who see
    just the public revision of a skill do not learn the private digests around it.
    """
    visible = set(visible_revisions(actor, skill).values_list("digest", flat=True))
    rows = []
    for event in skill.release_events.select_related("actor"):
        if event.new_digest not in visible:
            continue
        rows.append(
            {
                "event": event,
                "action": event.action,
                "new_digest": event.new_digest,
                "old_digest": event.old_digest if event.old_digest in visible else "",
                "actor": event.actor.get_username() if can(actor, Action.READ, skill) else "",
                "created_at": event.created_at,
            }
        )
    return rows


def visible_current_release(actor, skill: Skill) -> PackageRevision | None:
    """The published revision, if this caller may see it."""
    if skill.published_revision_id is None:
        return None
    if visible_revisions(actor, skill).filter(pk=skill.published_revision_id).exists():
        return skill.published_revision
    return None


def can_in_scope(actor, action: Action, workspace: Workspace, skill: Skill | None) -> bool:
    """A skill-scoped object follows the skill's roles; a workspace-scoped one needs
    workspace-level roles (a skill grant never reaches workspace-wide objects)."""
    if skill is not None:
        return can(actor, action, skill)
    return bool(workspace_roles(actor, workspace) & ALLOWED_ROLES[action])


def require_in_scope(actor, action: Action, workspace: Workspace, skill: Skill | None) -> None:
    if not can_in_scope(actor, action, workspace, skill):
        raise Forbidden(action)
