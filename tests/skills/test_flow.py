"""M2 integration tests: SPEC §9 acceptance criteria 2, 3, 6 and 7 over the web adapter.

The acting user is an Author and Maintainer; a separate Reviewer approves each candidate.
"""

import io
import json
import zipfile

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse

from workshop.access import services as access
from workshop.access.models import Role
from workshop.domain.digest import package_digest
from workshop.skills import services
from workshop.skills.models import AppendOnlyError, ReleaseEvent, Review, Skill

pytestmark = pytest.mark.django_db

NAME = "pdf-tools"
FILES = {
    "SKILL.md": (
        b"---\nname: pdf-tools\ndescription: Work with PDF files.\n---\r\n\n"
        b"# PDF tools\n\nRead [the guide](references/guide.md) and "
        b"[the API](references/api/index.md#top).\n"
    ),
    "references/guide.md": b"# Guide\r\n\nBack to [skill](../SKILL.md). See https://example.com.\n",
    "references/api/index.md": b"# API\n\n![diagram](../../assets/diagram.png)\n",
    "assets/diagram.png": bytes(range(256)) * 4,
    "scripts/run.sh": b"#!/bin/sh\nrm -rf / # never executed\n",
}


def make_zip(files, root=NAME, *, reverse_order=False):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        names = sorted(files, reverse=reverse_order)
        for path in names:
            archive.writestr(f"{root}/{path}" if root else path, files[path])
    buffer.seek(0)
    buffer.name = "package.zip"
    return buffer


@pytest.fixture
def user(make_user, workspace, grant):
    author = make_user("author")
    grant(author, Role.AUTHOR, workspace)
    grant(author, Role.MAINTAINER, workspace)
    grant(make_user("reviewer"), Role.REVIEWER, workspace)
    return author


@pytest.fixture
def client(client, user):
    client.force_login(user)
    return client


@pytest.fixture
def skill(user, workspace):
    return services.create_skill(user, workspace, NAME)


def url(name, **kwargs):
    return reverse(f"web:{name}", kwargs={"name": NAME, **kwargs})


def import_zip(client, files, **kwargs):
    return client.post(url("skill_import"), {"package": make_zip(files, **kwargs)})


def freeze(client, *, approve=True):
    response = client.post(url("skill_freeze"))
    assert response.status_code == 302, response.content.decode()
    revision = Skill.objects.get(name=NAME).revisions.order_by("-created_at", "-id").first()
    if approve:
        reviewer = get_user_model().objects.get(username="reviewer")
        services.review(reviewer, revision, Review.Decision.APPROVE)
    return revision.digest


def publish(client, digest, expected, *, view="skill_publish"):
    return client.post(url(view), {"digest": digest, "expected_current": expected or ""})


def current(skill):
    skill.refresh_from_db()
    return skill.published_revision.digest if skill.published_revision else None


def download(client, digest):
    response = client.get(url("version_package", digest=digest))
    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        return {n: archive.read(n) for n in archive.namelist() if not n.endswith("/")}


def publish_initial(client, skill):
    assert import_zip(client, FILES).status_code == 302
    digest = freeze(client)
    assert publish(client, digest, None).status_code == 302
    assert current(skill) == digest
    return digest


def test_create_skill_validates_name(client, skill, user, owner, grant):
    other = access.create_workspace(owner, "other", "Other")
    grant(user, Role.AUTHOR, other)
    bad = client.post(reverse("web:skill_create"), {"workspace": "other", "name": "Bad_Name"})
    assert bad.status_code == 400
    dup = client.post(reverse("web:skill_create"), {"workspace": "other", "name": NAME})
    assert dup.status_code == 400
    ascii_only = client.post(
        reverse("web:skill_create"), {"workspace": "other", "name": "문서-도구"}
    )
    assert ascii_only.status_code == 400
    ok = client.post(reverse("web:skill_create"), {"workspace": "other", "name": "new-skill"})
    assert ok.status_code == 302


