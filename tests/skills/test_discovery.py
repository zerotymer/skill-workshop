"""Well-known discovery index for `npx skills` (SPEC §10 BL-05)."""

import hashlib
import io
import zipfile
from urllib.parse import urlsplit

import pytest
from django.conf import settings
from django.test import Client
from django.urls import reverse

from workshop.access.models import Role
from workshop.skills import discovery, services
from workshop.skills.models import PackageArchive, Review

pytestmark = pytest.mark.django_db

NAME = "pdf-tools"
SITE = "/.well-known/agent-skills/index.json"
SCOPED = f"/skills/{NAME}/.well-known/agent-skills/index.json"


def files(version: str) -> dict[str, bytes]:
    return {
        "SKILL.md": b"---\nname: pdf-tools\ndescription: Read PDFs.\n---\nUse it.\n",
        "references/guide.md": f"# Guide {version}\n".encode(),
    }


@pytest.fixture
def people(make_user, workspace, grant):
    users = {}
    for name, role in [
        ("author", Role.AUTHOR),
        ("reviewer", Role.REVIEWER),
        ("maintainer", Role.MAINTAINER),
        ("reader", Role.READER),
    ]:
        users[name] = make_user(name)
        grant(users[name], role, workspace)
    return users


def release(people, skill, version: str) -> str:
    services.replace_draft(people["author"], skill, files(version))
    revision = services.freeze(people["author"], skill)
    services.review(people["reviewer"], revision, Review.Decision.APPROVE)
    current = skill.published_revision.digest if skill.published_revision_id else None
    services.publish(people["maintainer"], skill, revision.digest, current)
    skill.refresh_from_db()
    return revision.digest


@pytest.fixture
def skill(people, workspace):
    return services.create_skill(people["author"], workspace, NAME)


def make_public(people, skill, digest, public=True):
    services.set_public(people["maintainer"], skill.revisions.get(digest=digest), public)


def test_private_releases_are_not_listed(people, skill):
    release(people, skill, "v1")
    anonymous = Client()
    assert anonymous.get(SITE).json() == {"$schema": discovery.SCHEMA, "skills": []}
    assert anonymous.get(SCOPED).status_code == 404


def test_public_release_entry_matches_the_served_archive(people, skill):
    digest = release(people, skill, "v1")
    make_public(people, skill, digest)

    response = Client().get(SITE)
    assert response.status_code == 200
    assert response["Content-Type"] == "application/json"
    assert response["Cache-Control"] == "no-cache"
    index = response.json()
    assert index["$schema"] == "https://schemas.agentskills.io/discovery/0.2.0/schema.json"
    (entry,) = index["skills"]
    package = reverse("web:version_skill_zip", kwargs={"name": NAME, "digest": digest})
    assert entry == {
        "name": NAME,
        "type": "archive",
        "description": "Read PDFs.",
        "url": f"{settings.WORKSHOP_ORIGIN}{package}",
        "digest": entry["digest"],
    }
    archive = Client().get(urlsplit(entry["url"]).path)
    assert archive.status_code == 200
    assert entry["digest"] == "sha256:" + hashlib.sha256(archive.content).hexdigest()
    # The CLI needs SKILL.md at the archive root; package.zip keeps its root directory.
    with zipfile.ZipFile(io.BytesIO(archive.content)) as flat:
        assert sorted(flat.namelist()) == ["SKILL.md", "references/", "references/guide.md"]
        assert flat.read("SKILL.md") == files("v1")["SKILL.md"]
    package_zip = Client().get(
        reverse("web:version_package", kwargs={"name": NAME, "digest": digest})
    )
    with zipfile.ZipFile(io.BytesIO(package_zip.content)) as rooted:
        assert f"{NAME}/SKILL.md" in rooted.namelist()
    assert Client().get(SCOPED).json()["skills"] == [entry]


def test_private_newer_release_keeps_the_public_one_listed(people, skill):
    public = release(people, skill, "v1")
    make_public(people, skill, public)
    release(people, skill, "v2")  # current release, private
    (entry,) = Client().get(SITE).json()["skills"]
    assert public in entry["url"]


def test_withdrawal_removes_the_entry_on_the_next_request(people, skill):
    digest = release(people, skill, "v1")
    make_public(people, skill, digest)
    assert len(Client().get(SITE).json()["skills"]) == 1
    make_public(people, skill, digest, public=False)
    assert Client().get(SITE).json()["skills"] == []
    assert Client().get(SCOPED).status_code == 404


def test_unpublished_skills_never_appear(people, skill, workspace):
    other = services.create_skill(people["author"], workspace, "draft-only")
    services.replace_draft(
        people["author"], other, {"SKILL.md": b"---\nname: draft-only\ndescription: x\n---\n"}
    )
    services.freeze(people["author"], other)
    digest = release(people, skill, "v1")
    make_public(people, skill, digest)
    names = [s["name"] for s in Client().get(SITE).json()["skills"]]
    assert names == [NAME]
    assert Client().get("/skills/draft-only/.well-known/agent-skills/index.json").status_code == 404


def test_archives_are_stored_once_per_layout_and_served_byte_for_byte(people, skill):
    digest = release(people, skill, "v1")
    revision = skill.revisions.get(digest=digest)
    package, flat = services.package_zip(revision), services.flat_zip(revision)
    assert services.package_zip(revision) == package and services.flat_zip(revision) == flat
    assert package != flat
    stored = dict(PackageArchive.objects.filter(revision=revision).values_list("layout", "blob_id"))
    assert stored == {
        "package": hashlib.sha256(package).hexdigest(),
        "flat": hashlib.sha256(flat).hexdigest(),
    }


def test_cli_limit_warnings_reach_authors_only(people, skill, monkeypatch):
    release(people, skill, "v1")
    monkeypatch.setattr(services, "CLI_MAX_FILES", 1)
    author, reader = Client(), Client()
    author.force_login(people["author"])
    reader.force_login(people["reader"])
    url = reverse("web:skill_detail", kwargs={"name": NAME})
    assert "npx skills would refuse" in author.get(url).content.decode()
    assert "npx skills would refuse" not in reader.get(url).content.decode()


def test_connect_page_shows_install_commands():
    page = Client().get("/connect").content.decode()
    assert f"npx skills add {settings.WORKSHOP_ORIGIN}/skills/" in page
    assert "DISABLE_TELEMETRY=1" in page
