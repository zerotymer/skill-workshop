"""BL-05 end to end with the real `skills` CLI (SPEC §10).

Runs the app under uvicorn against the test database and drives the pinned CLI
version through `npx`. Skipped when `npx` is missing; needs the npm registry the
first time to fetch the CLI. Telemetry is always disabled, and HOME points at a
temporary directory so nothing is installed into the developer's own agents.
"""

import hashlib
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx2
import pytest
from django.db import connection

from workshop.access.models import Role
from workshop.domain.archive import write_zip
from workshop.skills import services
from workshop.skills.models import Blob, PackageArchive, Review

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.cli]

CLI = "skills@1.9.1"
ROOT = Path(__file__).resolve().parents[2]
NAME = "pdf-tools"
FILES = {
    "SKILL.md": b"---\nname: pdf-tools\ndescription: Read and convert PDFs.\n---\n"
    b"Start with [the guide](references/guide.md).\n",
    "references/guide.md": b"# Guide\r\nCRLF and all.\n",
    "references/api/index.md": b"# API\n",
    "scripts/run.sh": b"#!/bin/sh\necho hi\n",
}


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture
def public_skill(make_user, workspace, grant):
    author, reviewer, maintainer = make_user("a"), make_user("r"), make_user("m")
    grant(author, Role.AUTHOR, workspace)
    grant(reviewer, Role.REVIEWER, workspace)
    grant(maintainer, Role.MAINTAINER, workspace)
    skill = services.create_skill(author, workspace, NAME)
    services.replace_draft(author, skill, FILES)
    revision = services.freeze(author, skill)
    services.review(reviewer, revision, Review.Decision.APPROVE)
    services.publish(maintainer, skill, revision.digest, None)
    services.set_public(maintainer, revision, True)

    private = services.create_skill(author, workspace, "private-notes")
    services.replace_draft(
        author, private, {"SKILL.md": b"---\nname: private-notes\ndescription: x\n---\n"}
    )
    hidden = services.freeze(author, private)
    services.review(reviewer, hidden, Review.Decision.APPROVE)
    services.publish(maintainer, private, hidden.digest, None)
    return revision


@pytest.fixture
def server(public_skill):
    npx = shutil.which("npx")
    if npx is None:
        pytest.skip("npx is not installed")
    port = free_port()
    origin = f"http://127.0.0.1:{port}"
    db = connection.settings_dict
    env = {
        **os.environ,
        "DJANGO_DEBUG": "true",
        "POSTGRES_DB": db["NAME"],
        "POSTGRES_HOST": db["HOST"] or "localhost",
        "POSTGRES_PORT": str(db["PORT"] or 5432),
        "WORKSHOP_ORIGIN": origin,
    }
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "--no-proxy-headers",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
            "workshop.config.asgi:application",
        ],
        cwd=ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    try:
        deadline = time.monotonic() + 30
        while True:
            try:
                httpx2.get(f"{origin}/healthz", timeout=2)
                break
            except httpx2.HTTPError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.2)
        yield origin, npx
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()


def skills_cli(npx: str, home: Path, *args: str) -> subprocess.CompletedProcess:
    home.mkdir(parents=True, exist_ok=True)
    env = {
        **os.environ,
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_STATE_HOME": str(home / ".state"),
        "DISABLE_TELEMETRY": "1",
        "DO_NOT_TRACK": "1",
        "CI": "1",
        "NO_COLOR": "1",
    }
    return subprocess.run(
        [npx, "-y", CLI, *args], cwd=home, env=env, capture_output=True, text=True, timeout=240
    )


def installed_tree(home: Path) -> dict[str, bytes]:
    (skill_md,) = [p for p in home.rglob("SKILL.md") if p.parent.name == NAME]
    root = skill_md.parent
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def test_npx_skills_lists_and_installs_public_skills(server, tmp_path):
    origin, npx = server

    listing = skills_cli(npx, tmp_path / "list", "add", origin, "--list")
    assert listing.returncode == 0, listing.stdout + listing.stderr
    assert NAME in listing.stdout
    assert "private-notes" not in listing.stdout

    home = tmp_path / "install"
    result = skills_cli(
        npx, home, "add", f"{origin}/skills/{NAME}", "-y", "--copy", "-a", "claude-code"
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert installed_tree(home) == FILES  # byte for byte, CRLF included

    private = skills_cli(npx, tmp_path / "private", "add", f"{origin}/skills/private-notes", "-y")
    assert private.returncode != 0


def test_npx_skills_refuses_a_changed_archive(server, public_skill, tmp_path):
    origin, npx = server
    archive = services.package_archive(public_skill, PackageArchive.Layout.FLAT)
    # A valid archive with different content, stored under the published digest.
    tampered = write_zip(None, {**FILES, "references/guide.md": b"# Tampered\n"})
    Blob.objects.filter(pk=archive.pk).update(content=tampered)
    stored = PackageArchive.objects.get(revision=public_skill, layout="flat")
    assert stored.blob_id == archive.pk
    assert hashlib.sha256(tampered).hexdigest() != archive.pk

    result = skills_cli(
        npx,
        tmp_path / "tampered",
        "add",
        f"{origin}/skills/{NAME}",
        "-y",
        "--copy",
        "-a",
        "claude-code",
    )
    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert "digest" in output.lower(), output
    installed = [p for p in (tmp_path / "tampered").rglob("SKILL.md") if p.parent.name == NAME]
    assert installed == []
