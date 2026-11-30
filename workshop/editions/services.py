"""Summaries, their review, and building, reviewing and publishing reader editions (SPEC §4, §6).

Review happens in two steps. A Reviewer approves each summary's exact content;
only approved summaries go into an edition. A Reviewer then approves the built
edition's digest, and a Maintainer publishes exactly that digest. Anyone who
wrote a summary may not approve it or an edition containing it.
"""

import hashlib
import json
from dataclasses import dataclass

from django.conf import settings
from django.db import transaction

from workshop.access.policy import Action, Forbidden, require
from workshop.domain.archive import write_zip
from workshop.domain.digest import edition_digest
from workshop.domain.paths import PathError
from workshop.skills.models import Blob, PackageRevision
from workshop.skills.services import revision_files

from . import render
from .models import (
    CurrentEdition,
    Decision,
    EditionFile,
    EditionReleaseEvent,
    EditionReview,
    ReaderEdition,
    Summary,
    SummaryReview,
)


class SummaryInvalid(ValueError):
    pass


class EditionInvalid(ValueError):
    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


class EditionConflict(RuntimeError):
    """The expected current edition is no longer current (maps to 409)."""


class EditionNotApproved(ValueError):
    pass


def check_locale(locale: str) -> None:
    if locale not in settings.READER_LOCALES:
        raise SummaryInvalid(f"unsupported locale {locale!r}")


def summary_targets(revision: PackageRevision) -> list[str]:
    """Files that can carry a summary: SKILL.md first, then Markdown and text references."""
    paths = [p for p in revision.files.values_list("path", flat=True) if render.is_page(p)]
    return sorted(paths, key=lambda p: (p != render.ENTRY_POINT, p.encode("utf-8")))


def _file_sha256(revision: PackageRevision, path: str) -> str:
    row = revision.files.filter(path=path).values_list("blob_id", flat=True).first()
    if row is None:
        raise SummaryInvalid(f"{path} is not in this revision")
    return row


def _clean_sections(path: str, sections: dict[str, str]) -> dict[str, str]:
    allowed = render.summary_sections(path)
    unknown = set(sections) - set(allowed)
    if unknown:
        raise SummaryInvalid(f"unknown sections for {path}: {', '.join(sorted(unknown))}")
    return {key: str(sections.get(key, "")).strip() for key in allowed}


@transaction.atomic
def save_summary(actor, revision: PackageRevision, locale: str, path: str, sections) -> Summary:
    require(actor, Action.EDIT_TRANSLATION, revision.skill)
    check_locale(locale)
    if path not in summary_targets(revision):
        raise SummaryInvalid(f"{path} cannot have a summary")
    clean = _clean_sections(path, sections)
    source = _file_sha256(revision, path)
    summary, created = Summary.objects.select_for_update().get_or_create(
        revision=revision,
        locale=locale,
        path=path,
        defaults={"sections": clean, "source_sha256": source, "updated_by": actor},
    )
    if not created and summary.sections == clean and summary.source_sha256 == source:
        return summary  # unchanged: not an edit
    summary.sections, summary.source_sha256, summary.updated_by = clean, source, actor
    summary.generator = "manual"
    summary.save()
    summary.contributors.add(actor)
    return summary


@transaction.atomic
def carry_over(actor, revision: PackageRevision, locale: str, source: PackageRevision) -> int:
    """Copy summaries from an earlier revision of the same skill as drafts needing review."""
    require(actor, Action.EDIT_TRANSLATION, revision.skill)
    check_locale(locale)
    if source.skill_id != revision.skill_id or source.pk == revision.pk:
        raise SummaryInvalid("carry over from another revision of the same skill")
    targets = set(summary_targets(revision))
    copied = 0
    for old in source.summaries.filter(locale=locale).prefetch_related("contributors"):
        if old.path not in targets or old.is_empty:
            continue
        existing = Summary.objects.filter(revision=revision, locale=locale, path=old.path).first()
        if existing is not None and not existing.is_empty:
            continue
        summary, _ = Summary.objects.update_or_create(
            revision=revision,
            locale=locale,
            path=old.path,
            defaults={
                "sections": dict(old.sections),
                "source_sha256": _file_sha256(revision, old.path),
                "generator": old.generator,
                "updated_by": actor,
            },
        )
        summary.contributors.add(actor, *old.contributors.all())
        copied += 1
    return copied


def latest_summary_review(summary: Summary) -> SummaryReview | None:
    return summary.reviews.order_by("-created_at", "-id").first()


