"""Runtime evaluation services (SPEC §10 BL-02).

- Profiles: a Maintainer of the scope creates or disables them; the image must be on
  the operator's `EVALUATION_ALLOWED_IMAGES`.
- Requests: anyone who may evaluate a candidate (Author, Reviewer, Maintainer) queues
  an `evaluation.run` job pinned to the revision digest and the profile's spec.
- The job re-checks everything when it runs, materializes the package into a
  temporary directory and hands it to the runner. Its return value is the job
  result; evaluations never change a release pointer.
"""

import hashlib
import json
import os
import tempfile
from pathlib import Path

from django.conf import settings
from django.db import transaction
from django.db.models import Q

from workshop.access import policy
from workshop.access.policy import Action, Forbidden, NotVisible, can_in_scope, require_in_scope
from workshop.jobs import queue
from workshop.jobs.handlers import PermanentFailure
from workshop.skills.models import PackageRevision

from . import runner as runners
from .models import Evaluation, EvaluationProfile, ProfileAuditEvent

JOB_KIND = "evaluation.run"
MIN_MEMORY_MB, MAX_MEMORY_MB, DEFAULT_MEMORY_MB = 64, 4096, 256
DEFAULT_TIMEOUT = 60
MAX_COMMAND_PARTS, MAX_PART_LENGTH = 32, 1000


class EvaluationInvalid(ValueError):
    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


class EvaluationsDisabled(EvaluationInvalid):
    def __init__(self):
        super().__init__(["runtime evaluation is not enabled on this server"])


# Profiles ---------------------------------------------------------------------------


def validate_profile(image: str, command, timeout_seconds, memory_mb) -> tuple[dict, list[str]]:
    errors: list[str] = []
    image = (image or "").strip()
    if image not in settings.EVALUATION_ALLOWED_IMAGES:
        errors.append(f"image {image!r} is not approved by an administrator")
    if isinstance(command, str):
        command = command.split()
    if (
        not isinstance(command, list)
        or not 1 <= len(command) <= MAX_COMMAND_PARTS
        or not all(isinstance(p, str) and 0 < len(p) <= MAX_PART_LENGTH for p in command)
    ):
        errors.append(f"command must be 1-{MAX_COMMAND_PARTS} non-empty strings")
        command = []
    limits = {}
    for key, value, low, high, default in [
        ("timeout_seconds", timeout_seconds, 1, settings.EVALUATION_MAX_TIMEOUT_SECONDS, 60),
        ("memory_mb", memory_mb, MIN_MEMORY_MB, MAX_MEMORY_MB, DEFAULT_MEMORY_MB),
    ]:
        try:
            number = int(value) if value not in (None, "") else default
            if not low <= number <= high:
                raise ValueError
        except TypeError, ValueError:
            errors.append(f"{key} must be {low}-{high}")
            number = default
        limits[key] = number
    return {"image": image, "command": command, **limits}, errors


def visible_profiles(actor, workspace):
    rows = EvaluationProfile.objects.filter(workspace=workspace).select_related("skill")
    return [p for p in rows if can_in_scope(actor, Action.READ_CANDIDATE, workspace, p.skill)]


def profiles_for(skill):
    """Enabled profiles that apply to this skill: workspace-wide or its own."""
    return EvaluationProfile.objects.filter(workspace_id=skill.workspace_id, enabled=True).filter(
        Q(skill__isnull=True) | Q(skill=skill)
    )


@transaction.atomic
def create_profile(actor, workspace, name, skill, image, command, timeout_seconds, memory_mb):
    require_in_scope(actor, Action.PUBLISH, workspace, skill)
    if skill is not None and skill.workspace_id != workspace.pk:
        raise EvaluationInvalid(["skill belongs to another workspace"])
    clean, errors = validate_profile(image, command, timeout_seconds, memory_mb)
    if not (name or "").strip():
        errors.append("name is required")
    if errors:
        raise EvaluationInvalid(errors)
    profile = EvaluationProfile.objects.create(
        workspace=workspace, skill=skill, name=name.strip(), created_by=actor, **clean
    )
    ProfileAuditEvent.objects.create(
        profile=profile, actor=actor, action=ProfileAuditEvent.Action.CREATE
    )
    return profile


@transaction.atomic
def disable_profile(actor, profile) -> None:
    locked = EvaluationProfile.objects.select_for_update().get(pk=profile.pk)
    require_in_scope(actor, Action.PUBLISH, locked.workspace, locked.skill)
    if not locked.enabled:
        return
    locked.enabled = False
    locked.save(update_fields=["enabled"])
    ProfileAuditEvent.objects.create(
        profile=locked, actor=actor, action=ProfileAuditEvent.Action.DISABLE
    )


# Requests ---------------------------------------------------------------------------


def input_digest(revision: PackageRevision, profile: EvaluationProfile) -> str:
    material = json.dumps(
        {"revision": revision.digest, "profile": profile.pk, "spec": profile.spec()},
        sort_keys=True,
        separators=(",", ":"),
    )
    return "sha256:" + hashlib.sha256(material.encode()).hexdigest()


