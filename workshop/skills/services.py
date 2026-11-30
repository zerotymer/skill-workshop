"""Application services for import, freeze, publish and rollback (SPEC §2, §3).

Web, REST and MCP adapters call these functions; none of them contain HTTP logic.
Bundled scripts are never executed.
"""

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass

from django.conf import settings
from django.db import IntegrityError, transaction
from skills_ref.errors import ParseError
from skills_ref.parser import parse_frontmatter

from workshop.access.policy import Action, Forbidden, require
from workshop.domain.archive import (
    ArchiveError,
    ArchiveLimits,
    read_zip,
    split_package_root,
    write_zip,
)
from workshop.domain.digest import package_digest
from workshop.domain.package import validate_package

from .models import (
    Blob,
    Draft,
    DraftFile,
    PackageArchive,
    PackageRevision,
    ReleaseEvent,
    Review,
    RevisionFile,
    Skill,
    VisibilityEvent,
)


class PackageInvalid(ValueError):
    """The package cannot be imported or frozen."""

    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


class PublishConflict(RuntimeError):
    """The expected current release is no longer current (maps to 409)."""

    def __init__(self, expected: str | None, actual: str | None):
        super().__init__(f"expected current release {expected or 'none'}, found {actual or 'none'}")
        self.expected = expected
        self.actual = actual


class NotPublishable(ValueError):
    """The target revision cannot be published or rolled back to."""


class NotApproved(NotPublishable):
    """The target digest has no valid approval."""


@dataclass(frozen=True)
class ManifestEntry:
    path: str
    size: int
    sha256: str


def archive_limits() -> ArchiveLimits:
    return ArchiveLimits(**getattr(settings, "PACKAGE_ARCHIVE_LIMITS", {}))


def _store_blob(content: bytes) -> Blob:
    sha = hashlib.sha256(content).hexdigest()
    blob, _ = Blob.objects.get_or_create(
        sha256=sha, defaults={"size": len(content), "content": content}
    )
    return blob


def _sorted_paths(paths) -> list[str]:
    return sorted(paths, key=lambda p: p.encode("utf-8"))


@transaction.atomic
def create_skill(actor, workspace, name: str) -> Skill:
    require(actor, Action.CREATE_SKILL, workspace)
    skill = Skill.objects.create(workspace=workspace, name=name, created_by=actor)
    Draft.objects.create(skill=skill, updated_by=actor)
    return skill


@transaction.atomic
def import_zip(actor, skill: Skill, data: bytes) -> Draft:
    """Replace the skill's draft with a ZIP package whose root directory is the skill name."""
    require(actor, Action.IMPORT, skill)
    try:
        root, files = split_package_root(read_zip(data, archive_limits()))
    except ArchiveError as exc:
        raise PackageInvalid([str(exc)]) from exc
    if root != skill.name:
        raise PackageInvalid([f"archive root {root!r} does not match skill name {skill.name!r}"])
    return replace_draft(actor, skill, files)


@transaction.atomic
def replace_draft(actor, skill: Skill, files: Mapping[str, bytes]) -> Draft:
    """Replace the draft tree, attributing every added, changed or deleted path to `actor`.

    Unchanged files keep their contributors; a changed file keeps its earlier
    contributors too, because its new content may still derive from theirs.
    """
    require(actor, Action.IMPORT, skill)
    draft = Draft.objects.select_for_update().get(skill=skill)
    existing = {row.path: row for row in draft.files.all()}
    removed = set(existing) - set(files)
    if removed:
        draft.files.filter(path__in=removed).delete()
        draft.removal_contributors.add(actor)
    for path, content in files.items():
        blob = _store_blob(content)
        row = existing.get(path)
        if row is None:
            row = DraftFile.objects.create(draft=draft, path=path, blob=blob)
        elif row.blob_id == blob.sha256:
            continue
        else:
            row.blob = blob
            row.save(update_fields=["blob"])
        row.contributors.add(actor)
    draft.updated_by = actor
    draft.save()
    return draft


def _load(file_rows) -> dict[str, bytes]:
    return {row.path: bytes(row.blob.content) for row in file_rows.select_related("blob")}


