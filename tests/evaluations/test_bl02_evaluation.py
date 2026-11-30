"""BL-02 runtime evaluation: profiles, requests, worker re-checks (SPEC §10).

A fake runner stands in for Docker here; tests/evaluations/test_docker_runner.py
runs real containers.
"""

import io
import stat

import pytest
from django.conf import settings
from django.core.management import call_command
from django.test import Client
from django.urls import reverse

from workshop.access import services as access
from workshop.access.models import Role, RoleGrant
from workshop.access.policy import Forbidden
from workshop.evaluations import runner as runners
from workshop.evaluations import services as evaluations
from workshop.evaluations.models import Evaluation, ProfileAuditEvent
from workshop.jobs.models import Job
from workshop.jobs.worker import run_pending
from workshop.skills import services
from workshop.skills.models import ReleaseEvent, Review

pytestmark = pytest.mark.django_db

IMAGE = "busybox:1.37"
NAME = "pdf-tools"
FILES = {
    "SKILL.md": b"---\nname: pdf-tools\ndescription: P.\n---\n",
    "scripts/test.sh": b"#!/bin/sh\necho ok\n",
}


class FakeRunner:
    def __init__(self, exit_code=0, output="ok\n"):
        self.exit_code, self.output = exit_code, output
        self.specs, self.trees = [], []

    def run(self, spec):
        self.specs.append(spec)
        tree = {}
        for path in sorted(spec.package_dir.rglob("*")):
            mode = path.stat().st_mode
            if path.is_file():
                tree[path.relative_to(spec.package_dir).as_posix()] = (
                    path.read_bytes(),
                    bool(mode & stat.S_IROTH),
                )
        self.trees.append(tree)
        return runners.RunResult(
            exit_code=self.exit_code,
            output=self.output,
            result=runners.parse_result(self.output),
        )


@pytest.fixture(autouse=True)
def enabled(settings):  # noqa: F811 - the pytest-django fixture
    settings.EVALUATION_ENABLED = True
    settings.EVALUATION_ALLOWED_IMAGES = [IMAGE]


@pytest.fixture
def fake():
    runner = FakeRunner()
    runners.set_runner(runner)
    yield runner
    runners.set_runner(None)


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


@pytest.fixture
def skill(people, workspace):
    skill = services.create_skill(people["author"], workspace, NAME)
    services.replace_draft(people["author"], skill, FILES)
    revision = services.freeze(people["author"], skill)
    services.review(people["reviewer"], revision, Review.Decision.APPROVE)
    services.publish(people["maintainer"], skill, revision.digest, None)
    skill.refresh_from_db()
    return skill


@pytest.fixture
def candidate(people, skill):
    services.replace_draft(people["author"], skill, {**FILES, "notes.md": b"new\n"})
    return services.freeze(people["author"], skill)


@pytest.fixture
def profile(people, workspace):
    return evaluations.create_profile(
        people["maintainer"], workspace, "smoke", None, IMAGE, "sh scripts/test.sh", 30, 128
    )


# Profiles -------------------------------------------------------------------------------


def test_only_maintainers_create_profiles_with_approved_images(people, workspace, profile):
    assert profile.command == ["sh", "scripts/test.sh"]
    assert (profile.timeout_seconds, profile.memory_mb) == (30, 128)
    for name in ("author", "reviewer", "reader"):
        with pytest.raises(Forbidden):
            evaluations.create_profile(people[name], workspace, "x", None, IMAGE, "true", 5, 64)
    with pytest.raises(evaluations.EvaluationInvalid) as exc:
        evaluations.create_profile(
            people["maintainer"], workspace, "x", None, "alpine:latest", "", 0, 1
        )
    message = " ".join(exc.value.errors)
    for text in ("not approved", "command", "timeout_seconds", "memory_mb"):
        assert text in message
    audit = ProfileAuditEvent.objects.get(profile=profile)
    assert (audit.action, audit.actor) == ("create", people["maintainer"])


def test_skill_scoped_profiles_apply_to_their_skill_only(people, workspace, skill, profile):
    other = services.create_skill(people["author"], workspace, "other-skill")
    scoped = evaluations.create_profile(
        people["maintainer"], workspace, "pdf only", skill, IMAGE, "true", 5, 64
    )
    assert set(evaluations.profiles_for(skill)) == {profile, scoped}
    assert set(evaluations.profiles_for(other)) == {profile}
    services.replace_draft(
        people["author"], other, {"SKILL.md": b"---\nname: other-skill\ndescription: x\n---\n"}
    )
    revision = services.freeze(people["author"], other)
    with pytest.raises(evaluations.EvaluationInvalid):
        evaluations.request(people["author"], revision, scoped)


