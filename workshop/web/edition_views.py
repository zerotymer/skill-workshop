"""Summary editing, edition review/publication and edition delivery (SPEC §4, §5)."""

import mimetypes
from pathlib import PurePosixPath

from django.conf import settings
from django.http import Http404, HttpResponse, HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.views.decorators.http import require_GET, require_POST

from workshop.access import policy
from workshop.access.policy import Action, NotVisible
from workshop.editions import render as renderer
from workshop.editions import services
from workshop.editions.models import Decision, Summary
from workshop.skills.models import PackageRevision

from .views import private, readable

# Edition pages: no scripts, only the edition's own stylesheet and images.
_EDITION_CSP = (
    "default-src 'none'; style-src 'self'; img-src 'self'; base-uri 'none'; "
    "form-action 'none'; frame-ancestors 'none'"
)
_DOWNLOAD_CSP = "sandbox; default-src 'none'"


def _revision(request, name, digest) -> PackageRevision:
    skill = policy.get_visible_skill(request.user, name)
    return policy.get_visible_revision(request.user, skill, digest)


def _locale(locale: str) -> str:
    if locale not in settings.READER_LOCALES:
        raise NotVisible(locale)
    return locale


def _editor_page(request, revision, locale, *, errors=(), status=200):
    user = request.user
    skill = revision.skill
    policy.require(user, Action.READ_CANDIDATE, skill)
    summaries = {
        s.path: s for s in revision.summaries.filter(locale=locale).prefetch_related("contributors")
    }
    targets = []
    for path in services.summary_targets(revision):
        summary = summaries.get(path)
        latest = services.latest_summary_review(summary) if summary else None
        approved = services.approved_summary_review(summary) if summary else None
        sections = summary.sections if summary else {}
        targets.append(
            {
                "path": path,
                "summary": summary,
                "fields": [
                    (key, renderer.STRINGS["en"][key], sections.get(key, ""))
                    for key in renderer.summary_sections(path)
                ],
                "approved": approved,
                "latest": latest,
                "stale": bool(latest and not approved and summary and not summary.is_empty),
                "is_contributor": bool(
                    summary and any(c.pk == user.pk for c in summary.contributors.all())
                ),
            }
        )
    current = services.current_edition(revision, locale)
    editions = []
    for edition in revision.editions.filter(locale=locale).prefetch_related("contributors"):
        editions.append(
            {
                "edition": edition,
                "review": services.latest_edition_review(edition),
                "approved": services.is_edition_approved(edition),
                "is_current": current is not None and current.pk == edition.pk,
                "is_contributor": any(c.pk == user.pk for c in edition.contributors.all()),
            }
        )
    earlier = policy.visible_revisions(user, skill).exclude(pk=revision.pk).order_by("-created_at")
    context = {
        "skill": skill,
        "revision": revision,
        "locale": locale,
        "targets": targets,
        "editions": editions,
        "current": current,
        "earlier": earlier,
        "worker_enabled": settings.WORKER_ENABLED,
        "jobs": list(services.build_jobs(revision, locale)[:10]),
        "can": policy.permissions(user, skill),
        "errors": errors,
    }
    return render(request, "web/edition_editor.html", context, status=status)


@private
@require_GET
def editor(request, name, digest, locale):
    return _editor_page(request, _revision(request, name, digest), _locale(locale))


@private
@require_POST
def summary_save(request, name, digest, locale):
    revision = _revision(request, name, digest)
    locale = _locale(locale)
    path = request.POST.get("path", "")
    sections = {
        key: request.POST.get(key, "")
        for key in renderer.summary_sections(path)
        if key in request.POST
    }
    try:
        services.save_summary(request.user, revision, locale, path, sections)
    except services.SummaryInvalid as exc:
        return _editor_page(request, revision, locale, errors=[str(exc)], status=400)
    return redirect("web:edition_editor", name=name, digest=digest, locale=locale)