def test_ac2_round_trip_is_byte_identical(client, skill):
    digest = publish_initial(client, skill)
    assert digest == package_digest(FILES)

    downloaded = download(client, digest)
    assert downloaded == {f"{NAME}/{p}": c for p, c in FILES.items()}

    # Unpack and re-import: same bytes, same digest, same revision row.
    unpacked = {name.removeprefix(f"{NAME}/"): content for name, content in downloaded.items()}
    assert import_zip(client, unpacked, reverse_order=True).status_code == 302
    assert freeze(client) == digest
    assert skill.revisions.count() == 1

    # The archive itself is deterministic.
    first = client.get(url("version_package", digest=digest)).content
    assert client.get(url("version_package", digest=digest)).content == first


def test_ac2_manifest_and_files(client, skill):
    digest = publish_initial(client, skill)
    body = json.loads(client.get(url("version_manifest", digest=digest)).content)
    assert body["digest"] == digest
    assert [f["path"] for f in body["files"]] == sorted(FILES, key=str.encode)
    for entry in body["files"]:
        response = client.get(url("version_file", digest=digest, path=entry["path"]))
        assert response.status_code == 200
        assert response.content == FILES[entry["path"]]
        assert len(response.content) == entry["size"]
        assert response["Cache-Control"] == "private, no-store"
        assert response["X-Content-Type-Options"] == "nosniff"
        assert "sandbox" in response["Content-Security-Policy"]
    script = client.get(url("version_file", digest=digest, path="scripts/run.sh"))
    assert script["Content-Type"] == "application/octet-stream"
    assert script["Content-Disposition"].startswith("attachment")


def test_ac3_changed_reference_gets_new_digest_and_old_stays(client, skill):
    old = publish_initial(client, skill)
    changed = {**FILES, "references/guide.md": b"# Guide v2\n\nBack to [skill](../SKILL.md).\n"}
    assert import_zip(client, changed).status_code == 302
    new = freeze(client)
    assert new != old
    assert publish(client, new, old).status_code == 302

    old_ref = client.get(url("version_file", digest=old, path="references/guide.md"))
    assert old_ref.content == FILES["references/guide.md"]
    new_ref = client.get(url("version_file", digest=new, path="references/guide.md"))
    assert new_ref.content == changed["references/guide.md"]


@pytest.mark.parametrize(
    ("files", "message"),
    [
        ({**FILES, "references/guide.md": b"See [missing](nope.md).\n"}, "missing target"),
        ({**FILES, "references/guide.md": b"See [out](../../etc/passwd).\n"}, "leaves the package"),
        ({**FILES, "SKILL.md": b"---\nname: other-name\ndescription: x\n---\n"}, "must match"),
        ({k: v for k, v in FILES.items() if k != "SKILL.md"}, "SKILL.md"),
    ],
)
def test_ac6_invalid_package_is_not_frozen(client, skill, files, message):
    published = publish_initial(client, skill)
    revisions = skill.revisions.count()
    response = import_zip(client, files)
    if response.status_code == 302:
        response = client.post(url("skill_freeze"))
    assert response.status_code == 400
    assert message in response.content.decode()
    assert skill.revisions.count() == revisions
    assert current(skill) == published
    assert client.get(url("skill_detail")).status_code == 200


def test_ac6_path_traversal_is_rejected_at_import(client, skill):
    published = publish_initial(client, skill)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(f"{NAME}/SKILL.md", FILES["SKILL.md"])
        archive.writestr(f"{NAME}/../evil.md", b"x")
    buffer.seek(0)
    buffer.name = "evil.zip"
    response = client.post(url("skill_import"), {"package": buffer})
    assert response.status_code == 400
    assert current(skill) == published
    assert set(skill.draft.files.values_list("path", flat=True)) == set(FILES)