# Requests and the worker ------------------------------------------------------------------


def test_evaluation_runs_the_pinned_candidate_and_records_one_result(
    people, skill, candidate, profile, fake
):
    published = skill.published_revision.digest
    events_before = ReleaseEvent.objects.count()
    fake.output = 'ok\nWORKSHOP_RESULT {"score": 1}\n'
    evaluation = evaluations.request(people["author"], candidate, profile)
    assert evaluations.status(evaluation) == "queued"
    run_pending()

    (spec,) = fake.specs
    assert (spec.digest, spec.image, spec.command) == (
        candidate.digest,
        IMAGE,
        ["sh", "scripts/test.sh"],
    )
    assert (spec.timeout_seconds, spec.memory_mb) == (30, 128)
    (tree,) = fake.trees
    assert {path: content for path, (content, _) in tree.items()} == {
        **FILES,
        "notes.md": b"new\n",
    }
    assert all(readable for _, readable in tree.values())  # for the unprivileged user
    assert not spec.package_dir.exists()  # disposable

    evaluation.refresh_from_db()
    job = evaluation.job
    assert job.status == Job.Status.SUCCEEDED and job.attempts == 1
    assert job.result["outcome"] == "passed" and job.result["result"] == {"score": 1}
    assert evaluations.status(evaluation) == "passed"
    # Evaluation never moves a release.
    skill.refresh_from_db()
    assert skill.published_revision.digest == published
    assert ReleaseEvent.objects.count() == events_before


def test_failing_command_is_a_failed_evaluation(people, candidate, profile, fake):
    fake.exit_code, fake.output = 3, "boom\n"
    evaluation = evaluations.request(people["reviewer"], candidate, profile)
    run_pending()
    evaluation.refresh_from_db()
    assert evaluations.status(evaluation) == "failed"
    assert evaluation.job.result["exit_code"] == 3


def test_identical_active_request_is_reused(people, candidate, profile, fake):
    first = evaluations.request(people["author"], candidate, profile)
    again = evaluations.request(people["maintainer"], candidate, profile)
    assert first == again and Evaluation.objects.count() == 1
    run_pending()
    later = evaluations.request(people["author"], candidate, profile)  # finished: runs anew
    assert later != first and Evaluation.objects.count() == 2


def test_who_may_request(people, candidate, profile, settings):
    for name in ("author", "reviewer", "maintainer"):
        evaluations.request(people[name], candidate, profile)
    with pytest.raises(Forbidden):
        evaluations.request(people["reader"], candidate, profile)
    settings.EVALUATION_ENABLED = False
    with pytest.raises(evaluations.EvaluationsDisabled):
        evaluations.request(people["author"], candidate, profile)


@pytest.mark.parametrize("change", ["disable", "image", "requester", "feature"])
def test_worker_rechecks_before_running(
    people, owner, workspace, candidate, profile, fake, settings, change
):
    evaluation = evaluations.request(people["author"], candidate, profile)
    if change == "disable":
        evaluations.disable_profile(people["maintainer"], profile)
    elif change == "image":
        settings.EVALUATION_ALLOWED_IMAGES = []
    elif change == "requester":
        for grant in RoleGrant.objects.filter(user=people["author"]):
            access.revoke_grant(owner, workspace, grant.pk)
    else:
        settings.EVALUATION_ENABLED = False
    run_pending()
    evaluation.refresh_from_db()
    assert evaluation.job.status == Job.Status.FAILED and evaluation.job.attempts == 1
    assert evaluations.status(evaluation) == "error"
    assert fake.specs == []  # nothing ran


def test_docker_command_isolates_the_container(tmp_path):
    spec = runners.RunSpec(
        job_id=7,
        attempt=2,
        digest="sha256:" + "0" * 64,
        image=IMAGE,
        command=["sh", "-c", "echo hi"],
        timeout_seconds=5,
        memory_mb=128,
        package_dir=tmp_path,
    )
    command = runners.DockerRunner("docker").command(spec)
    joined = " ".join(command)
    for flag in (
        "--rm",
        "--network none",
        "--read-only",
        "--cap-drop ALL",
        "--security-opt no-new-privileges",
        "--user 65534:65534",
        "--memory 128m",
        "--memory-swap 128m",
        "--pids-limit 128",
        "--pull never",
        f"type=bind,source={tmp_path},target=/skill,readonly",
        "--label workshop.evaluation.job=7",
        "--name workshop-eval-7-2",
    ):
        assert flag in joined
    assert command[command.index("--entrypoint") + 1] == "sh"
    assert command[-3:] == [IMAGE, "-c", "echo hi"]
    env_values = [command[i + 1] for i, part in enumerate(command) if part == "--env"]
    assert sorted(v.split("=", 1)[0] for v in env_values) == [
        "WORKSHOP_EVAL_DIGEST",
        "WORKSHOP_EVAL_JOB",
    ]