@private
@require_POST
def summary_review(request, name, digest, locale):
    revision = _revision(request, name, digest)
    locale = _locale(locale)
    try:
        summary = revision.summaries.get(locale=locale, path=request.POST.get("path", ""))
    except Summary.DoesNotExist as exc:
        raise NotVisible("summary") from exc
    decision = request.POST.get("decision", "")
    if decision not in Decision.values:
        return HttpResponseBadRequest("unknown decision")
    try:
        services.review_summary(request.user, summary, decision)
    except services.SummaryInvalid as exc:
        return _editor_page(request, revision, locale, errors=[str(exc)], status=400)
    return redirect("web:edition_editor", name=name, digest=digest, locale=locale)


@private
@require_POST
def carry_over(request, name, digest, locale):
    revision = _revision(request, name, digest)
    locale = _locale(locale)
    source = policy.get_visible_revision(
        request.user, revision.skill, request.POST.get("source", "")
    )
    try:
        services.carry_over(request.user, revision, locale, source)
    except services.SummaryInvalid as exc:
        return _editor_page(request, revision, locale, errors=[str(exc)], status=400)
    return redirect("web:edition_editor", name=name, digest=digest, locale=locale)


@private
@require_POST
def build(request, name, digest, locale):
    revision = _revision(request, name, digest)
    locale = _locale(locale)
    # Queued for the background worker, or built in this request without one (BL-02).
    services.enqueue_build(request.user, revision, locale)
    return redirect("web:edition_editor", name=name, digest=digest, locale=locale)


def _edition_back(edition):
    revision = edition.revision
    return redirect(
        "web:edition_editor",
        name=revision.skill.name,
        digest=revision.digest,
        locale=edition.locale,
    )


@private
@require_POST
def edition_review(request, edigest):
    edition = policy.get_visible_edition(request.user, edigest)
    decision = request.POST.get("decision", "")
    if decision not in Decision.values:
        return HttpResponseBadRequest("unknown decision")
    services.review_edition(request.user, edition, decision)
    return _edition_back(edition)


@private
@require_POST
def edition_publish(request, edigest):
    edition = policy.get_visible_edition(request.user, edigest)
    try:
        services.publish_edition(
            request.user, edition, request.POST.get("expected_current") or None
        )
    except services.EditionConflict as exc:
        return _editor_page(
            request, edition.revision, edition.locale, errors=[str(exc)], status=409
        )
    except services.EditionNotApproved as exc:
        return _editor_page(
            request, edition.revision, edition.locale, errors=[str(exc)], status=400
        )
    return _edition_back(edition)


@readable
@require_GET
def edition_export(request, edigest):
    edition = policy.get_visible_edition(request.user, edigest)
    response = HttpResponse(services.edition_zip(edition), content_type="application/zip")
    short = edigest.removeprefix("sha256:")[:12]
    filename = f"{edition.revision.skill.name}-{edition.locale}-edition-{short}.zip"
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


@readable
@require_GET
def edition_file(request, edigest, path):
    edition = policy.get_visible_edition(request.user, edigest)
    row = edition.files.select_related("blob").filter(path=path).first()
    if row is None:
        raise Http404
    content = bytes(row.blob.content)
    suffix = PurePosixPath(path).suffix.lower()
    if path.startswith("files/"):
        if suffix in renderer.IMAGE_SUFFIXES:
            content_type = mimetypes.types_map.get(suffix, "application/octet-stream")
        else:
            content_type = "application/octet-stream"
        response = HttpResponse(content, content_type=content_type)
        name = PurePosixPath(path).name.encode("ascii", "replace").decode().replace('"', "_")
        response["Content-Disposition"] = f'attachment; filename="{name}"'
        response["Content-Security-Policy"] = _DOWNLOAD_CSP
        return response
    content_type = {
        ".html": "text/html; charset=utf-8",
        ".css": "text/css; charset=utf-8",
        ".json": "application/json",
    }.get(suffix, "application/octet-stream")
    response = HttpResponse(content, content_type=content_type)
    response["Content-Security-Policy"] = _EDITION_CSP
    return response
