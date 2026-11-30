"""Runtime evaluation pages (SPEC §10 BL-02): profiles per workspace, runs per skill."""

from django.conf import settings
from django.shortcuts import redirect, render
from django.views.decorators.http import require_GET, require_POST

from workshop.access import policy
from workshop.access.policy import Action, NotVisible
from workshop.evaluations import services
from workshop.evaluations.models import EvaluationProfile

from .views import _detail, private


def _workspace(request, slug):
    return policy.get_visible_workspace(request.user, slug)


def _profiles_page(request, workspace, *, errors=(), status=200):
    manageable = [
        s for s in workspace.skills.order_by("name") if policy.can(request.user, Action.PUBLISH, s)
    ]
    return render(
        request,
        "web/evaluation_profiles.html",
        {
            "workspace": workspace,
            "profiles": services.visible_profiles(request.user, workspace),
            "can_workspace": policy.can_in_scope(request.user, Action.PUBLISH, workspace, None),
            "skills": manageable,
            "allowed": settings.EVALUATION_ALLOWED_IMAGES,
            "enabled": settings.EVALUATION_ENABLED,
            "errors": errors,
        },
        status=status,
    )


@private
@require_GET
def profiles(request, slug):
    return _profiles_page(request, _workspace(request, slug))


@private
@require_POST
def profile_create(request, slug):
    workspace = _workspace(request, slug)
    name = request.POST.get("skill", "")
    skill = workspace.skills.filter(name=name).first() if name else None
    if name and skill is None:
        raise NotVisible(name)
    try:
        services.create_profile(
            request.user,
            workspace,
            request.POST.get("name", ""),
            skill,
            request.POST.get("image", ""),
            request.POST.get("command", ""),
            request.POST.get("timeout_seconds"),
            request.POST.get("memory_mb"),
        )
    except services.EvaluationInvalid as exc:
        return _profiles_page(request, workspace, errors=exc.errors, status=400)
    return redirect("web:evaluation_profiles", slug=slug)


@private
@require_POST
def profile_disable(request, slug, pk):
    workspace = _workspace(request, slug)
    profile = EvaluationProfile.objects.filter(workspace=workspace, pk=pk).first()
    if profile is None or not policy.can_in_scope(
        request.user, Action.READ_CANDIDATE, workspace, profile.skill
    ):
        raise NotVisible(pk)
    services.disable_profile(request.user, profile)
    return redirect("web:evaluation_profiles", slug=slug)


@private
@require_POST
def evaluate(request, name):
    skill = policy.get_visible_skill(request.user, name)
    revision = policy.get_visible_revision(request.user, skill, request.POST.get("digest", ""))
    profile = services.profiles_for(skill).filter(pk=request.POST.get("profile") or 0).first()
    if profile is None:
        return _detail(request, skill, errors=["choose an evaluation profile"], status=400)
    try:
        services.request(request.user, revision, profile)
    except services.EvaluationInvalid as exc:
        return _detail(request, skill, errors=exc.errors, status=400)
    return redirect("web:skill_detail", name=skill.name)


@private
@require_GET
def evaluation_detail(request, name, pk):
    skill = policy.get_visible_skill(request.user, name)
    evaluation = services.get_visible_evaluation(request.user, skill, pk)
    return render(
        request,
        "web/evaluation_detail.html",
        {
            "skill": skill,
            "evaluation": evaluation,
            "status": services.status(evaluation),
            "result": evaluation.job.result or {},
        },
    )