def test_result_line_parsing():
    assert runners.parse_result('x\nWORKSHOP_RESULT {"a": 1}\n') == {"a": 1}
    assert runners.parse_result('WORKSHOP_RESULT {"a": 1}\nmore\n') is None
    assert runners.parse_result("WORKSHOP_RESULT [1]") is None
    assert runners.parse_result("WORKSHOP_RESULT {bad") is None


# Visibility, web and REST ------------------------------------------------------------------


def browser(user) -> Client:
    client = Client()
    client.force_login(user)
    return client


def test_evaluations_are_hidden_from_readers(people, candidate, profile, fake, skill):
    evaluation = evaluations.request(people["author"], candidate, profile)
    run_pending()
    detail = reverse("web:evaluation_detail", kwargs={"name": NAME, "pk": evaluation.pk})
    page = browser(people["reviewer"]).get(detail)
    assert page.status_code == 200 and "passed" in page.content.decode()
    assert browser(people["reader"]).get(detail).status_code == 404
    skill_page = browser(people["reader"]).get(reverse("web:skill_detail", kwargs={"name": NAME}))
    assert "Evaluations" not in skill_page.content.decode()


def test_web_flow(people, workspace, skill, candidate, fake):
    maintainer = browser(people["maintainer"])
    profiles_url = reverse("web:evaluation_profiles", kwargs={"slug": workspace.slug})
    response = maintainer.post(
        reverse("web:evaluation_profile_create", kwargs={"slug": workspace.slug}),
        {"name": "smoke", "skill": "", "image": IMAGE, "command": "sh scripts/test.sh"},
    )
    assert response.status_code == 302
    profile = skill.workspace.evaluation_profiles.get()
    assert (
        browser(people["author"])
        .post(
            reverse("web:evaluation_profile_create", kwargs={"slug": workspace.slug}),
            {"name": "x", "skill": "", "image": IMAGE, "command": "true"},
        )
        .status_code
        == 403
    )
    assert "smoke" in maintainer.get(profiles_url).content.decode()

    author = browser(people["author"])
    page = author.get(reverse("web:skill_detail", kwargs={"name": NAME})).content.decode()
    assert "Evaluate" in page
    response = author.post(
        reverse("web:skill_evaluate", kwargs={"name": NAME}),
        {"digest": candidate.digest, "profile": profile.pk},
    )
    assert response.status_code == 302
    run_pending()
    page = author.get(reverse("web:skill_detail", kwargs={"name": NAME})).content.decode()
    assert "passed" in page
    reader = browser(people["reader"])
    assert (
        reader.post(
            reverse("web:skill_evaluate", kwargs={"name": NAME}),
            {"digest": skill.published_revision.digest, "profile": profile.pk},
        ).status_code
        == 403
    )


def service_credentials(owner, workspace) -> dict:
    out = io.StringIO()
    call_command(
        "create_service_identity",
        "ci",
        workspace=workspace.slug,
        granted_by=owner.username,
        stdout=out,
    )
    return dict(line.split("=", 1) for line in out.getvalue().splitlines() if "=" in line)


def token(credentials, scope) -> Client:
    response = Client().post(
        "/o/token/",
        {
            "grant_type": "client_credentials",
            "client_id": credentials["client_id"],
            "client_secret": credentials["client_secret"],
            "scope": scope,
            "resource": settings.API_RESOURCE,
        },
    )
    assert response.status_code == 200, response.content
    return Client(HTTP_AUTHORIZATION=f"Bearer {response.json()['access_token']}")


def test_rest_service_identity_requests_and_reads(owner, workspace, candidate, profile, fake):
    url = reverse("api:evaluations", kwargs={"name": NAME, "digest": candidate.digest})
    credentials = service_credentials(owner, workspace)  # an Author service identity
    refused = token(credentials, "skills:read").post(
        url, {"profile": profile.pk}, content_type="application/json"
    )
    assert refused.status_code == 403
    assert 'error="insufficient_scope"' in refused["WWW-Authenticate"]

    api = token(credentials, "skills:read evaluations:run")
    response = api.post(url, {"profile": profile.pk}, content_type="application/json")
    assert response.status_code == 202, response.content
    assert response.json()["status"] == "queued"
    assert api.post(url, {"profile": 999}, content_type="application/json").status_code == 400
    run_pending()
    (row,) = api.get(url).json()["evaluations"]
    assert row["status"] == "passed" and row["result"]["exit_code"] == 0