def approved_summary_review(summary: Summary) -> SummaryReview | None:
    """The approving review if the current content is approved by a non-contributor."""
    review = latest_summary_review(summary)
    if (
        review is None
        or review.decision != Decision.APPROVE
        or review.content_sha256 != summary.content_sha256()
        or summary.is_empty
        or summary.contributors.filter(pk=review.reviewer_id).exists()
    ):
        return None
    return review


@transaction.atomic
def review_summary(actor, summary: Summary, decision: str) -> SummaryReview:
    require(actor, Action.REVIEW, summary.revision.skill)
    if decision not in Decision.values:
        raise ValueError(f"unknown decision {decision!r}")
    if decision == Decision.APPROVE and summary.contributors.filter(pk=actor.pk).exists():
        raise Forbidden("a contributor cannot approve a summary they wrote")
    if decision == Decision.APPROVE and summary.is_empty:
        raise SummaryInvalid("an empty summary cannot be approved")
    return SummaryReview.objects.create(
        summary=summary,
        content_sha256=summary.content_sha256(),
        reviewer=actor,
        decision=decision,
    )


@dataclass(frozen=True)
class BuildResult:
    edition: ReaderEdition
    created: bool


class EditionInputsChanged(Exception):
    """The approved summaries changed after the build was queued."""


def _approved_inputs(revision: PackageRevision, locale: str):
    approved: dict[str, render.ApprovedSummary] = {}
    contributors: set[int] = set()
    for summary in revision.summaries.filter(locale=locale).prefetch_related("contributors"):
        review = approved_summary_review(summary)
        if review is None:
            continue
        authors = tuple(sorted(u.get_username() for u in summary.contributors.all()))
        approved[summary.path] = render.ApprovedSummary(
            path=summary.path,
            sections=dict(summary.sections),
            source_sha256=summary.source_sha256,
            authors=authors,
            generator=summary.generator,
            reviewer=review.reviewer.get_username(),
        )
        contributors |= {u.pk for u in summary.contributors.all()}
    return approved, contributors


