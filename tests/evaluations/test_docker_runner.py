"""BL-02 runtime evaluation in real Docker containers (SPEC §10).

Skipped without a usable Docker daemon or when the test image cannot be pulled.
Checks the isolation the runner promises, then the acceptance criterion with real
worker processes: a worker killed during an evaluation is replaced after its lease
expires, the leftover container is removed, one terminal result is recorded and no
release pointer moves.
"""

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from workshop.access.models import Role
from workshop.evaluations import runner as runners
from workshop.evaluations import services as evaluations
from workshop.jobs.models import Job
from workshop.skills import services
from workshop.skills.models import ReleaseEvent, Review

pytestmark = pytest.mark.docker

IMAGE = "busybox:1.37"
ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def docker():
    try:
        subprocess.run(["docker", "info"], capture_output=True, timeout=20, check=True)
        present = subprocess.run(
            ["docker", "image", "inspect", IMAGE], capture_output=True, timeout=20
        )
        if present.returncode != 0:
            subprocess.run(
                ["docker", "pull", "-q", IMAGE], capture_output=True, timeout=180, check=True
            )
    except OSError, subprocess.SubprocessError:
        pytest.skip(f"Docker or {IMAGE} is not available")
    return runners.DockerRunner("docker", max_output_bytes=4096)


def spec(package: Path, script: str, *, job_id=900001, timeout=20) -> runners.RunSpec:
    return runners.RunSpec(
        job_id=job_id,
        attempt=1,
        digest="sha256:" + "0" * 64,
        image=IMAGE,
        command=["sh", "-c", script],
        timeout_seconds=timeout,
        memory_mb=64,
        package_dir=package,
    )


@pytest.fixture
def package(tmp_path):
    root = tmp_path / "skill"
    root.mkdir()
    (root / "SKILL.md").write_text("---\nname: x\ndescription: x\n---\n")
    root.chmod(0o755)
    (root / "SKILL.md").chmod(0o644)
    return root


def containers(job_id) -> list[str]:
    listed = subprocess.run(
        ["docker", "ps", "-aq", "--filter", f"label={runners.LABEL}={job_id}"],
        capture_output=True,
        text=True,
    )
    return listed.stdout.split()


def test_container_is_isolated(docker, package):
    package.chmod(0o777)  # only the read-only mount, not file permissions, may stop writes
    script = (
        "id -u; ls /sys/class/net; cat /skill/SKILL.md >/dev/null && echo can-read;"
        "touch /skill/x 2>/dev/null || echo skill-read-only;"
        "touch /x 2>/dev/null || echo root-read-only;"
        "touch /tmp/x && echo tmp-writable;"
        "wget -q -T 2 -O- http://1.1.1.1 >/dev/null 2>&1 || echo no-network;"
        'awk \'$2 == "/" || $2 == "/skill" {print "mount", $2, $4}\' /proc/mounts;'
        "env | sort"
    )
    result = docker.run(spec(package, script))
    lines = result.output.splitlines()
    assert result.exit_code == 0, result.output
    assert lines[0] == "65534"
    assert lines[1] == "lo"  # only loopback
    for marker in ("can-read", "skill-read-only", "root-read-only", "tmp-writable", "no-network"):
        assert marker in lines
    mounts = {
        line.split()[1]: line.split()[2].split(",") for line in lines if line.startswith("mount ")
    }
    assert "ro" in mounts["/"] and "ro" in mounts["/skill"]
    assert not (package / "x").exists()
    env_names = {line.split("=", 1)[0] for line in lines if "=" in line}
    assert {"WORKSHOP_EVAL_JOB", "WORKSHOP_EVAL_DIGEST"} <= env_names
    for secret in ("DJANGO_SECRET_KEY", "POSTGRES_PASSWORD", "JWT_SIGNING_KEY", "DATABASE_URL"):
        assert secret not in env_names
    assert not any(name.startswith(("DJANGO", "POSTGRES", "OAUTH", "HOOK")) for name in env_names)
    assert containers(900001) == []  # --rm


def test_timeout_kills_the_container(docker, package):
    started = time.monotonic()
    result = docker.run(spec(package, "sleep 60", job_id=900002, timeout=2))
    assert result.timed_out and result.outcome == "timeout" and result.exit_code is None
    assert time.monotonic() - started < 30
    assert containers(900002) == []


