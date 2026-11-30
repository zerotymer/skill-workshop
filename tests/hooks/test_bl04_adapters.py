"""BL-04 agent adapters: local fixture tests (SPEC §10 hook contract).

The Claude Code adapter is a standalone script. These tests load it directly, check
its digest against the domain algorithm, and run it end to end: sample hook input
on stdin, an installed skill tree on disk, uvicorn serving the test database.
"""

import importlib.util
import io
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx2
import pytest
from cryptography.hazmat.primitives import serialization
from django.core.management import call_command
from django.db import connection

from workshop.access.models import Role
from workshop.domain.digest import package_digest
from workshop.hooks import observations
from workshop.hooks.models import AgentObservation
from workshop.skills import services
from workshop.skills.models import Review

ROOT = Path(__file__).resolve().parents[2]
ADAPTERS = ROOT / "adapters"
SCRIPT = ADAPTERS / "claude-code" / "workshop_skill_hook.py"
NAME = "pdf-tools"
FILES = {
    "SKILL.md": b"---\nname: pdf-tools\ndescription: Read PDFs.\n---\nSee references.\n",
    "references/guide.md": b"# Guide\r\nCRLF kept.\n",
    "references/été.md": b"accent\n",
    "scripts/run.sh": b"#!/bin/sh\necho hi\n",
}


