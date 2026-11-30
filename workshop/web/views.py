"""Session-authenticated web adapter (SPEC §5, §7). Thin: all rules live in services and access."""

import json
from functools import wraps
from pathlib import PurePosixPath

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import redirect_to_login
from django.http import Http404, HttpResponse, HttpResponseBadRequest, HttpResponseForbidden
from django.shortcuts import redirect, render
from django.views.decorators.http import require_GET, require_POST

from workshop.access import policy
from workshop.access.policy import Action, Forbidden, NotVisible
from workshop.domain.package import validate_skill_name
from workshop.editions import services as edition_services
from workshop.evaluations import services as evaluation_services
from workshop.hooks import adapters as hook_adapters
from workshop.hooks import observations as hook_observations
from workshop.skills import discovery, services
from workshop.skills.models import Review, Skill

# Served inline as plain text; everything else is an attachment.
_TEXT_SUFFIXES = {".md", ".markdown", ".txt"}


def private(view):
    """Login-protected view: NotVisible → 404, Forbidden → 403, never shared-cached."""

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


def readable(view):
    """Read view that also serves anonymous callers public content (SPEC §7).

    Anonymous callers who hit anything else are sent to the login page, so they
    cannot tell a private resource from a missing one.
    """

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        try:
            response = view(request, *args, **kwargs)
        except (NotVisible, Forbidden) as exc:
            if not request.user.is_authenticated:
                return redirect_to_login(request.get_full_path())
            if isinstance(exc, NotVisible):
                raise Http404 from exc
            response = HttpResponseForbidden()
        response["Cache-Control"] = "private, no-store"
        response["X-Content-Type-Options"] = "nosniff"
        return response

    return wrapper


def _detail(request, skill, *, errors=(), status=200):
    user = request.user
    perms = policy.permissions(user, skill)
    revisions = list(policy.visible_revisions(user, skill).prefetch_related("contributors"))
    rows = []
    for revision in revisions:
        latest = services.latest_review(revision)
        rows.append(
            {
                "revision": revision,
                "review": latest,
                "approved": services.is_approved(revision),
                "is_contributor": any(c.pk == user.pk for c in revision.contributors.all()),
                # Authors learn early when `npx skills` would refuse the package.
                "cli_warnings": (
                    services.cli_limit_warnings(revision) if perms[Action.READ_CANDIDATE] else []
                ),
            }
        )
    published = policy.visible_current_release(user, skill)
    published_editions = []
    if published is not None:
        for locale in settings.READER_LOCALES:
            edition = edition_services.current_edition(published, locale)
            if edition is not None:
                published_editions.append((locale, edition))
    context = {
        "published_editions": published_editions,
        "locales": settings.READER_LOCALES,
        "skill": skill,
        "can": perms,
        "published": published,
        "rows": rows,
        "events": policy.visible_history(user, skill),
        "draft_paths": (
            sorted(skill.draft.files.values_list("path", flat=True))
            if perms[Action.READ_CANDIDATE]
            else []
        ),
        "published_digests": set(skill.release_events.values_list("new_digest", flat=True)),
        "activity": hook_observations.activity(user, skill),
        "evaluations": [
            (e, evaluation_services.status(e))
            for e in evaluation_services.visible_evaluations(user, skill)
        ],
        "evaluation_profiles": (
            list(evaluation_services.profiles_for(skill))
            if settings.EVALUATION_ENABLED and policy.can(user, Action.EVALUATE, skill)
            else []
        ),
        "observation_keys": list(hook_adapters.OBSERVATIONS),
        "errors": errors,
    }
    return render(request, "web/skill_detail.html", context, status=status)


@readable
@require_GET
def skill_list(request):
    creatable = [
        w
        for w in policy.visible_workspaces(request.user).order_by("slug")
        if policy.can(request.user, Action.CREATE_SKILL, w)
    ]
    return render(
        request,
        "web/skill_list.html",
        {
            "skills": [
                (skill, policy.visible_current_release(request.user, skill))
                for skill in policy.visible_skills(request.user)
                .select_related("published_revision", "workspace")
                .order_by("name")
            ],
            "workspaces": creatable,
        },
    )


@private
@require_POST
def skill_create(request):
    workspace = policy.get_visible_workspace(request.user, request.POST.get("workspace", ""))
    policy.require(request.user, Action.CREATE_SKILL, workspace)
    name = request.POST.get("name", "").strip()
    if errors := validate_skill_name(name):
        return HttpResponseBadRequest("; ".join(errors))
    if Skill.objects.filter(name=name).exists():
        return HttpResponseBadRequest("a skill with this name already exists")
    skill = services.create_skill(request.user, workspace, name)
    return redirect("web:skill_detail", name=skill.name)


