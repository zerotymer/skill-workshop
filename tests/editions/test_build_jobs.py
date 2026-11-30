"""Edition builds: queued for a separate worker, or run in the request without one.

SPEC §10 BL-02 adds the worker; SPEC §9 criterion 1 needs the Django + PostgreSQL
baseline to build editions without it.
"""

import pytest

from workshop.access import services as access
from workshop.access.models import RoleGrant
from workshop.access.policy import Forbidden
from workshop.editions import services as editions
from workshop.editions.models import CurrentEdition, ReaderEdition
from workshop.jobs.models import Job
from workshop.jobs.queue import enqueue
from workshop.jobs.worker import run_pending

from .helpers import SKILL_SUMMARY, editor_url, review_summary, save_summary

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def worker(settings):  # noqa: F811 - the pytest-django fixture
    """Most tests here are about the queue, so a separate worker is configured."""
    settings.WORKER_ENABLED = True


def approved_summary(clients, revision, **sections):
    save_summary(clients["author"], revision, "SKILL.md", **sections)
    assert review_summary(clients["reviewer"], revision, "SKILL.md").status_code == 302


def test_build_button_queues_a_job_and_the_worker_builds(published, clients):
    approved_summary(clients, published, **SKILL_SUMMARY)
    skill = published.skill
    current_before = skill.published_revision_id

    response = clients["author"].post(editor_url("edition_build", published))
    assert response.status_code == 302
    (job,) = Job.objects.all()
    assert job.status == Job.Status.QUEUED and job.kind == "edition.build"
    assert not ReaderEdition.objects.exists()  # nothing happened in the request
    page = clients["author"].get(editor_url("edition_editor", published)).content.decode()
    assert f"#{job.pk}" in page and "queued" in page

    # Queuing the same inputs again does not add work.
    clients["author"].post(editor_url("edition_build", published))
    assert Job.objects.count() == 1

    (done,) = run_pending()
    assert done.status == Job.Status.SUCCEEDED
    edition = ReaderEdition.objects.get()
    assert done.result == {"edition": edition.digest, "created": True}
    # Building never moves a release or edition pointer.
    skill.refresh_from_db()
    assert skill.published_revision_id == current_before
    assert not CurrentEdition.objects.exists()


def test_changed_inputs_fail_the_queued_build(published, clients, people):
    approved_summary(clients, published, **SKILL_SUMMARY)
    job = editions.enqueue_build(people["author"], published, "ko")
    approved_summary(clients, published, **{**SKILL_SUMMARY, "purpose": "바뀐 목적"})

    (done,) = run_pending()
    assert done.pk == job.pk
    assert done.status == Job.Status.FAILED and done.attempts == 1
    assert "changed since the build was queued" in done.error
    assert not ReaderEdition.objects.exists()


def test_revoked_requester_fails_the_queued_build(published, clients, people, owner, workspace):
    approved_summary(clients, published, **SKILL_SUMMARY)
    editions.enqueue_build(people["author"], published, "ko")
    grant = RoleGrant.objects.get(user=people["author"], workspace=workspace)
    access.revoke_grant(owner, workspace, grant.pk)

    (done,) = run_pending()
    assert done.status == Job.Status.FAILED
    assert "no longer build" in done.error
    assert not ReaderEdition.objects.exists()


# Baseline without a worker (criterion 1) ---------------------------------------------


def test_without_a_worker_the_request_builds_the_edition(published, clients, settings, people):
    settings.WORKER_ENABLED = False
    approved_summary(clients, published, **SKILL_SUMMARY)
    # Unrelated queued work must stay for a worker; only the build runs inline.
    other = enqueue("noop", {}, "sha256:" + "7" * 64, people["author"])

    response = clients["author"].post(editor_url("edition_build", published))
    assert response.status_code == 302
    edition = ReaderEdition.objects.get()  # built before the response returned
    job = Job.objects.get(kind="edition.build")
    assert job.status == Job.Status.SUCCEEDED and job.attempts == 1
    assert job.result == {"edition": edition.digest, "created": True}
    assert job.lease_owner == "" and job.started_at is not None
    other.refresh_from_db()
    assert other.status == Job.Status.QUEUED and other.attempts == 0
    page = clients["author"].get(editor_url("edition_editor", published)).content.decode()
    assert "no background worker is configured" in page

    # The same inputs again reuse the edition; nothing new is queued.
    clients["author"].post(editor_url("edition_build", published))
    assert ReaderEdition.objects.count() == 1


def test_without_a_worker_rechecks_still_apply(published, clients, settings, people):
    settings.WORKER_ENABLED = False
    approved_summary(clients, published, **SKILL_SUMMARY)
    with pytest.raises(Forbidden):
        editions.enqueue_build(people["reader"], published, "ko")
    job = editions.enqueue_build(people["author"], published, "ko")
    assert job.status == Job.Status.SUCCEEDED
    assert run_pending() == []  # nothing left for a worker


def test_check_warns_when_worker_only_features_lack_a_worker(settings):
    from workshop.jobs.checks import worker_required

    settings.WORKER_ENABLED = False
    settings.EVALUATION_ENABLED = True
    settings.HOOK_OUTBOUND_ENABLED = True
    warnings = worker_required(None)
    assert [w.id for w in warnings] == ["jobs.W001", "jobs.W001"]
    assert "EVALUATION_ENABLED" in warnings[0].msg and "HOOK_OUTBOUND_ENABLED" in warnings[1].msg
    settings.WORKER_ENABLED = True
    assert worker_required(None) == []
    settings.WORKER_ENABLED, settings.EVALUATION_ENABLED = False, False
    settings.HOOK_OUTBOUND_ENABLED = False
    assert worker_required(None) == []