def draft_files(skill: Skill) -> dict[str, bytes]:
    return _load(skill.draft.files.all())


def revision_files(revision: PackageRevision) -> dict[str, bytes]:
    return _load(revision.files.all())


@transaction.atomic
def freeze(actor, skill: Skill) -> PackageRevision:
    """Validate the draft and freeze it as an immutable revision (reused if identical)."""
    require(actor, Action.FREEZE, skill)
    draft = Draft.objects.select_for_update().get(skill=skill)
    files = _load(draft.files.all())
    errors = validate_package(skill.name, files)
    if errors:
        raise PackageInvalid(errors)
    digest = package_digest(files)
    revision, created = PackageRevision.objects.get_or_create(
        skill=skill, digest=digest, defaults={"created_by": actor}
    )
    if created:
        blobs = {row.path: row.blob_id for row in draft.files.all()}
        RevisionFile.objects.bulk_create(
            RevisionFile(revision=revision, path=path, blob_id=blobs[path])
            for path in _sorted_paths(blobs)
        )
    # A reused revision gains the new editors too, which can invalidate an approval.
    editors = set(
        DraftFile.contributors.through.objects.filter(draftfile__draft=draft).values_list(
            "user_id", flat=True
        )
    )
    editors |= set(draft.removal_contributors.values_list("pk", flat=True))
    revision.contributors.add(*editors)
    draft.removal_contributors.clear()
    return revision


def latest_review(revision: PackageRevision) -> Review | None:
    return revision.reviews.order_by("-created_at", "-id").first()


def is_approved(revision: PackageRevision) -> bool:
    """Approved when the latest review approves and its reviewer never edited the tree."""
    review = latest_review(revision)
    return bool(
        review is not None
        and review.decision == Review.Decision.APPROVE
        and not revision.contributors.filter(pk=review.reviewer_id).exists()
    )


@transaction.atomic
def review(actor, revision: PackageRevision, decision: str) -> Review:
    """Record a review decision bound to this revision's digest."""
    require(actor, Action.REVIEW, revision.skill)
    if decision not in Review.Decision.values:
        raise ValueError(f"unknown decision {decision!r}")
    if decision == Review.Decision.APPROVE and revision.contributors.filter(pk=actor.pk).exists():
        raise Forbidden("a contributor cannot approve a candidate they edited")
    return Review.objects.create(revision=revision, reviewer=actor, decision=decision)


def get_revision(skill: Skill, digest: str) -> PackageRevision:
    return PackageRevision.objects.get(skill=skill, digest=digest)


def _move_pointer(actor, skill: Skill, digest: str, expected: str | None, rollback: bool):
    locked = Skill.objects.select_for_update().get(pk=skill.pk)
    # Authorization and approval are checked inside the release transaction.
    require(actor, Action.PUBLISH, locked)
    current = locked.published_revision.digest if locked.published_revision_id else None
    if current != (expected or None):
        raise PublishConflict(expected, current)
    try:
        target = PackageRevision.objects.get(skill=locked, digest=digest)
    except PackageRevision.DoesNotExist as exc:
        raise NotPublishable(f"no frozen revision {digest} for {skill.name}") from exc
    if rollback:
        if not locked.release_events.filter(new_digest=digest).exists():
            raise NotPublishable(f"{digest} was never published")
    elif not is_approved(target):
        raise NotApproved(f"{digest} has no valid approval")
    locked.published_revision = target
    locked.save(update_fields=["published_revision"])
    event = ReleaseEvent.objects.create(
        skill=locked,
        action=ReleaseEvent.Action.ROLLBACK if rollback else ReleaseEvent.Action.PUBLISH,
        old_digest=current or "",
        new_digest=digest,
        actor=actor,
    )
    # Outbox rows and delivery jobs commit or roll back with the release (BL-04).
    from workshop.hooks.delivery import record_release

    record_release(event)
    skill.published_revision = target
    return target


@transaction.atomic
def publish(actor, skill: Skill, digest: str, expected_current: str | None) -> PackageRevision:
    return _move_pointer(actor, skill, digest, expected_current, rollback=False)


