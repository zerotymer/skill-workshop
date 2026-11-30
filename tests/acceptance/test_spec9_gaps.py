"""SPEC §9 audit: acceptance-criterion parts not covered by the milestone tests.

See references/ACCEPTANCE.md for the full traceability table. These tests close the
gaps found there: re-importing the downloaded ZIP bytes as they are (2), reader
editions after a rollback (7), guessed URLs on every interface including edition
assets and CLI archives (8), and public release and withdrawal reaching editions,
CLI archives and discovery (11).
"""

import io
import zipfile

import pytest
from django.conf import settings
from django.test import Client
from django.urls import reverse

from tests.editions.helpers import (
    FILES,
    NAME,
    SKILL_SUMMARY,
    client_for,
    korean_edition,
    publish_edition,
)
from tests.oauth.test_m5 import token_for
from workshop.access import services as access
from workshop.access.models import RoleGrant
from workshop.domain.digest import package_digest
from workshop.skills import services
from workshop.skills.models import Review

pytestmark = pytest.mark.django_db

SITE_INDEX = "/.well-known/agent-skills/index.json"


def web(view, **kwargs):
    return reverse(f"web:{view}", kwargs={"name": NAME, **kwargs})


def edition(view, digest, **kwargs):
    return reverse(f"web:{view}", kwargs={"edigest": digest, **kwargs})


def api(token=None) -> Client:
    return Client(HTTP_AUTHORIZATION=f"Bearer {token}") if token else Client()


def release(people, skill, files):
    services.replace_draft(people["author"], skill, files)
    revision = services.freeze(people["author"], skill)
    services.review(people["reviewer"], revision, Review.Decision.APPROVE)
    current = skill.published_revision.digest if skill.published_revision_id else None
    services.publish(people["maintainer"], skill, revision.digest, current)
    skill.refresh_from_db()
    return revision


def web_urls(digest, edigest):
    """Every web URL that serves content of one revision and its edition."""
    return [
        web("version_manifest", digest=digest),
        web("version_package", digest=digest),
        web("version_skill_zip", digest=digest),
        web("version_file", digest=digest, path="references/guide/setup.md"),
        edition("edition_file", edigest, path="index.html"),
        edition("edition_file", edigest, path="files/assets/diagram.png"),
        edition("edition_export", edigest),
    ]


def api_urls(digest, edigest):
    return [
        reverse("api:skill_detail", kwargs={"name": NAME}),
        reverse("api:manifest", kwargs={"name": NAME, "digest": digest}),
        reverse("api:package", kwargs={"name": NAME, "digest": digest}),
        reverse("api:file", kwargs={"name": NAME, "digest": digest, "path": "SKILL.md"}),
        reverse("api:export", kwargs={"edigest": edigest}),
    ]


# Criterion 2: the downloaded ZIP itself re-imports to the same digest ------------------


def test_ac2_downloaded_zip_bytes_reimport_unchanged(published, clients, people):
    skill = published.skill
    downloaded = clients["author"].get(web("version_package", digest=published.digest)).content
    with zipfile.ZipFile(io.BytesIO(downloaded)) as archive:
        unpacked = {
            name.removeprefix(f"{NAME}/"): archive.read(name)
            for name in archive.namelist()
            if not name.endswith("/")
        }
    assert unpacked == FILES

    # Through the web upload, with the exact downloaded bytes.
    upload = io.BytesIO(downloaded)
    upload.name = f"{NAME}.zip"
    assert clients["author"].post(web("skill_import"), {"package": upload}).status_code == 302
    assert services.freeze(people["author"], skill).digest == published.digest

    # Through REST, again with the exact bytes.
    token = token_for(people["author"], cli_app_for(people), scope="skills:read drafts:write")
    response = api(token["access_token"]).put(
        reverse("api:draft", kwargs={"name": NAME}), downloaded, content_type="application/zip"
    )
    assert response.status_code == 200, response.content
    frozen = api(token["access_token"]).post(reverse("api:freeze", kwargs={"name": NAME}))
    assert frozen.json()["digest"] == published.digest == package_digest(FILES)
    assert skill.revisions.count() == 1


def cli_app_for(people):
    from oauth2_provider.models import get_application_model

    return get_application_model().objects.create(
        name="audit-cli",
        client_type="public",
        authorization_grant_type="authorization-code",
        redirect_uris="https://client.example/callback",
        skip_authorization=True,
        user=people["author"],
    )


# Criterion 7: reader editions follow the restored revision -------------------------------


