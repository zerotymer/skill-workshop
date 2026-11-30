import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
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


@pytest.fixture(scope="session", autouse=True)
def test_signing_key():
    """Sign test tokens with a throwaway key instead of the developer's `.keys/` file."""
    from django.conf import settings

    from workshop.oauth.keys import get_signing_key

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    settings.JWT_SIGNING_KEY = pem
    get_signing_key.cache_clear()
    yield key
    get_signing_key.cache_clear()