@readable
@require_GET
def skill_detail(request, name):
    return _detail(request, policy.get_visible_skill(request.user, name))


@private
@require_POST
def skill_import(request, name):
    skill = policy.get_visible_skill(request.user, name)
    policy.require(request.user, Action.IMPORT, skill)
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
    skill = policy.get_visible_skill(request.user, name)
    try:
        services.freeze(request.user, skill)
    except services.PackageInvalid as exc:
        return _detail(request, skill, errors=exc.errors, status=400)
    return redirect("web:skill_detail", name=skill.name)


@private
@require_POST
def skill_review(request, name):
    skill = policy.get_visible_skill(request.user, name)
    revision = policy.get_visible_revision(request.user, skill, request.POST.get("digest", ""))
    decision = request.POST.get("decision", "")
    if decision not in Review.Decision.values:
        return HttpResponseBadRequest("unknown decision")
    services.review(request.user, revision, decision)
    return redirect("web:skill_detail", name=skill.name)


def _move(request, name, operation):
    skill = policy.get_visible_skill(request.user, name)
    digest = request.POST.get("digest", "")
    policy.get_visible_revision(request.user, skill, digest)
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
@require_POST
def skill_visibility(request, name):
    skill = policy.get_visible_skill(request.user, name)
    revision = policy.get_visible_revision(request.user, skill, request.POST.get("digest", ""))
    try:
        services.set_public(request.user, revision, request.POST.get("public") == "true")
    except services.NotPublishable as exc:
        return _detail(request, skill, errors=[str(exc)], status=400)
    return redirect("web:skill_detail", name=skill.name)


def _visible_revision(request, name, digest):
    skill = policy.get_visible_skill(request.user, name)
    return policy.get_visible_revision(request.user, skill, digest)


@readable
@require_GET
def version_manifest(request, name, digest):
    revision = _visible_revision(request, name, digest)
    body = {
        "skill": name,
        "digest": revision.digest,
        "files": [
            {"path": e.path, "size": e.size, "sha256": e.sha256}
            for e in services.manifest(revision)
        ],
    }
    return HttpResponse(json.dumps(body, indent=2), content_type="application/json")


@readable
@require_GET
def version_package(request, name, digest):
    revision = _visible_revision(request, name, digest)
    response = HttpResponse(services.package_zip(revision), content_type="application/zip")
    hex_digest = digest.removeprefix("sha256:")
    response["Content-Disposition"] = f'attachment; filename="{name}-{hex_digest[:12]}.zip"'
    return response


@readable
@require_GET
def version_skill_zip(request, name, digest):
    """The flat archive (SKILL.md at the root) that discovery entries point to."""
    revision = _visible_revision(request, name, digest)
    response = HttpResponse(services.flat_zip(revision), content_type="application/zip")
    hex_digest = digest.removeprefix("sha256:")
    response["Content-Disposition"] = f'attachment; filename="{name}-{hex_digest[:12]}-skill.zip"'
    return response


@readable
@require_GET
def version_file(request, name, digest, path):
    revision = _visible_revision(request, name, digest)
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


@readable
@require_GET
def connect(request):
    """How to connect an MCP or CLI client: no secrets, open to everyone."""
    return render(
        request,
        "web/connect.html",
        {
            "mcp_url": settings.MCP_RESOURCE,
            "api_url": settings.API_RESOURCE,
            "issuer": settings.OAUTH_ISSUER,
            "client_id": settings.PUBLIC_CLIENT_ID,
            "origin": settings.WORKSHOP_ORIGIN,
            "redirect_uris": settings.PUBLIC_CLIENT_REDIRECT_URIS,
            "scopes": settings.PUBLIC_CLIENT_SCOPES,
        },
    )


@require_GET
def healthz(request):
    """Liveness for the proxy, and the scheme the app sees (https behind a trusted proxy)."""
    response = HttpResponse(
        json.dumps({"status": "ok", "scheme": request.scheme}), content_type="application/json"
    )
    response["Cache-Control"] = "no-store"
    return response


def _discovery_response(body: dict) -> HttpResponse:
    response = HttpResponse(json.dumps(body, indent=2), content_type="application/json")
    # Public, but revalidated every time so a withdrawal takes effect at once.
    response["Cache-Control"] = "no-cache"
    response["Access-Control-Allow-Origin"] = "*"
    return response


@require_GET
def discovery_index(request):
    """`npx skills add <origin>`: every anonymously readable skill (SPEC §10 BL-05)."""
    return _discovery_response(discovery.site_index())


@require_GET
def skill_discovery_index(request, name):
    """`npx skills add <origin>/skills/<name>`: that one skill, or 404 if not public."""
    body = discovery.skill_index(name)
    if body is None:
        raise Http404
    return _discovery_response(body)