def test_ac7_rollback_resolves_reader_editions_to_the_restored_revision(published, clients, people):
    skill = published.skill
    first = korean_edition(clients, published)
    publish_edition(clients, first)

    changed = {**FILES, "references/guide/setup.md": b"# Setup v2\n"}
    second_revision = release(people, skill, changed)
    second = korean_edition(clients, second_revision, {**SKILL_SUMMARY, "purpose": "두 번째."})
    publish_edition(clients, second)

    services.rollback(people["maintainer"], skill, published.digest, second_revision.digest)

    reader = clients["reader"]
    detail = reader.get(web("skill_detail")).content.decode()
    current_section = detail.split("Current release", 1)[1].split("<h2>", 1)[0]
    assert published.digest in current_section and first.digest in current_section
    assert second.digest not in current_section

    token = token_for(people["reader"], cli_app_for(people))["access_token"]
    body = api(token).get(reverse("api:skill_detail", kwargs={"name": NAME})).json()
    assert body["current_release"] == published.digest
    assert body["editions"] == [{"locale": "ko", "digest": first.digest}]

    package = reader.get(web("version_package", digest=body["current_release"])).content
    with zipfile.ZipFile(io.BytesIO(package)) as archive:
        assert (
            archive.read(f"{NAME}/references/guide/setup.md") == FILES["references/guide/setup.md"]
        )
    index = reader.get(edition("edition_file", first.digest, path="index.html")).content.decode()
    assert published.digest in index
    # The rolled-back release's edition stays addressable by digest (criterion 4).
    assert reader.get(edition("edition_file", second.digest, path="index.html")).status_code == 200


# Criterion 8: guessed URLs on every interface ---------------------------------------------


def test_ac8_guessed_urls_fail_on_every_interface(published, clients, people, make_user):
    published_edition = korean_edition(clients, published)
    publish_edition(clients, published_edition)
    outsider = make_user("outsider")
    browser = client_for(outsider)
    for url in web_urls(published.digest, published_edition.digest):
        assert browser.get(url).status_code == 404, url
    token = token_for(outsider, cli_app_for(people))["access_token"]
    for url in api_urls(published.digest, published_edition.digest):
        assert api(token).get(url).status_code == 404, url
    assert Client().get(SITE_INDEX).json()["skills"] == []


def test_ac8_reader_cannot_reach_candidate_content_or_editions(published, clients, people):
    skill = published.skill
    services.replace_draft(people["author"], skill, {**FILES, "notes.md": b"draft\n"})
    candidate = services.freeze(people["author"], skill)
    candidate_edition = korean_edition(clients, candidate)  # built, never published
    reader = clients["reader"]
    for url in web_urls(candidate.digest, candidate_edition.digest):
        assert reader.get(url).status_code == 404, url
    token = token_for(people["reader"], cli_app_for(people))["access_token"]
    for url in api_urls(candidate.digest, candidate_edition.digest)[1:]:
        assert api(token).get(url).status_code == 404, url


def test_ac8_last_grant_removal_denies_historical_links_everywhere(
    published, clients, people, owner, workspace
):
    published_edition = korean_edition(clients, published)
    publish_edition(clients, published_edition)
    reader = clients["reader"]
    token = token_for(people["reader"], cli_app_for(people))["access_token"]
    pinned_web = web_urls(published.digest, published_edition.digest)
    pinned_api = api_urls(published.digest, published_edition.digest)
    for url in pinned_web:
        assert reader.get(url).status_code == 200, url
    for url in pinned_api:
        assert api(token).get(url).status_code == 200, url

    grant = RoleGrant.objects.get(user=people["reader"], workspace=workspace)
    access.revoke_grant(owner, workspace, grant.pk)
    for url in pinned_web:
        assert reader.get(url).status_code == 404, url
    for url in pinned_api:  # the JWT has not expired; the grant is checked again
        assert api(token).get(url).status_code == 404, url


# Criterion 11: public release and withdrawal reach editions and CLI archives ---------------


def test_ac11_public_release_and_withdrawal_cover_editions_and_cli(published, clients, people):
    published_edition = korean_edition(clients, published)
    publish_edition(clients, published_edition)
    anonymous = Client()
    pinned = web_urls(published.digest, published_edition.digest)
    for url in pinned:
        response = anonymous.get(url)
        assert response.status_code == 302 and "/accounts/login/" in response["Location"], url
    assert anonymous.get(SITE_INDEX).json()["skills"] == []

    services.set_public(people["maintainer"], published, True)
    for url in pinned:
        assert anonymous.get(url).status_code == 200, url
    (entry,) = anonymous.get(SITE_INDEX).json()["skills"]
    assert (
        entry["url"]
        == f"{settings.WORKSHOP_ORIGIN}{web('version_skill_zip', digest=published.digest)}"
    )
    assert (
        anonymous.get(
            reverse("api:export", kwargs={"edigest": published_edition.digest})
        ).status_code
        == 200
    )

    services.set_public(people["maintainer"], published, False)
    for url in pinned:
        response = anonymous.get(url)
        assert response.status_code == 302 and "/accounts/login/" in response["Location"], url
    assert anonymous.get(SITE_INDEX).json()["skills"] == []
    assert (
        anonymous.get(
            reverse("api:export", kwargs={"edigest": published_edition.digest})
        ).status_code
        == 401
    )
