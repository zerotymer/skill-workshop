"""Concurrent publishers serialize on the skill row (SPEC §3, acceptance criterion 6)."""

import threading

import pytest
from django.contrib.auth import get_user_model
from django.db import connection

from workshop.access import services as access
from workshop.access.models import Role
from workshop.skills import services
from workshop.skills.models import ReleaseEvent, Review

pytestmark = pytest.mark.django_db(transaction=True)


def package(text: bytes) -> dict[str, bytes]:
    return {"SKILL.md": b"---\nname: race\ndescription: Race.\n---\n" + text}


def test_two_publishers_with_the_same_expected_release():
    users = get_user_model().objects
    user, reviewer = users.create_user("maintainer"), users.create_user("reviewer")
    workspace = access.create_workspace(user, "w", "W")
    for role in (Role.AUTHOR, Role.MAINTAINER):
        access.grant_role(user, workspace, role, user=user)
    access.grant_role(user, workspace, Role.REVIEWER, user=reviewer)
    skill = services.create_skill(user, workspace, "race")

    def frozen_and_approved(text):
        services.replace_draft(user, skill, package(text))
        revision = services.freeze(user, skill)
        services.review(reviewer, revision, Review.Decision.APPROVE)
        return revision.digest

    base = frozen_and_approved(b"base")
    services.publish(user, skill, base, None)
    digests = [frozen_and_approved(text) for text in (b"one", b"two")]

    barrier = threading.Barrier(2)
    outcomes: dict[str, str] = {}

    def attempt(digest):
        try:
            barrier.wait()
            services.publish(user, skill, digest, base)
            outcomes[digest] = "published"
        except services.PublishConflict:
            outcomes[digest] = "conflict"
        finally:
            connection.close()

    threads = [threading.Thread(target=attempt, args=(d,)) for d in digests]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    assert sorted(outcomes.values()) == ["conflict", "published"]
    winner = next(d for d, o in outcomes.items() if o == "published")
    skill.refresh_from_db()
    assert skill.published_revision.digest == winner
    events = list(ReleaseEvent.objects.filter(skill=skill).order_by("id"))
    assert [(e.old_digest, e.new_digest) for e in events] == [("", base), (base, winner)]
