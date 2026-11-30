"""Session-authenticated web adapter (SPEC §5, §7). Thin: all rules live in services and access."""

import json
from functools import wraps
from pathlib import PurePosixPath

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import (
    Http404,
    HttpResponse,
    HttpResponseBadRequest,
    HttpResponseForbidden,
)
from django.shortcuts import redirect, render
from django.views.decorators.http import require_GET, require_POST

from workshop.access.policy import Forbidden, NotVisible, get_visible_skill, visible_skills
from workshop.accounts.models import Workspace
from workshop.domain.package import validate_skill_name
from workshop.skills import services
from workshop.skills.models import PackageRevision, Skill

# Served inline as plain text; everything else is an attachment.
_TEXT_SUFFIXES = {".md", ".markdown", ".txt"}


def private(view):
    """Login-protected view whose responses never enter a shared cache."""

    @login_required
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        try:
            response = view(request, *args, **kwargs)
        except NotVisible as exc:
            raise Http404 from exc
        except Forbidden:
            response = HttpResponseForbidden()
        response["Cache-Control"] = "private, no-store"
        response["X-Content-Type-Options"] = "nosniff"
        return response

    return wrapper


def _revision_or_404(skill, digest) -> PackageRevision:
    try:
        return services.get_revision(skill, digest)
    except PackageRevision.DoesNotExist as exc:
        raise Http404 from exc


def _detail(request, skill, *, errors=(), status=200):
    context = {
        "skill": skill,
        "published": skill.published_revision,
        "revisions": skill.revisions.all(),
        "events": skill.release_events.select_related("actor"),
        "draft_paths": sorted(skill.draft.files.values_list("path", flat=True)),
        "published_digests": set(skill.release_events.values_list("new_digest", flat=True)),
        "errors": errors,
    }
    return render(request, "web/skill_detail.html", context, status=status)


@private
@require_GET
def skill_list(request):
    return render(
        request,
        "web/skill_list.html",
        {
            "skills": visible_skills(request.user).select_related("published_revision"),
            "workspaces": Workspace.objects.order_by("slug"),
        },
    )


@private
@require_POST
def skill_create(request):
    try:
        workspace = Workspace.objects.get(slug=request.POST.get("workspace", ""))
    except Workspace.DoesNotExist:
        return HttpResponseBadRequest("unknown workspace")
    name = request.POST.get("name", "").strip()
    if errors := validate_skill_name(name):
        return HttpResponseBadRequest("; ".join(errors))
    if Skill.objects.filter(name=name).exists():
        return HttpResponseBadRequest("a skill with this name already exists")
    skill = services.create_skill(request.user, workspace, name)
    return redirect("web:skill_detail", name=skill.name)


@private
@require_GET
def skill_detail(request, name):
    return _detail(request, get_visible_skill(request.user, name))


@private
@require_POST
def skill_import(request, name):
    skill = get_visible_skill(request.user, name)
    upload = request.FILES.get("package")
    if upload is None:
        return _detail(request, skill, errors=["choose a ZIP file"], status=400)
    if upload.size > settings.PACKAGE_UPLOAD_MAX_BYTES:
        return _detail(request, skill, errors=["upload is too large"], status=400)
    try:
        services.import_zip(request.user, skill, upload.read())
    except services.PackageInvalid as exc:
        return _detail(request, skill, errors=exc.errors, status=400)
    return redirect("web:skill_detail", name=skill.name)


@private
@require_POST
def skill_freeze(request, name):
    skill = get_visible_skill(request.user, name)
    try:
        services.freeze(request.user, skill)
    except services.PackageInvalid as exc:
        return _detail(request, skill, errors=exc.errors, status=400)
    return redirect("web:skill_detail", name=skill.name)


def _move(request, name, operation):
    skill = get_visible_skill(request.user, name)
    digest = request.POST.get("digest", "")
    expected = request.POST.get("expected_current") or None
    try:
        operation(request.user, skill, digest, expected)
    except services.PublishConflict as exc:
        return _detail(request, skill, errors=[str(exc)], status=409)
    except services.NotPublishable as exc:
        return _detail(request, skill, errors=[str(exc)], status=400)
    return redirect("web:skill_detail", name=skill.name)


@private
@require_POST
def skill_publish(request, name):
    return _move(request, name, services.publish)


@private
@require_POST
def skill_rollback(request, name):
    return _move(request, name, services.rollback)


@private
@require_GET
def version_manifest(request, name, digest):
    revision = _revision_or_404(get_visible_skill(request.user, name), digest)
    body = {
        "skill": name,
        "digest": revision.digest,
        "files": [
            {"path": e.path, "size": e.size, "sha256": e.sha256}
            for e in services.manifest(revision)
        ],
    }
    return HttpResponse(json.dumps(body, indent=2), content_type="application/json")


@private
@require_GET
def version_package(request, name, digest):
    revision = _revision_or_404(get_visible_skill(request.user, name), digest)
    response = HttpResponse(services.package_zip(revision), content_type="application/zip")
    hex_digest = digest.removeprefix("sha256:")
    response["Content-Disposition"] = f'attachment; filename="{name}-{hex_digest[:12]}.zip"'
    return response


@private
@require_GET
def version_file(request, name, digest, path):
    revision = _revision_or_404(get_visible_skill(request.user, name), digest)
    row = revision.files.select_related("blob").filter(path=path).first()
    if row is None:
        raise Http404
    filename = PurePosixPath(path).name
    if PurePosixPath(path).suffix.lower() in _TEXT_SUFFIXES:
        response = HttpResponse(bytes(row.blob.content), content_type="text/plain; charset=utf-8")
        response["Content-Disposition"] = "inline"
    else:
        response = HttpResponse(bytes(row.blob.content), content_type="application/octet-stream")
        ascii_name = filename.encode("ascii", "replace").decode().replace('"', "_")
        response["Content-Disposition"] = f'attachment; filename="{ascii_name}"'
    # Original files are never rendered as active content.
    response["Content-Security-Policy"] = "sandbox; default-src 'none'"
    return response
