"""Fixtures for the M4 edition tests: four role holders and a published package."""

import pytest

from workshop.access.models import Role
from workshop.skills import services
from workshop.skills.models import Review

from .helpers import FILES, NAME, client_for


@pytest.fixture
def people(make_user, workspace, grant):
    roles = {
        "author": Role.AUTHOR,
        "reviewer": Role.REVIEWER,
        "maintainer": Role.MAINTAINER,
        "reader": Role.READER,
    }
    users = {}
    for name, role in roles.items():
        users[name] = make_user(name)
        grant(users[name], role, workspace)
    return users


@pytest.fixture
def clients(people):
    return {name: client_for(user) for name, user in people.items()}


@pytest.fixture
def published(people, workspace):
    """The package published through the M2/M3 flow; returns its revision."""
    author = people["author"]
    skill = services.create_skill(author, workspace, NAME)
    services.replace_draft(author, skill, FILES)
    revision = services.freeze(author, skill)
    services.review(people["reviewer"], revision, Review.Decision.APPROVE)
    services.publish(people["maintainer"], skill, revision.digest, None)
    return revision
