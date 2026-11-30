import pytest
from django.contrib.auth import get_user_model

from workshop.access import services as access
from workshop.access.models import Role


@pytest.fixture
def make_user(db):
    def make(username: str):
        return get_user_model().objects.create_user(username)

    return make


@pytest.fixture
def owner(make_user):
    return make_user("owner")


@pytest.fixture
def workspace(owner):
    return access.create_workspace(owner, "team", "Team")


@pytest.fixture
def grant(owner):
    """grant(user_or_team, role, workspace, skill=None) as the workspace Owner."""

    def give(subject, role: Role, workspace, skill=None):
        kind = "team" if subject.__class__.__name__ == "Team" else "user"
        return access.grant_role(owner, workspace, role, skill=skill, **{kind: subject})

    return give
