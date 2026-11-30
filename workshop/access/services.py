"""Workspace, team and grant administration (SPEC §6). Every change is audited."""

from django.db import IntegrityError, transaction

from workshop.accounts.models import Team, Workspace
from workshop.skills.models import Skill

from .models import GrantEvent, Role, RoleGrant
from .policy import Action, NotVisible, require


class LastOwnerError(ValueError):
    """Removing this grant would leave the workspace without an Owner."""


class GrantError(ValueError):
    """The requested grant or membership change is invalid."""


def _record(actor, workspace, action, subject, scope, role=""):
    GrantEvent.objects.create(
        workspace=workspace, action=action, actor=actor, subject=subject, scope=scope, role=role
    )


@transaction.atomic
def create_workspace(actor, slug: str, name: str) -> Workspace:
    """Create a private workspace whose creator becomes its first Owner."""
    if not (actor and actor.is_authenticated and actor.is_active):
        raise GrantError("sign in to create a workspace")
    workspace = Workspace.objects.create(slug=slug, name=name)
    grant = RoleGrant.objects.create(
        workspace=workspace, user=actor, role=Role.OWNER, created_by=actor
    )
    _record(actor, workspace, GrantEvent.Action.GRANT, grant.subject_label, "workspace", Role.OWNER)
    return workspace


@transaction.atomic
def grant_role(actor, workspace: Workspace, role: str, *, user=None, team=None, skill=None):
    require(actor, Action.MANAGE_ACCESS, workspace)
    if role not in Role.values:
        raise GrantError(f"unknown role {role!r}")
    if (user is None) == (team is None):
        raise GrantError("grant to exactly one user or team")
    if team is not None and team.workspace_id != workspace.pk:
        raise GrantError("team belongs to another workspace")
    if skill is not None and skill.workspace_id != workspace.pk:
        raise GrantError("skill belongs to another workspace")
    if role == Role.OWNER and (skill is not None or team is not None):
        raise GrantError("Owner is granted to a user for the whole workspace")
    try:
        with transaction.atomic():
            grant = RoleGrant.objects.create(
                workspace=workspace, skill=skill, user=user, team=team, role=role, created_by=actor
            )
    except IntegrityError as exc:
        raise GrantError("this grant already exists") from exc
    _record(actor, workspace, GrantEvent.Action.GRANT, grant.subject_label, grant.scope_label, role)
    return grant


@transaction.atomic
def revoke_grant(actor, workspace: Workspace, grant_id: int) -> None:
    require(actor, Action.MANAGE_ACCESS, workspace)
    # Serialize owner changes per workspace so two revocations cannot both pass the check.
    Workspace.objects.select_for_update().get(pk=workspace.pk)
    try:
        grant = RoleGrant.objects.select_related("user", "team", "skill").get(
            pk=grant_id, workspace=workspace
        )
    except RoleGrant.DoesNotExist as exc:
        raise NotVisible(grant_id) from exc
    if grant.role == Role.OWNER:
        owners = RoleGrant.objects.filter(workspace=workspace, role=Role.OWNER)
        if owners.exclude(pk=grant.pk).filter(user__is_active=True).count() == 0:
            raise LastOwnerError("a workspace must keep at least one active Owner")
    subject, scope, role = grant.subject_label, grant.scope_label, grant.role
    grant.delete()
    _record(actor, workspace, GrantEvent.Action.REVOKE, subject, scope, role)


@transaction.atomic
def create_team(actor, workspace: Workspace, slug: str, name: str) -> Team:
    require(actor, Action.MANAGE_ACCESS, workspace)
    try:
        with transaction.atomic():
            return Team.objects.create(workspace=workspace, slug=slug, name=name)
    except IntegrityError as exc:
        raise GrantError("a team with this slug already exists") from exc


def _team(workspace: Workspace, slug: str) -> Team:
    try:
        return Team.objects.get(workspace=workspace, slug=slug)
    except Team.DoesNotExist as exc:
        raise NotVisible(slug) from exc


@transaction.atomic
def add_team_member(actor, workspace: Workspace, team_slug: str, user) -> None:
    require(actor, Action.MANAGE_ACCESS, workspace)
    team = _team(workspace, team_slug)
    team.members.add(user)
    _record(
        actor,
        workspace,
        GrantEvent.Action.TEAM_ADD,
        f"user:{user.get_username()}",
        f"team:{team.slug}",
    )


@transaction.atomic
def remove_team_member(actor, workspace: Workspace, team_slug: str, user) -> None:
    require(actor, Action.MANAGE_ACCESS, workspace)
    team = _team(workspace, team_slug)
    team.members.remove(user)
    _record(
        actor,
        workspace,
        GrantEvent.Action.TEAM_REMOVE,
        f"user:{user.get_username()}",
        f"team:{team.slug}",
    )


def workspace_skill(workspace: Workspace, name: str) -> Skill:
    """Resolve a skill for access administration (Owners see names, not content)."""
    try:
        return Skill.objects.get(workspace=workspace, name=name)
    except Skill.DoesNotExist as exc:
        raise NotVisible(name) from exc
