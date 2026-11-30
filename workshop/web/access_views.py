"""Workspace and access administration pages (SPEC §6)."""

from django.contrib.auth import get_user_model
from django.db import IntegrityError
from django.http import HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.utils.text import slugify
from django.views.decorators.http import require_GET, require_POST

from workshop.access import policy, services
from workshop.access.models import Role, RoleGrant
from workshop.access.policy import Action, NotVisible

from .views import private


def _workspace_for_admin(request, slug):
    workspace = policy.get_visible_workspace(request.user, slug)
    policy.require(request.user, Action.MANAGE_ACCESS, workspace)
    return workspace


def _user(username: str):
    try:
        return get_user_model().objects.get(username=username, is_active=True)
    except get_user_model().DoesNotExist as exc:
        raise NotVisible(username) from exc


@private
@require_GET
def workspace_list(request):
    workspaces = [
        (w, policy.can(request.user, Action.MANAGE_ACCESS, w))
        for w in policy.visible_workspaces(request.user).order_by("slug")
    ]
    return render(request, "web/workspace_list.html", {"workspaces": workspaces})


@private
@require_POST
def workspace_create(request):
    name = request.POST.get("name", "").strip()
    slug = slugify(request.POST.get("slug", "") or name)
    if not name or not slug:
        return HttpResponseBadRequest("name and slug are required")
    try:
        services.create_workspace(request.user, slug, name)
    except IntegrityError:
        return HttpResponseBadRequest("a workspace with this slug already exists")
    return redirect("web:workspace_access", slug=slug)


def _access_page(request, workspace, *, errors=(), status=200):
    context = {
        "workspace": workspace,
        "grants": RoleGrant.objects.filter(workspace=workspace)
        .select_related("user", "team", "skill")
        .order_by("skill__name", "role", "id"),
        "teams": workspace.teams.prefetch_related("members").order_by("slug"),
        "skills": workspace.skills.order_by("name"),
        "roles": Role.choices,
        "events": workspace.grant_events.select_related("actor")[:50],
        "errors": errors,
    }
    return render(request, "web/workspace_access.html", context, status=status)


@private
@require_GET
def workspace_access(request, slug):
    return _access_page(request, _workspace_for_admin(request, slug))


@private
@require_POST
def grant_add(request, slug):
    workspace = _workspace_for_admin(request, slug)
    post = request.POST
    try:
        user = _user(post["username"]) if post.get("subject") == "user" else None
        team = (
            workspace.teams.get(slug=post.get("team", ""))
            if post.get("subject") == "team"
            else None
        )
        skill_name = post.get("skill", "")
        skill = services.workspace_skill(workspace, skill_name) if skill_name else None
        services.grant_role(
            request.user, workspace, post.get("role", ""), user=user, team=team, skill=skill
        )
    except NotVisible, KeyError, workspace.teams.model.DoesNotExist:
        return _access_page(request, workspace, errors=["unknown user, team or skill"], status=400)
    except services.GrantError as exc:
        return _access_page(request, workspace, errors=[str(exc)], status=400)
    return redirect("web:workspace_access", slug=slug)


@private
@require_POST
def grant_revoke(request, slug):
    workspace = _workspace_for_admin(request, slug)
    try:
        services.revoke_grant(request.user, workspace, int(request.POST.get("grant", "0")))
    except ValueError as exc:  # includes LastOwnerError
        return _access_page(request, workspace, errors=[str(exc)], status=400)
    return redirect("web:workspace_access", slug=slug)


@private
@require_POST
def team_create(request, slug):
    workspace = _workspace_for_admin(request, slug)
    name = request.POST.get("name", "").strip()
    team_slug = slugify(request.POST.get("slug", "") or name)
    if not name or not team_slug:
        return _access_page(request, workspace, errors=["team name is required"], status=400)
    try:
        services.create_team(request.user, workspace, team_slug, name)
    except services.GrantError as exc:
        return _access_page(request, workspace, errors=[str(exc)], status=400)
    return redirect("web:workspace_access", slug=slug)


@private
@require_POST
def team_member(request, slug, team):
    workspace = _workspace_for_admin(request, slug)
    try:
        user = _user(request.POST.get("username", ""))
    except NotVisible:
        return _access_page(request, workspace, errors=["unknown user"], status=400)
    if request.POST.get("op") == "remove":
        services.remove_team_member(request.user, workspace, team, user)
    else:
        services.add_team_member(request.user, workspace, team, user)
    return redirect("web:workspace_access", slug=slug)
