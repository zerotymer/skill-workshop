"""REST adapter under /api (SPEC §5, §7). Bearer JWT only; thin over services and policy."""

from pathlib import PurePosixPath

from django.conf import settings
from django.http import HttpResponse
from rest_framework.exceptions import ParseError, ValidationError
from rest_framework.pagination import LimitOffsetPagination
from rest_framework.response import Response
from rest_framework.views import APIView

from workshop.access import policy
from workshop.editions import services as edition_services
from workshop.evaluations import services as evaluation_services
from workshop.hooks import observations
from workshop.skills import services
from workshop.skills.models import Review


def _revision_body(actor, revision, published_digests) -> dict:
    return {
        "digest": revision.digest,
        "created_at": revision.created_at.isoformat(),
        "public": revision.is_public,
        "ever_published": revision.digest in published_digests,
        "approved": services.is_approved(revision)
        if policy.can(actor, policy.Action.READ_CANDIDATE, revision.skill)
        else None,
    }


def _download(content: bytes, content_type: str, filename: str) -> HttpResponse:
    response = HttpResponse(content, content_type=content_type)
    safe = filename.encode("ascii", "replace").decode().replace('"', "_")
    response["Content-Disposition"] = f'attachment; filename="{safe}"'
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = "sandbox; default-src 'none'"
    return response


class SkillList(APIView):
    def get(self, request):
        skills = (
            policy.visible_skills(request.user)
            .select_related("workspace", "published_revision")
            .order_by("name")
        )
        # Visibility is applied before pagination, so counts reveal nothing (SPEC §7).
        paginator = LimitOffsetPagination()
        page = paginator.paginate_queryset(skills, request, view=self)
        rows = []
        for skill in page:
            current = policy.visible_current_release(request.user, skill)
            rows.append(
                {
                    "name": skill.name,
                    "workspace": skill.workspace.slug,
                    "current_release": current.digest if current else None,
                }
            )
        return paginator.get_paginated_response(rows)


class SkillDetail(APIView):
    def get(self, request, name):
        user = request.user
        skill = policy.get_visible_skill(user, name)
        current = policy.visible_current_release(user, skill)
        published_digests = set(skill.release_events.values_list("new_digest", flat=True))
        editions = []
        if current is not None:
            for locale in settings.READER_LOCALES:
                edition = edition_services.current_edition(current, locale)
                if edition is not None:
                    editions.append({"locale": locale, "digest": edition.digest})
        return Response(
            {
                "id": skill.pk,
                "name": skill.name,
                "workspace": skill.workspace.slug,
                "workspace_id": skill.workspace_id,
                "current_release": current.digest if current else None,
                "locales": settings.READER_LOCALES,
                "editions": editions,
                "revisions": [
                    _revision_body(user, r, published_digests)
                    for r in policy.visible_revisions(user, skill).order_by("-created_at")
                ],
                "history": [
                    {
                        "action": row["action"],
                        "old_digest": row["old_digest"] or None,
                        "new_digest": row["new_digest"],
                        "actor": row["actor"] or None,
                        "at": row["created_at"].isoformat(),
                    }
                    for row in policy.visible_history(user, skill)
                ],
            }
        )


def _visible_revision(request, name, digest):
    skill = policy.get_visible_skill(request.user, name)
    return policy.get_visible_revision(request.user, skill, digest)


class Manifest(APIView):
    def get(self, request, name, digest):
        revision = _visible_revision(request, name, digest)
        files = [
            {"path": e.path, "size": e.size, "sha256": e.sha256}
            for e in services.manifest(revision)
        ]
        return Response({"skill": name, "digest": revision.digest, "files": files})


class PackageZip(APIView):
    def get(self, request, name, digest):
        revision = _visible_revision(request, name, digest)
        short = digest.removeprefix("sha256:")[:12]
        return _download(services.package_zip(revision), "application/zip", f"{name}-{short}.zip")