def test_output_is_capped_and_result_parsed(docker, package):
    big = docker.run(spec(package, "yes | head -c 100000", job_id=900003))
    assert big.truncated and len(big.output.encode()) == 4096
    small = docker.run(spec(package, "echo hi; echo 'WORKSHOP_RESULT {\"ok\": true}'"))
    assert small.result == {"ok": True} and small.outcome == "passed"
    failed = docker.run(spec(package, "exit 4"))
    assert (failed.exit_code, failed.outcome) == (4, "failed")


def test_missing_image_is_a_runner_error(docker, package):
    missing = runners.RunSpec(**{**spec(package, "true").__dict__, "image": "workshop/none:0"})
    with pytest.raises(runners.RunnerError):
        docker.run(missing)


# Acceptance: killed worker during an evaluation ---------------------------------------------

LEASE = 2


def start_worker(worker_id: str) -> subprocess.Popen:
    from django.db import connection

    db = connection.settings_dict
    env = {
        **os.environ,
        "DJANGO_DEBUG": "true",
        "POSTGRES_DB": db["NAME"],
        "POSTGRES_HOST": db["HOST"] or "localhost",
        "POSTGRES_PORT": str(db["PORT"] or 5432),
        "EVALUATION_ENABLED": "true",
        "EVALUATION_ALLOWED_IMAGES": IMAGE,
    }
    return subprocess.Popen(
        [
            sys.executable,
            "manage.py",
            "run_worker",
            "--worker-id",
            worker_id,
            "--lease-seconds",
            str(LEASE),
            "--poll-seconds",
            "0.2",
        ],
        cwd=ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )


def wait_until(predicate, timeout: float, what: str):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.2)
    raise AssertionError(f"timed out waiting for {what}")


@pytest.mark.django_db(transaction=True)
def test_killed_worker_evaluation_is_reclaimed_with_one_result(
    docker, make_user, workspace, grant, settings
):
    settings.EVALUATION_ENABLED = True
    settings.EVALUATION_ALLOWED_IMAGES = [IMAGE]
    people = {}
    for name, role in [
        ("author", Role.AUTHOR),
        ("reviewer", Role.REVIEWER),
        ("maintainer", Role.MAINTAINER),
    ]:
        people[name] = make_user(name)
        grant(people[name], role, workspace)
    skill = services.create_skill(people["author"], workspace, "pdf-tools")
    files = {"SKILL.md": b"---\nname: pdf-tools\ndescription: P.\n---\n"}
    services.replace_draft(people["author"], skill, files)
    released = services.freeze(people["author"], skill)
    services.review(people["reviewer"], released, Review.Decision.APPROVE)
    services.publish(people["maintainer"], skill, released.digest, None)
    services.replace_draft(people["author"], skill, {**files, "x.md": b"x\n"})
    candidate = services.freeze(people["author"], skill)
    profile = evaluations.create_profile(
        people["maintainer"],
        workspace,
        "slow",
        None,
        IMAGE,
        ["sh", "-c", 'sleep 15; echo "WORKSHOP_RESULT {\\"attempt\\": \\"done\\"}"'],
        60,
        64,
    )
    events_before = ReleaseEvent.objects.count()
    evaluation = evaluations.request(people["author"], candidate, profile)
    job_id = evaluation.job_id

    def job():
        return Job.objects.get(pk=job_id)

    workers = []
    try:
        first = start_worker("eval-a")
        workers.append(first)
        wait_until(lambda: containers(job_id), 60, "the first container")
        orphan = containers(job_id)
        first.send_signal(signal.SIGKILL)
        first.wait(timeout=10)
        assert containers(job_id) == orphan  # the container outlived its worker

        second = start_worker("eval-b")
        workers.append(second)
        # The replacement removes the orphan before starting its own container, while
        # the orphan would still be sleeping.
        replacement = wait_until(
            lambda: [c for c in containers(job_id) if c not in orphan], 60, "the second container"
        )
        assert not set(orphan) & set(containers(job_id))
        assert job().attempts == 2 and job().lease_owner == "eval-b"
        wait_until(lambda: job().status == Job.Status.SUCCEEDED, 90, "the evaluation to finish")
    finally:
        for process in workers:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=10)

    finished = job()
    assert finished.attempts == 2 and finished.lease_owner == ""
    assert finished.result["outcome"] == "passed"
    assert finished.result["result"] == {"attempt": "done"}
    assert replacement and containers(job_id) == []
    skill.refresh_from_db()
    assert skill.published_revision_id == released.pk
    assert ReleaseEvent.objects.count() == events_before