def load_adapter():
    spec = importlib.util.spec_from_file_location("workshop_skill_hook", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def sample_input(**overrides) -> dict:
    hook = json.loads((ADAPTERS / "claude-code" / "sample-input.json").read_text())
    hook.update(overrides)
    return hook


def install(root: Path, files: dict[str, bytes]) -> Path:
    directory = root / ".claude" / "skills" / NAME
    for path, content in files.items():
        target = directory / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    return directory


# Fixture tests (no server) ---------------------------------------------------------------


def test_adapter_digest_matches_the_domain_algorithm(tmp_path):
    adapter = load_adapter()
    directory = install(tmp_path, FILES)
    assert adapter.package_digest(directory) == package_digest(FILES)


def test_adapter_event_contains_only_allowed_fields():
    adapter = load_adapter()
    hook = sample_input(agent_id="agent-1")
    event = adapter.build_event(hook, 7, 3, "sha256:" + "0" * 64)
    assert event["data"] == {
        "client": "claude-code",
        "observations": {"outcome": "success", "subagent": True, "duration_ms": 42},
    }
    text = json.dumps(event)
    for secret in ("summarize report.pdf", "Launching skill", "abc123", "toolu_01ABC123"):
        assert secret not in text  # args, output, session and tool-use IDs stay local
    assert event == {**event, "skill_id": 7, "workspace_id": 3}
    # The same tool use always maps to the same event ID; another one does not.
    assert adapter.build_event(hook, 7, 3, "x")["event_id"] == event["event_id"]
    other = adapter.build_event(sample_input(tool_use_id="toolu_other"), 7, 3, "x")
    assert other["event_id"] != event["event_id"]
    failed = adapter.build_event(
        sample_input(hook_event_name="PostToolUseFailure", error="secret stack trace"), 7, 3, "x"
    )
    assert failed["data"]["observations"]["outcome"] == "error"
    assert "secret stack trace" not in json.dumps(failed)
    # Both events pass the server's own validation.
    observations.parse(event)
    observations.parse(failed)


def test_adapter_ignores_other_tools_and_plugin_skills(tmp_path):
    adapter = load_adapter()
    install(tmp_path, FILES)
    env = {"WORKSHOP_ORIGIN": "http://127.0.0.1:9", "WORKSHOP_CLIENT_ID": "x"}
    cases = [
        sample_input(tool_name="Bash", cwd=str(tmp_path)),
        sample_input(tool_input={"skill": "plugin:pdf-tools"}, cwd=str(tmp_path)),
        sample_input(tool_input={"skill": "not-installed"}, cwd=str(tmp_path)),
        sample_input(hook_event_name="PreToolUse", cwd=str(tmp_path)),
    ]
    for hook in cases:
        assert adapter.report(hook, env) is None  # returns before any network use


def test_adapter_never_blocks_the_agent():
    result = subprocess.run(
        [sys.executable, str(SCRIPT)],
        input="not json",
        capture_output=True,
        text=True,
        env={"PATH": os.environ.get("PATH", "")},
        timeout=30,
    )
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")


def test_sample_events_are_valid():
    for client in ("claude-code", "generic"):
        sample = json.loads((ADAPTERS / client / "sample-event.json").read_text())
        assert observations.parse(sample)["data"]["client"] == client


# End to end against a local server ---------------------------------------------------------


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture
def world(make_user, workspace, grant, owner):
    people = {}
    for name, role in [
        ("author", Role.AUTHOR),
        ("reviewer", Role.REVIEWER),
        ("maintainer", Role.MAINTAINER),
    ]:
        people[name] = make_user(name)
        grant(people[name], role, workspace)
    skill = services.create_skill(people["author"], workspace, NAME)
    revisions = []
    for files in (FILES, {**FILES, "references/guide.md": b"# Guide v2\n"}):
        services.replace_draft(people["author"], skill, files)
        revision = services.freeze(people["author"], skill)
        services.review(people["reviewer"], revision, Review.Decision.APPROVE)
        current = revisions[-1].digest if revisions else None
        services.publish(people["maintainer"], skill, revision.digest, current)
        revisions.append(revision)
    out = io.StringIO()
    call_command(
        "create_service_identity",
        "claude-code-reporter",
        workspace=workspace.slug,
        role=Role.READER,
        granted_by=owner.username,
        stdout=out,
    )
    credentials = dict(line.split("=", 1) for line in out.getvalue().splitlines() if "=" in line)
    return skill, revisions, credentials


@pytest.fixture
def server(world, test_signing_key):
    port = free_port()
    origin = f"http://127.0.0.1:{port}"
    db = connection.settings_dict
    pem = test_signing_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    env = {
        **os.environ,
        "DJANGO_DEBUG": "true",
        "POSTGRES_DB": db["NAME"],
        "POSTGRES_HOST": db["HOST"] or "localhost",
        "POSTGRES_PORT": str(db["PORT"] or 5432),
        "WORKSHOP_ORIGIN": origin,
        "HOOK_INBOUND_ENABLED": "true",
        "JWT_SIGNING_KEY": pem,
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
        yield origin
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()


def run_hook(origin, credentials, project: Path, home: Path, hook: dict):
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(home),
        "WORKSHOP_ORIGIN": origin,
        "WORKSHOP_CLIENT_ID": credentials["client_id"],
        "WORKSHOP_CLIENT_SECRET": credentials["client_secret"],
        "WORKSHOP_HOOK_DEBUG": "1",
    }
    return subprocess.run(
        [sys.executable, str(SCRIPT)],
        input=json.dumps({**hook, "cwd": str(project)}),
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )


@pytest.mark.django_db(transaction=True)
def test_claude_code_invocation_appears_against_the_installed_revision(world, server, tmp_path):
    skill, (first, latest), credentials = world
    project, home = tmp_path / "project", tmp_path / "home"
    install(project, FILES)  # the agent still has the first release installed

    result = run_hook(server, credentials, project, home, sample_input())
    assert (result.returncode, result.stderr) == (0, "")
    (row,) = AgentObservation.objects.all()
    assert row.skill_id == skill.pk
    assert row.revision_id == first.pk and row.revision_id != latest.pk
    assert row.data["observations"] == {"outcome": "success", "subagent": False, "duration_ms": 42}
    assert row.source.username == "claude-code-reporter"

    # Claude Code running the same hook again is one logical event.
    again = run_hook(server, credentials, project, home, sample_input())
    assert (again.returncode, again.stderr) == (0, "")
    assert AgentObservation.objects.count() == 1

    # A tree that matches no revision is refused, and the agent is still not blocked.
    install(project, {**FILES, "local-edit.md": b"changed\n"})
    edited = run_hook(server, credentials, project, home, sample_input(tool_use_id="toolu_2"))
    assert edited.returncode == 0 and "404" in edited.stderr
    assert AgentObservation.objects.count() == 1