class RevisionFile(APIView):
    def get(self, request, name, digest, path):
        revision = _visible_revision(request, name, digest)
        row = revision.files.select_related("blob").filter(path=path).first()
        if row is None:
            raise policy.NotVisible(path)
        content = bytes(row.blob.content)
        return _download(content, "application/octet-stream", PurePosixPath(path).name)


class EditionExport(APIView):
    def get(self, request, edigest):
        edition = policy.get_visible_edition(request.user, edigest)
        short = edigest.removeprefix("sha256:")[:12]
        filename = f"{edition.revision.skill.name}-{edition.locale}-edition-{short}.zip"
        return _download(edition_services.edition_zip(edition), "application/zip", filename)


class Draft(APIView):
    """PUT the package ZIP (root directory = skill name) as the request body."""

    required_scope = "drafts:write"

    def put(self, request, name):
        skill = policy.get_visible_skill(request.user, name)
        policy.require(request.user, policy.Action.IMPORT, skill)
        body = request.body
        if not body:
            raise ParseError("send the package ZIP as the request body")
        if len(body) > settings.PACKAGE_UPLOAD_MAX_BYTES:
            raise ParseError("package is too large")
        draft = services.import_zip(request.user, skill, body)
        return Response({"paths": sorted(draft.files.values_list("path", flat=True))})


class Freeze(APIView):
    required_scope = "drafts:write"

    def post(self, request, name):
        skill = policy.get_visible_skill(request.user, name)
        revision = services.freeze(request.user, skill)
        return Response({"digest": revision.digest}, status=201)


class Reviews(APIView):
    required_scope = "reviews:approve"

    def post(self, request, name, digest):
        revision = _visible_revision(request, name, digest)
        decision = request.data.get("decision")
        if decision not in Review.Decision.values:
            raise ValidationError({"decision": list(Review.Decision.values)})
        services.review(request.user, revision, decision)
        return Response({"digest": digest, "decision": decision}, status=201)


class _Move(APIView):
    required_scope = "releases:publish"
    operation = None

    def post(self, request, name):
        skill = policy.get_visible_skill(request.user, name)
        digest = str(request.data.get("digest", ""))
        policy.get_visible_revision(request.user, skill, digest)
        expected = request.data.get("expected_current") or None
        type(self).operation(request.user, skill, digest, expected)
        return Response({"current_release": digest})


class Publish(_Move):
    operation = staticmethod(services.publish)


class Rollback(_Move):
    operation = staticmethod(services.rollback)


class Visibility(APIView):
    required_scope = "releases:publish"

    def put(self, request, name, digest):
        revision = _visible_revision(request, name, digest)
        public = request.data.get("public")
        if not isinstance(public, bool):
            raise ValidationError({"public": "true or false"})
        services.set_public(request.user, revision, public)
        return Response({"digest": digest, "public": public})


class Events(APIView):
    """Agent observations such as `skill.invoked` (SPEC §10 BL-04), from service identities."""

    required_scope = "events:write"

    def post(self, request):
        observation, created = observations.record(request.user, request.data)
        body = {**observations.as_json(observation), "duplicate": not created}
        return Response(body, status=201 if created else 200)


class Evaluations(APIView):
    """Runtime evaluations of one revision (SPEC §10 BL-02). POST {"profile": <id>}."""

    @property
    def required_scope(self):
        return "evaluations:run" if self.request.method == "POST" else "skills:read"

    def get(self, request, name, digest):
        revision = _visible_revision(request, name, digest)
        rows = [
            evaluation_services.as_json(e)
            for e in evaluation_services.visible_evaluations(request.user, revision.skill)
            if e.revision_id == revision.pk
        ]
        return Response({"evaluations": rows})

    def post(self, request, name, digest):
        revision = _visible_revision(request, name, digest)
        profile_id = request.data.get("profile")
        profile = (
            evaluation_services.profiles_for(revision.skill).filter(pk=profile_id).first()
            if isinstance(profile_id, int)
            else None
        )
        if profile is None:
            raise ValidationError({"profile": "an enabled profile id for this skill"})
        evaluation = evaluation_services.request(request.user, revision, profile)
        return Response(evaluation_services.as_json(evaluation), status=202)
