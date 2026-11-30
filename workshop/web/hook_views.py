"""Hook pages: authoring (BL-03), deliveries, replay, rotation and compatibility (BL-04)."""

import json

from django.conf import settings
from django.http import HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.views.decorators.http import require_GET, require_POST

from workshop.access import policy
from workshop.access.policy import Action, NotVisible
from workshop.hooks import adapters, delivery, events, services
from workshop.hooks.models import HookReview

from .views import private


def _workspace(request, slug):
    return policy.get_visible_workspace(request.user, slug)


def _config(post) -> dict:
    config = {"url": post.get("url", "")}
    if post.get("timeout_seconds"):
        config["timeout_seconds"] = post.get("timeout_seconds")
    return config


def _skill(workspace, name):
    if not name:
        return None
    skill = workspace.skills.filter(name=name).first()
    if skill is None:
        raise NotVisible(name)
    return skill


def _list_page(request, workspace, *, errors=(), status=200):
    creatable = [
        s
        for s in workspace.skills.order_by("name")
        if policy.can(request.user, Action.EDIT_HOOK, s)
    ]
    return render(
        request,
        "web/hooks_list.html",
        {
            "workspace": workspace,
            "subscriptions": services.visible_subscriptions(request.user, workspace),
            "can_workspace_hook": policy.can_in_scope(
                request.user, Action.EDIT_HOOK, workspace, None
            ),
            "skills": creatable,
            "events": events.EVENTS.values(),
            "allowed": settings.HOOK_ALLOWED_DESTINATIONS,
            "errors": errors,
        },
        status=status,
    )


@private
@require_GET
def hooks_list(request, slug):
    return _list_page(request, _workspace(request, slug))


@private
@require_POST
def hook_create(request, slug):
    workspace = _workspace(request, slug)
    skill = _skill(workspace, request.POST.get("skill", ""))
    try:
        subscription, secret = services.create_subscription(
            request.user,
            workspace,
            request.POST.get("name", ""),
            skill,
            request.POST.get("event_type", ""),
            _config(request.POST),
        )
    except services.HookInvalid as exc:
        return _list_page(request, workspace, errors=exc.errors, status=400)
    # The signing secret is shown in this response only.
    return _detail_page(request, subscription, secret=secret, status=201)


def _detail_page(
    request, subscription, *, secret=None, rotated=False, dry=None, errors=(), status=200
):
    user = request.user
    scope = (subscription.workspace, subscription.skill)
    versions = []
    for version in subscription.versions.select_related("created_by"):
        versions.append(
            {
                "version": version,
                "review": services.latest_review(version),
                "approved": services.is_approved(version),
                "config": json.dumps(version.config, indent=2),
                "own": version.created_by_id == user.pk,
            }
        )
    latest = versions[0]["version"] if versions else None
    return render(
        request,
        "web/hook_detail.html",
        {
            "subscription": subscription,
            "versions": versions,
            "latest": latest,
            "secret": secret,
            "rotated": rotated,
            "secret_count": len(delivery.active_secrets(subscription)),
            "outbound_enabled": settings.HOOK_OUTBOUND_ENABLED,
            "deliveries": subscription.deliveries.select_related("version")[:50],
            "dry": json.dumps(dry, indent=2, ensure_ascii=False) if dry else None,
            "dry_errors": dry["errors"] if dry else [],
            "errors": errors,
            "events": events.EVENTS.values(),
            "audit": subscription.audit.select_related("actor", "version")[:50],
            "can_edit": policy.can_in_scope(user, Action.EDIT_HOOK, *scope),
            "can_review": policy.can_in_scope(user, Action.REVIEW, *scope),
            "can_activate": policy.can_in_scope(user, Action.PUBLISH, *scope),
        },
        status=status,
    )


def _subscription(request, slug, pk):
    return services.get_visible_subscription(request.user, _workspace(request, slug), pk)


def _version(subscription, number):
    version = subscription.versions.filter(number=number).first()
    if version is None:
        raise NotVisible(number)
    return version


@private
@require_GET
def hook_detail(request, slug, pk):
    return _detail_page(request, _subscription(request, slug, pk))


@private
@require_POST
def hook_version(request, slug, pk):
    subscription = _subscription(request, slug, pk)
    try:
        services.add_version(
            request.user, subscription, request.POST.get("event_type", ""), _config(request.POST)
        )
    except services.HookInvalid as exc:
        return _detail_page(request, subscription, errors=exc.errors, status=400)
    return redirect("web:hook_detail", slug=slug, pk=pk)


@private
@require_POST
def hook_dry_run(request, slug, pk):
    subscription = _subscription(request, slug, pk)
    if request.POST.get("version"):
        version = _version(subscription, int(request.POST["version"]))
        event_type, config = version.event_type, version.config
    else:
        event_type, config = request.POST.get("event_type", ""), _config(request.POST)
    result = services.dry_run(
        request.user,
        subscription.workspace,
        subscription.skill,
        event_type,
        config,
        subscription=subscription,
    )
    return _detail_page(request, subscription, dry=result)


@private
@require_POST
def hook_review(request, slug, pk):
    subscription = _subscription(request, slug, pk)
    decision = request.POST.get("decision", "")
    if decision not in HookReview.Decision.values:
        return HttpResponseBadRequest("unknown decision")
    services.review(request.user, _version(subscription, int(request.POST["version"])), decision)
    return redirect("web:hook_detail", slug=slug, pk=pk)


@private
@require_POST
def hook_activate(request, slug, pk):
    subscription = _subscription(request, slug, pk)
    try:
        services.activate(request.user, _version(subscription, int(request.POST["version"])))
    except services.HookInvalid as exc:
        return _detail_page(request, subscription, errors=exc.errors, status=400)
    return redirect("web:hook_detail", slug=slug, pk=pk)


@private
@require_POST
def hook_disable(request, slug, pk):
    services.disable(request.user, _subscription(request, slug, pk))
    return redirect("web:hook_detail", slug=slug, pk=pk)


@private
@require_POST
def hook_replay(request, slug, pk):
    subscription = _subscription(request, slug, pk)
    row = subscription.deliveries.filter(pk=request.POST.get("delivery") or 0).first()
    if row is None:
        raise NotVisible(request.POST.get("delivery"))
    try:
        delivery.replay(request.user, row)
    except services.HookInvalid as exc:
        return _detail_page(request, subscription, errors=exc.errors, status=400)
    return redirect("web:hook_detail", slug=slug, pk=pk)


@private
@require_POST
def hook_rotate(request, slug, pk):
    subscription = _subscription(request, slug, pk)
    secret = delivery.rotate_secret(request.user, subscription)
    # The new secret is shown in this response only.
    return _detail_page(request, subscription, secret=secret, rotated=True)


@require_GET
def hook_compatibility(request):
    return render(
        request,
        "web/hook_compatibility.html",
        {
            "adapters": adapters.ADAPTERS.values(),
            "observations": adapters.OBSERVATIONS.items(),
            "outbound_enabled": settings.HOOK_OUTBOUND_ENABLED,
            "inbound_enabled": settings.HOOK_INBOUND_ENABLED,
        },
    )
