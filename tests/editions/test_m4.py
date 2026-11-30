"""M4 integration tests: SPEC §9 acceptance criteria 1, 4 and 5, plus review and visibility."""

import json
from html.parser import HTMLParser
from urllib.parse import unquote, urlsplit

import pytest
from django.urls import reverse

from workshop.access.models import Role
from workshop.editions import services as editions
from workshop.editions.models import CurrentEdition, ReaderEdition
from workshop.skills import services

from .helpers import (
    FILES,
    NAME,
    SKILL_SUMMARY,
    build,
    client_for,
    edition_url,
    editor_url,
    korean_edition,
    publish_edition,
    review_summary,
    save_summary,
    unzip,
)

pytestmark = pytest.mark.django_db


# Acceptance criterion 1 ------------------------------------------------------


def test_ac1_publish_summarize_and_download_both_exports(published, clients):
    edition = korean_edition(clients, published)
    publish_edition(clients, edition)

    reader = clients["reader"]
    detail = reader.get(reverse("web:skill_detail", kwargs={"name": NAME})).content.decode()
    assert edition.digest in detail

    package = reader.get(
        reverse("web:version_package", kwargs={"name": NAME, "digest": published.digest})
    )
    assert package.status_code == 200 and package["Content-Type"] == "application/zip"
    export = reader.get(edition_url("edition_export", edition.digest))
    assert export.status_code == 200 and export["Content-Type"] == "application/zip"
    assert edition.digest.removeprefix("sha256:")[:12] in export["Content-Disposition"]

    index = reader.get(edition_url("edition_file", edition.digest, path="index.html"))
    assert index.status_code == 200
    body = index.content.decode()
    assert "PDF 파일을 읽고 변환한다." in body
    assert published.digest in body
    assert "script-src" not in index["Content-Security-Policy"]
    assert "default-src 'none'" in index["Content-Security-Policy"]
    assert index["Cache-Control"] == "private, no-store"


# Acceptance criterion 4 ------------------------------------------------------


def test_ac4_correcting_a_summary_changes_only_the_edition(published, clients):
    first = korean_edition(clients, published)
    publish_edition(clients, first)

    corrected = {**SKILL_SUMMARY, "purpose": "PDF 파일을 읽고, 변환하고, 검사한다."}
    second = korean_edition(clients, published, corrected)
    assert second.digest != first.digest
    assert second.revision_id == first.revision_id  # agent package digest unchanged
    publish_edition(clients, second, expected=first.digest)

    reader = clients["reader"]
    for digest, text in [(first.digest, "읽고 변환한다"), (second.digest, "검사한다")]:
        response = reader.get(edition_url("edition_file", digest, path="index.html"))
        assert response.status_code == 200
        assert text in response.content.decode()
        assert reader.get(edition_url("edition_export", digest)).status_code == 200
    assert CurrentEdition.objects.get(revision=published, locale="ko").edition == second


def test_same_input_reuses_the_edition(published, clients):
    first = korean_edition(clients, published)
    again = build(clients["author"], published)
    assert again.pk == first.pk
    assert ReaderEdition.objects.filter(revision=published).count() == 1


# Acceptance criterion 5 ------------------------------------------------------


class _Refs(HTMLParser):
    def __init__(self):
        super().__init__()
        self.refs, self.tags = [], set()

    def handle_starttag(self, tag, attrs):
        self.tags.add(tag)
        for name, value in attrs:
            if name in {"href", "src"} and value:
                self.refs.append((tag, value))


def test_ac5_export_works_offline_from_disk(published, clients, tmp_path):
    reference_summary = {"summary": "설치 절차를 설명한다. [API](../api/index.md)"}
    save_summary(clients["author"], published, "references/guide/setup.md", **reference_summary)
    review_summary(clients["reviewer"], published, "references/guide/setup.md")
    edition = korean_edition(clients, published)
    publish_edition(clients, edition)

    export = clients["reader"].get(edition_url("edition_export", edition.digest)).content
    root = unzip(export, tmp_path)

    expected_pages = {
        "pages/SKILL.md.html",
        "pages/references/guide/setup.md.html",
        "pages/references/api/index.md.html",
    }
    reached: set[str] = set()
    for html_file in root.rglob("*.html"):
        parser = _Refs()
        parser.feed(html_file.read_text("utf-8"))
        assert not parser.tags & {"script", "iframe", "object", "embed", "base"}, html_file
        for tag, value in parser.refs:
            parts = urlsplit(value)
            if parts.scheme or parts.netloc:
                assert tag == "a" and parts.scheme in {"http", "https", "mailto"}, value
                continue
            if not parts.path:
                continue
            target = (html_file.parent / unquote(parts.path)).resolve()
            assert target.is_file(), f"{html_file.relative_to(root)} → {value}"
            assert root.resolve() in target.parents
            reached.add(target.relative_to(root.resolve()).as_posix())

    index_refs = _Refs()
    index_refs.feed((root / "index.html").read_text("utf-8"))
    linked = {unquote(v) for _, v in index_refs.refs}
    assert expected_pages <= linked
    for path in FILES:
        assert f"files/{path}" in linked
        assert (root / "files" / path).read_bytes() == FILES[path]
    assert "style.css" in reached
    assert "files/assets/diagram.png" in reached  # the image embedded in the API page

    index = (root / "index.html").read_text("utf-8")
    assert "PDF 파일을 읽고 변환한다." in index
    setup = (root / "pages/references/guide/setup.md.html").read_text("utf-8")
    assert "설치 절차를 설명한다." in setup
    api = (root / "pages/references/api/index.md.html").read_text("utf-8")
    assert "한국어 요약이 없습니다" in api  # untranslated: original with a language label

    metadata = json.loads((root / "edition.json").read_text("utf-8"))
    assert metadata["package_digest"] == published.digest
    assert metadata["locale"] == "ko"
    assert {s["path"] for s in metadata["summaries"]} == {"SKILL.md", "references/guide/setup.md"}
    assert all(s["review_state"] == "approved" for s in metadata["summaries"])
    # The edition digest identifies the tree from outside; it is never inside it.
    hex_digest = edition.digest.removeprefix("sha256:").encode()
    for extracted in root.rglob("*"):
        if extracted.is_file():
            assert hex_digest not in extracted.read_bytes(), extracted


