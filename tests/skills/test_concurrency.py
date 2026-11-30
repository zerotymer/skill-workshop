"""Concurrent publishers serialize on the skill row (SPEC §3, acceptance criterion 6)."""

import threading

import pytest
from django.contrib.auth import get_user_model
from django.db import connection

from workshop.accounts.models import Workspace
from workshop.skills import services
from workshop.skills.models import ReleaseEvent

pytestmark = pytest.mark.django_db(transaction=True)


def package(text: bytes) -> dict[str, bytes]:
    return {"SKILL.md": b"---\nname: race\ndescription: Race.\n---\n" + text}


def test_two_publishers_with_the_same_expected_release():
    user = get_user_model().objects.create_user("maintainer")
    skill = services.create_skill(user, Workspace.objects.create(slug="w", name="W"), "race")
    services.replace_draft(user, skill, package(b"base"))
    base = services.freeze(user, skill).digest
    services.publish(user, skill, base, None)
    digests = []
    for text in (b"one", b"two"):
        services.replace_draft(user, skill, package(text))
        digests.append(services.freeze(user, skill).digest)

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
