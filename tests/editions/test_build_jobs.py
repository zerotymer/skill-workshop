"""Edition builds on the background worker (SPEC §10 BL-02)."""

import pytest

from workshop.access import services as access
from workshop.access.models import RoleGrant
from workshop.editions import services as editions
from workshop.editions.models import CurrentEdition, ReaderEdition
from workshop.jobs.models import Job
from workshop.jobs.worker import run_pending

from .helpers import SKILL_SUMMARY, editor_url, review_summary, save_summary

pytestmark = pytest.mark.django_db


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