def build_inputs_digest(revision: PackageRevision, locale: str) -> str:
    """Everything an edition build depends on: package, locale, approved summaries, renderer."""
    approved, _ = _approved_inputs(revision, locale)
    canonical = json.dumps(
        {
            "package": revision.digest,
            "locale": locale,
            "renderer": render.RENDERER_VERSION,
            "summaries": {
                path: {
                    "sections": dict(s.sections),
                    "source_sha256": s.source_sha256,
                    "authors": list(s.authors),
                    "generator": s.generator,
                    "reviewer": s.reviewer,
                }
                for path, s in sorted(approved.items())
            },
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@transaction.atomic
def build_edition(
    actor, revision: PackageRevision, locale: str, *, expected_inputs: str | None = None
) -> BuildResult:
    """Render and validate the full static tree from approved summaries, then store it.

    With `expected_inputs` (a queued job's pinned digest), refuse to build anything
    else. Building never moves the published edition pointer.
    """
    require(actor, Action.EDIT_TRANSLATION, revision.skill)
    check_locale(locale)
    if expected_inputs is not None and build_inputs_digest(revision, locale) != expected_inputs:
        raise EditionInputsChanged("approved summaries changed since the build was queued")
    approved, contributors = _approved_inputs(revision, locale)

    data = render.EditionInput(
        skill=revision.skill.name,
        package_digest=revision.digest,
        locale=locale,
        files=revision_files(revision),
        summaries=approved,
    )
    try:
        tree = render.build_edition(data)
        digest = edition_digest(tree)
    except render.ExportInvalid as exc:
        raise EditionInvalid(exc.errors) from exc
    except PathError as exc:  # e.g. `a.svg` and `a.svg.download` in one package
        raise EditionInvalid([str(exc)]) from exc

    edition, created = ReaderEdition.objects.get_or_create(
        digest=digest,
        defaults={
            "revision": revision,
            "locale": locale,
            "renderer_version": render.RENDERER_VERSION,
            "created_by": actor,
        },
    )
    if created:
        rows = []
        for path, content in tree.items():
            sha = hashlib.sha256(content).hexdigest()
            blob, _ = Blob.objects.get_or_create(
                sha256=sha, defaults={"size": len(content), "content": content}
            )
            rows.append(EditionFile(edition=edition, path=path, blob=blob))
        EditionFile.objects.bulk_create(rows)
    edition.contributors.add(*contributors)
    return BuildResult(edition, created)


BUILD_JOB = "edition.build"


def enqueue_build(actor, revision: PackageRevision, locale: str):
    """Queue an edition build pinned to today's inputs (SPEC §10 BL-02).

    With a separate worker (`WORKER_ENABLED`) the request only queues it. Without one,
    the Django + PostgreSQL baseline, the same job runs right away in this request.
    """
    from django.conf import settings

    from workshop.jobs.queue import enqueue
    from workshop.jobs.worker import run_inline

    require(actor, Action.EDIT_TRANSLATION, revision.skill)
    check_locale(locale)
    job = enqueue(
        BUILD_JOB,
        {"revision": revision.pk, "locale": locale},
        build_inputs_digest(revision, locale),
        actor,
    )
    if not settings.WORKER_ENABLED:
        job = run_inline(job)
    return job


def build_jobs(revision: PackageRevision, locale: str):
    from workshop.jobs.models import Job

    return Job.objects.filter(
        kind=BUILD_JOB, payload__revision=revision.pk, payload__locale=locale
    ).order_by("-created_at", "-id")


def run_build_job(job) -> dict:
    """Worker side: rebuild only for the pinned inputs, as the requester, if still allowed."""
    from workshop.access.policy import Forbidden
    from workshop.jobs.handlers import PermanentFailure

    try:
        revision = PackageRevision.objects.get(pk=job.payload["revision"])
        result = build_edition(
            job.requested_by,
            revision,
            job.payload["locale"],
            expected_inputs=job.input_digest,
        )
    except (PackageRevision.DoesNotExist, KeyError) as exc:
        raise PermanentFailure(f"bad job payload: {exc}") from exc
    except Forbidden as exc:
        raise PermanentFailure("the requester may no longer build this edition") from exc
    except (EditionInputsChanged, EditionInvalid, SummaryInvalid) as exc:
        raise PermanentFailure(str(exc)) from exc
    return {"edition": result.edition.digest, "created": result.created}


def edition_tree(edition: ReaderEdition) -> dict[str, bytes]:
    rows = edition.files.select_related("blob")
    return {row.path: bytes(row.blob.content) for row in rows}


def edition_zip(edition: ReaderEdition) -> bytes:
    root = f"{edition.revision.skill.name}-{edition.locale}"
    return write_zip(root, edition_tree(edition))


def latest_edition_review(edition: ReaderEdition) -> EditionReview | None:
    return edition.reviews.order_by("-created_at", "-id").first()


def is_edition_approved(edition: ReaderEdition) -> bool:
    review = latest_edition_review(edition)
    return bool(
        review is not None
        and review.decision == Decision.APPROVE
        and not edition.contributors.filter(pk=review.reviewer_id).exists()
    )


@transaction.atomic
def review_edition(actor, edition: ReaderEdition, decision: str) -> EditionReview:
    require(actor, Action.REVIEW, edition.revision.skill)
    if decision not in Decision.values:
        raise ValueError(f"unknown decision {decision!r}")
    if decision == Decision.APPROVE and edition.contributors.filter(pk=actor.pk).exists():
        raise Forbidden("a contributor cannot approve an edition containing their summaries")
    return EditionReview.objects.create(edition=edition, reviewer=actor, decision=decision)


def current_edition(revision: PackageRevision, locale: str) -> ReaderEdition | None:
    row = CurrentEdition.objects.filter(revision=revision, locale=locale).first()
    return row.edition if row else None


@transaction.atomic
def publish_edition(actor, edition: ReaderEdition, expected_current: str | None) -> None:
    """Move the (revision, locale) pointer to an approved edition. Failure keeps the prior one."""
    revision = PackageRevision.objects.select_for_update().get(pk=edition.revision_id)
    require(actor, Action.PUBLISH, revision.skill)
    pointer = CurrentEdition.objects.filter(revision=revision, locale=edition.locale).first()
    current = pointer.edition.digest if pointer else None
    if current != (expected_current or None):
        raise EditionConflict(
            f"expected current edition {expected_current or 'none'}, found {current or 'none'}"
        )
    if not is_edition_approved(edition):
        raise EditionNotApproved(f"{edition.digest} has no valid approval")
    if pointer is None:
        CurrentEdition.objects.create(revision=revision, locale=edition.locale, edition=edition)
    else:
        pointer.edition = edition
        pointer.save(update_fields=["edition"])
    EditionReleaseEvent.objects.create(
        revision=revision,
        locale=edition.locale,
        old_digest=current or "",
        new_digest=edition.digest,
        actor=actor,
    )