def test_ac6_wrong_archive_root_is_rejected(client, skill):
    response = import_zip(client, FILES, root="other-skill")
    assert response.status_code == 400
    assert "does not match" in response.content.decode()


def test_ac6_stale_publish_is_a_conflict(client, skill):
    first = publish_initial(client, skill)
    import_zip(client, {**FILES, "references/api/index.md": b"# API 2\n\n"})
    second = freeze(client)
    import_zip(client, {**FILES, "references/api/index.md": b"# API 3\n\n"})
    third = freeze(client)

    # Two publishers both read `first` as current.
    assert publish(client, second, first).status_code == 302
    stale = publish(client, third, first)
    assert stale.status_code == 409
    assert current(skill) == second
    assert ReleaseEvent.objects.filter(skill=skill).count() == 2


def test_ac7_rollback_restores_catalog_download_and_manifest(client, skill):
    first = publish_initial(client, skill)
    changed = {**FILES, "references/guide.md": b"# Guide v2\n\nBack to [skill](../SKILL.md).\n"}
    import_zip(client, changed)
    second = freeze(client)
    publish(client, second, first)

    response = publish(client, first, second, view="skill_rollback")
    assert response.status_code == 302
    assert current(skill) == first

    detail = client.get(url("skill_detail")).content.decode()
    assert f"Current release</h2>\n\n<p><code>{first}</code>" in detail
    catalog = client.get(reverse("web:skill_list")).content.decode()
    assert first in catalog and second not in catalog
    downloaded = download(client, current(skill))
    assert downloaded[f"{NAME}/references/guide.md"] == FILES["references/guide.md"]

    events = list(ReleaseEvent.objects.filter(skill=skill).order_by("id"))
    assert [(e.action, e.old_digest, e.new_digest) for e in events] == [
        ("publish", "", first),
        ("publish", first, second),
        ("rollback", second, first),
    ]


def test_rollback_requires_a_previously_published_revision(client, skill):
    first = publish_initial(client, skill)
    import_zip(client, {**FILES, "references/api/index.md": b"# Never published\n\n"})
    unpublished = freeze(client)
    response = publish(client, unpublished, first, view="skill_rollback")
    assert response.status_code == 400
    assert current(skill) == first


def test_release_events_are_append_only(client, skill):
    publish_initial(client, skill)
    event = ReleaseEvent.objects.get(skill=skill)
    event.new_digest = "sha256:" + "0" * 64
    with pytest.raises(AppendOnlyError):
        event.save()
    with pytest.raises(AppendOnlyError):
        event.delete()


def test_unknown_skill_and_digest_are_404(client, skill):
    assert client.get(reverse("web:skill_detail", kwargs={"name": "nope"})).status_code == 404
    digest = "sha256:" + "0" * 64
    assert client.get(url("version_manifest", digest=digest)).status_code == 404


def test_anonymous_users_are_rejected_everywhere(skill, user):
    from django.test import Client

    authed = Client()
    authed.force_login(user)
    assert import_zip(authed, FILES).status_code == 302
    digest = freeze(authed)
    publish(authed, digest, None)

    anonymous = Client()
    # The catalog is open to everyone but lists only public skills (none here).
    catalog = anonymous.get(reverse("web:skill_list"))
    assert catalog.status_code == 200 and NAME not in catalog.content.decode()
    gets = [
        url("skill_detail"),
        url("version_manifest", digest=digest),
        url("version_package", digest=digest),
        url("version_file", digest=digest, path="SKILL.md"),
    ]
    posts = [
        url("skill_import"),
        url("skill_freeze"),
        url("skill_publish"),
        url("skill_rollback"),
        url("skill_visibility"),
    ]
    for path in gets:
        response = anonymous.get(path)
        assert response.status_code == 302 and "/accounts/login/" in response["Location"], path
    for path in posts:
        response = anonymous.post(path)
        assert response.status_code == 302 and "/accounts/login/" in response["Location"], path
    assert current(skill) == digest