@transaction.atomic
def request(actor, revision: PackageRevision, profile: EvaluationProfile) -> Evaluation:
    """Queue an evaluation; an identical active one is reused."""
    if not settings.EVALUATION_ENABLED:
        raise EvaluationsDisabled()
    skill = revision.skill
    policy.require(actor, Action.EVALUATE, skill)
    if (
        not profile.enabled
        or profile.workspace_id != skill.workspace_id
        or (profile.skill_id is not None and profile.skill_id != skill.pk)
    ):
        raise EvaluationInvalid(["this profile does not apply to the skill"])
    _, errors = validate_profile(
        profile.image, profile.command, profile.timeout_seconds, profile.memory_mb
    )
    if errors:
        raise EvaluationInvalid(errors)
    job = queue.enqueue(
        JOB_KIND,
        {"revision": revision.pk, "profile": profile.pk},
        input_digest(revision, profile),
        actor,
        max_attempts=2,
    )
    existing = Evaluation.objects.filter(job=job).first()
    if existing is not None:
        return existing
    return Evaluation.objects.create(
        profile=profile, revision=revision, job=job, spec=profile.spec(), requested_by=actor
    )


def visible_evaluations(actor, skill, limit: int = 50) -> list[Evaluation]:
    if not policy.can(actor, Action.READ_CANDIDATE, skill):
        return []
    return list(
        Evaluation.objects.filter(revision__skill=skill)
        .select_related("profile", "revision", "job", "requested_by")
        .order_by("-created_at", "-id")[:limit]
    )


def get_visible_evaluation(actor, skill, pk: int) -> Evaluation:
    row = (
        Evaluation.objects.filter(revision__skill=skill, pk=pk)
        .select_related("profile", "revision", "job")
        .first()
    )
    if row is None or not policy.can(actor, Action.READ_CANDIDATE, skill):
        raise NotVisible(pk)
    return row


def status(evaluation: Evaluation) -> str:
    """queued, running, passed, failed, timeout or error (the job itself failed)."""
    job = evaluation.job
    if job.status == job.Status.SUCCEEDED:
        return (job.result or {}).get("outcome", "error")
    if job.status == job.Status.FAILED:
        return "error"
    return job.status


def as_json(evaluation: Evaluation) -> dict:
    job = evaluation.job
    return {
        "id": evaluation.pk,
        "digest": evaluation.revision.digest,
        "profile": evaluation.profile.name,
        "spec": evaluation.spec,
        "status": status(evaluation),
        "attempts": job.attempts,
        "result": job.result,
        "error": job.error or None,
        "created_at": evaluation.created_at.isoformat(),
    }


# Worker -----------------------------------------------------------------------------


def _materialize(revision: PackageRevision, root: Path) -> Path:
    package = root / "skill"
    package.mkdir(mode=0o755)
    for row in revision.files.select_related("blob"):
        target = package.joinpath(*row.path.split("/"))
        target.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
        target.write_bytes(bytes(row.blob.content))
        target.chmod(0o644)
    for directory in [package, *[p for p in package.rglob("*") if p.is_dir()]]:
        directory.chmod(0o755)  # readable by the container's unprivileged user
    return package


def run_job(job) -> dict:
    """Worker side: re-check the pinned inputs and permissions, then run once."""
    if not settings.EVALUATION_ENABLED:
        raise PermanentFailure("runtime evaluation is not enabled")
    try:
        evaluation = Evaluation.objects.select_related("revision__skill", "profile").get(job=job)
    except Evaluation.DoesNotExist as exc:
        raise PermanentFailure("no evaluation for this job") from exc
    revision, profile = evaluation.revision, evaluation.profile
    try:
        policy.require(job.requested_by, Action.EVALUATE, revision.skill)
    except Forbidden as exc:
        raise PermanentFailure("the requester may no longer evaluate this skill") from exc
    if not profile.enabled:
        raise PermanentFailure("the profile was disabled")
    if profile.spec() != evaluation.spec or input_digest(revision, profile) != job.input_digest:
        raise PermanentFailure("the pinned inputs changed")
    _, errors = validate_profile(**evaluation.spec)
    if errors:
        raise PermanentFailure("; ".join(errors))

    spec = evaluation.spec
    with tempfile.TemporaryDirectory(prefix="workshop-eval-") as tmp:
        root = Path(tmp)
        os.chmod(root, 0o755)  # noqa: S103 - read-only access for the container user
        package = _materialize(revision, root)
        result = runners.get_runner().run(
            runners.RunSpec(
                job_id=job.pk,
                attempt=job.attempts,
                digest=revision.digest,
                image=spec["image"],
                command=list(spec["command"]),
                timeout_seconds=spec["timeout_seconds"],
                memory_mb=spec["memory_mb"],
                package_dir=package,
            )
        )
    return {"digest": revision.digest, **result.as_dict()}