# Review and visibility -------------------------------------------------------


def test_unapproved_summary_is_left_out(published, clients):
    save_summary(clients["author"], published, "SKILL.md", purpose="초안")
    edition = build(clients["author"], published)
    tree = editions.edition_tree(edition)
    metadata = json.loads(tree["edition.json"])
    assert metadata["summaries"] == []
    assert "초안" not in tree["index.html"].decode()


def test_editing_after_approval_needs_new_review(published, clients):
    korean_edition(clients, published)
    save_summary(clients["author"], published, "SKILL.md", **{**SKILL_SUMMARY, "purpose": "바뀜"})
    edition = build(clients["author"], published)
    assert "바뀜" not in editions.edition_tree(edition)["index.html"].decode()


def test_writer_cannot_approve_own_summary_or_edition(published, clients, people, workspace, grant):
    grant(people["author"], Role.REVIEWER, workspace)
    save_summary(clients["author"], published, "SKILL.md", **SKILL_SUMMARY)
    assert review_summary(clients["author"], published, "SKILL.md").status_code == 403

    review_summary(clients["reviewer"], published, "SKILL.md")
    edition = build(clients["author"], published)
    response = clients["author"].post(
        edition_url("edition_review", edition.digest), {"decision": "approve"}
    )
    assert response.status_code == 403


def test_unapproved_edition_cannot_be_published(published, clients):
    edition = korean_edition(clients, published)
    response = clients["maintainer"].post(
        edition_url("edition_publish", edition.digest), {"expected_current": ""}
    )
    assert response.status_code == 400
    assert not CurrentEdition.objects.filter(revision=published).exists()


def test_stale_edition_publish_is_a_conflict(published, clients):
    first = korean_edition(clients, published)
    publish_edition(clients, first)
    second = korean_edition(clients, published, {**SKILL_SUMMARY, "purpose": "둘째"})
    clients["reviewer"].post(edition_url("edition_review", second.digest), {"decision": "approve"})
    response = clients["maintainer"].post(
        edition_url("edition_publish", second.digest), {"expected_current": ""}
    )
    assert response.status_code == 409
    assert CurrentEdition.objects.get(revision=published).edition == first


def test_reader_cannot_see_unpublished_edition(published, clients, make_user):
    edition = korean_edition(clients, published)
    reader = clients["reader"]
    for url in [
        edition_url("edition_file", edition.digest, path="index.html"),
        edition_url("edition_file", edition.digest, path="edition.json"),
        edition_url("edition_file", edition.digest, path="files/SKILL.md"),
        edition_url("edition_export", edition.digest),
        editor_url("edition_editor", published),
    ]:
        assert reader.get(url).status_code in {403, 404}, url
    assert reader.get(edition_url("edition_export", edition.digest)).status_code == 404
    outsider = client_for(make_user("outsider"))
    publish_edition(clients, edition)
    assert outsider.get(edition_url("edition_export", edition.digest)).status_code == 404
    assert reader.get(edition_url("edition_export", edition.digest)).status_code == 200


def test_reader_actions_are_forbidden(published, clients):
    reader = clients["reader"]
    response = reader.post(
        editor_url("summary_save", published), {"path": "SKILL.md", "purpose": "x"}
    )
    assert response.status_code == 403
    assert reader.post(editor_url("edition_build", published)).status_code == 403


def test_carried_over_summaries_need_review_again(published, clients, people):
    korean_edition(clients, published)
    author = people["author"]
    skill = published.skill
    services.replace_draft(author, skill, {**FILES, "references/api/index.md": b"# API v2\n"})
    newer = services.freeze(author, skill)

    response = clients["author"].post(
        editor_url("summary_carry_over", newer), {"source": published.digest}
    )
    assert response.status_code == 302
    carried = newer.summaries.get(locale="ko", path="SKILL.md")
    assert carried.sections == {k: v.strip() for k, v in SKILL_SUMMARY.items()}
    assert editions.approved_summary_review(carried) is None

    edition = build(clients["author"], newer)
    assert json.loads(editions.edition_tree(edition)["edition.json"])["summaries"] == []
    assert review_summary(clients["reviewer"], newer, "SKILL.md").status_code == 302
    rebuilt = build(clients["author"], newer)
    assert rebuilt.digest != edition.digest


def test_downloads_inside_edition_are_attachments(published, clients):
    edition = korean_edition(clients, published)
    publish_edition(clients, edition)
    response = clients["reader"].get(
        edition_url("edition_file", edition.digest, path="files/scripts/run.sh")
    )
    assert response["Content-Disposition"].startswith("attachment")
    assert "sandbox" in response["Content-Security-Policy"]
    image = clients["reader"].get(
        edition_url("edition_file", edition.digest, path="files/assets/diagram.png")
    )
    assert image["Content-Type"] == "image/png"


def test_editor_page_renders_for_candidate_viewers(published, clients):
    page = clients["author"].get(editor_url("edition_editor", published))
    assert page.status_code == 200
    assert "Build edition" in page.content.decode()
    assert clients["author"].get(editor_url("edition_editor", published, "fr")).status_code == 404
