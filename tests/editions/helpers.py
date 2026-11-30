"""Shared data and HTTP helpers for the M4 edition tests."""

import io
import struct
import zipfile
import zlib
from pathlib import Path

from django.test import Client
from django.urls import reverse

from workshop.editions.models import ReaderEdition
from workshop.jobs.worker import run_pending


def tiny_png() -> bytes:
    """A valid 1x1 red PNG, so browsers can actually decode the embedded image."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(kind + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)

    header = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    pixels = zlib.compress(b"\x00\xff\x00\x00")
    return (
        b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", pixels) + chunk(b"IEND", b"")
    )


NAME = "pdf-tools"
FILES = {
    "SKILL.md": (
        b"---\nname: pdf-tools\ndescription: Work with PDF files.\n---\n\n# PDF tools\n\n"
        b"Start with [setup](references/guide/setup.md) and the [API](references/api/index.md).\n"
    ),
    "references/guide/setup.md": b"# Setup\n\nSee the [API](../api/index.md#calls).\n",
    "references/api/index.md": b"# API\n\n## Calls\n\n![diagram](../../assets/diagram.png)\n",
    "assets/diagram.png": tiny_png(),
    "scripts/run.sh": b"#!/bin/sh\necho never executed\n",
}
SKILL_SUMMARY = {
    "purpose": "PDF 파일을 읽고 변환한다.",
    "when_to_use": "PDF를 다룰 때.",
    "prerequisites": "[설정](references/guide/setup.md)을 먼저 마친다.",
    "expected_output": "변환된 문서.",
}


def client_for(user) -> Client:
    client = Client()
    client.force_login(user)
    return client


def editor_url(view, revision, locale="ko"):
    return reverse(
        f"web:{view}", kwargs={"name": NAME, "digest": revision.digest, "locale": locale}
    )


def edition_url(view, digest, **kwargs):
    return reverse(f"web:{view}", kwargs={"edigest": digest, **kwargs})


def save_summary(client, revision, path, **sections):
    response = client.post(editor_url("summary_save", revision), {"path": path, **sections})
    assert response.status_code == 302, response.content.decode()


def review_summary(client, revision, path, decision="approve"):
    return client.post(editor_url("summary_review", revision), {"path": path, "decision": decision})


def build(client, revision) -> ReaderEdition:
    """Queue the build through the web, then let the background worker run it."""
    response = client.post(editor_url("edition_build", revision))
    assert response.status_code == 302, response.content.decode()
    for job in run_pending():
        assert job.status == "succeeded", job.error
    return ReaderEdition.objects.filter(revision=revision, locale="ko").order_by("-id").first()


def publish_edition(clients, edition, expected=None):
    assert (
        clients["reviewer"]
        .post(edition_url("edition_review", edition.digest), {"decision": "approve"})
        .status_code
        == 302
    )
    response = clients["maintainer"].post(
        edition_url("edition_publish", edition.digest), {"expected_current": expected or ""}
    )
    assert response.status_code == 302, response.content.decode()


def korean_edition(clients, revision, summary=SKILL_SUMMARY) -> ReaderEdition:
    save_summary(clients["author"], revision, "SKILL.md", **summary)
    assert review_summary(clients["reviewer"], revision, "SKILL.md").status_code == 302
    edition = build(clients["author"], revision)
    return edition


def unzip(content: bytes, target: Path) -> Path:
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        archive.extractall(target)
        roots = {name.split("/", 1)[0] for name in archive.namelist()}
    assert len(roots) == 1
    return target / roots.pop()