@transaction.atomic
def rollback(actor, skill: Skill, digest: str, expected_current: str | None) -> PackageRevision:
    return _move_pointer(actor, skill, digest, expected_current, rollback=True)


@transaction.atomic
def set_public(actor, revision: PackageRevision, public: bool) -> None:
    """Explicitly release a published revision to everyone, or withdraw it (SPEC §7)."""
    locked = PackageRevision.objects.select_for_update().get(pk=revision.pk)
    require(actor, Action.PUBLISH, locked.skill)
    if public and not locked.skill.release_events.filter(new_digest=locked.digest).exists():
        raise NotPublishable(f"{locked.digest} has never been published")
    if locked.is_public == public:
        return
    locked.is_public = public
    locked.save(update_fields=["is_public"])
    VisibilityEvent.objects.create(revision=locked, public=public, actor=actor)
    revision.is_public = public


def manifest(revision: PackageRevision) -> list[ManifestEntry]:
    rows = revision.files.select_related("blob").only("path", "blob__sha256", "blob__size")
    entries = [ManifestEntry(r.path, r.blob.size, r.blob.sha256) for r in rows]
    return sorted(entries, key=lambda e: e.path.encode("utf-8"))


def package_archive(revision: PackageRevision, layout: str = PackageArchive.Layout.PACKAGE) -> Blob:
    """The stored archive of a revision in `layout`, built on first use.

    Downloads and the discovery index read the same blob, so a published SHA-256
    always matches the bytes served.
    """
    existing = (
        PackageArchive.objects.select_related("blob")
        .filter(revision=revision, layout=layout)
        .first()
    )
    if existing is not None:
        return existing.blob
    root = revision.skill.name if layout == PackageArchive.Layout.PACKAGE else None
    blob = _store_blob(write_zip(root, revision_files(revision)))
    try:
        with transaction.atomic():
            PackageArchive.objects.create(revision=revision, layout=layout, blob=blob)
    except IntegrityError:  # a concurrent request stored it first
        stored = PackageArchive.objects.select_related("blob")
        return stored.get(revision=revision, layout=layout).blob
    return blob


def package_zip(revision: PackageRevision) -> bytes:
    """Installable archive with the skill name as root directory, byte-identical per revision."""
    return bytes(package_archive(revision).content)


def flat_zip(revision: PackageRevision) -> bytes:
    """Archive with SKILL.md at its root, for `npx skills` discovery (SPEC §10 BL-05)."""
    return bytes(package_archive(revision, PackageArchive.Layout.FLAT).content)


# Default limits of the `skills` CLI (SPEC §10 BL-05).
CLI_MAX_DOWNLOAD_BYTES = 10 * 1024 * 1024
CLI_MAX_EXTRACT_BYTES = 25 * 1024 * 1024
CLI_MAX_FILES = 1000


def cli_limit_warnings(revision: PackageRevision) -> list[str]:
    """Reasons `npx skills` would refuse this revision with its default limits."""
    archive = package_archive(revision, PackageArchive.Layout.FLAT)  # what the CLI downloads
    sizes = list(revision.files.values_list("blob__size", flat=True))
    warnings = []
    if archive.size > CLI_MAX_DOWNLOAD_BYTES:
        warnings.append(f"archive is {archive.size} bytes; the CLI downloads at most 10 MiB")
    if sum(sizes) > CLI_MAX_EXTRACT_BYTES:
        warnings.append(f"unpacked size is {sum(sizes)} bytes; the CLI extracts at most 25 MiB")
    if len(sizes) > CLI_MAX_FILES:
        warnings.append(f"{len(sizes)} files; the CLI extracts at most {CLI_MAX_FILES}")
    return warnings


def skill_description(revision: PackageRevision) -> str:
    """The `description` from the revision's SKILL.md frontmatter, or an empty string."""
    row = revision.files.select_related("blob").filter(path="SKILL.md").first()
    try:
        metadata, _ = parse_frontmatter(bytes(row.blob.content).decode("utf-8") if row else "")
    except ParseError, UnicodeDecodeError:
        return ""
    return str(metadata.get("description", ""))
