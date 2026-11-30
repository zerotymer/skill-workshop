"""M3 integration tests: SPEC §9 acceptance criteria 8, 9 and 10, plus grant administration."""

import pytest
from django.test import Client
from django.urls import reverse

from workshop.access import services as access
from workshop.access.models import GrantEvent, Role, RoleGrant
from workshop.access.policy import Forbidden
from workshop.accounts.models import Team
from workshop.skills import services
from workshop.skills.models import Review

pytestmark = pytest.mark.django_db


def package(name: str, body: bytes = b"") -> dict[str, bytes]:
    return {"SKILL.md": b"---\nname: " + name.encode() + b"\ndescription: D.\n---\n" + body}


def client_for(user) -> Client:
    client = Client()
    client.force_login(user)
    return client


def skill_url(view, name, **kwargs):
    return reverse(f"web:{view}", kwargs={"name": name, **kwargs})


def read_urls(name, digest):
    return [
        skill_url("version_manifest", name, digest=digest),
        skill_url("version_package", name, digest=digest),
        skill_url("version_file", name, digest=digest, path="SKILL.md"),
    ]


@pytest.fixture
def team_roles(make_user, workspace, grant):
    """author (Author), reviewer (Reviewer), maintainer (Maintainer) at workspace scope."""
    users = {}
    for name, role in [
        ("author", Role.AUTHOR),
        ("reviewer", Role.REVIEWER),
        ("maintainer", Role.MAINTAINER),
    ]:
        users[name] = make_user(name)
        grant(users[name], role, workspace)
    return users


@pytest.fixture
def released(team_roles, workspace):
    """A skill with one published revision and one newer unpublished candidate."""
    author, reviewer, maintainer = (team_roles[k] for k in ("author", "reviewer", "maintainer"))
    skill = services.create_skill(author, workspace, "alpha")
    services.replace_draft(author, skill, package("alpha", b"v1"))
    v1 = services.freeze(author, skill)
    services.review(reviewer, v1, Review.Decision.APPROVE)
    services.publish(maintainer, skill, v1.digest, None)
    services.replace_draft(author, skill, package("alpha", b"v2"))
    v2 = services.freeze(author, skill)
    return skill, v1.digest, v2.digest


# Acceptance criterion 8 ------------------------------------------------------


def test_ac8_reader_sees_published_but_not_drafts_or_candidates(
    released, make_user, workspace, grant
):
    skill, published, candidate = released
    reader = make_user("reader")
    grant(reader, Role.READER, workspace)
    client = client_for(reader)

    for url in read_urls("alpha", published):
        assert client.get(url).status_code == 200, url
    for url in read_urls("alpha", candidate):
        assert client.get(url).status_code == 404, url

    detail = client.get(skill_url("skill_detail", "alpha")).content.decode()
    assert published in detail
    assert candidate not in detail
    assert "Import ZIP" not in detail and "Draft" not in detail


def test_ac8_private_skill_is_404_for_guessed_urls(released, make_user):
    skill, published, candidate = released
    outsider = client_for(make_user("outsider"))
    urls = [skill_url("skill_detail", "alpha"), *read_urls("alpha", published)]
    urls += read_urls("alpha", candidate)
    for url in urls:
        assert outsider.get(url).status_code == 404, url
    assert outsider.get(reverse("web:skill_list")).content.decode().count("alpha") == 0


def test_ac8_revoking_last_read_grant_denies_historical_links(
    released, make_user, workspace, grant, owner
):
    skill, published, _ = released
    reader = make_user("reader")
    reader_grant = grant(reader, Role.READER, workspace)
    client = client_for(reader)
    pinned = skill_url("version_package", "alpha", digest=published)
    assert client.get(pinned).status_code == 200

    access.revoke_grant(owner, workspace, reader_grant.pk)
    assert client.get(pinned).status_code == 404


# Acceptance criterion 9 ------------------------------------------------------


def test_ac9_author_who_is_reviewer_cannot_approve_own_edit(
    team_roles, make_user, workspace, grant
):
    both = make_user("both")
    grant(both, Role.AUTHOR, workspace)
    grant(both, Role.REVIEWER, workspace)
    skill = services.create_skill(both, workspace, "beta")
    services.replace_draft(both, skill, package("beta"))
    revision = services.freeze(both, skill)

    with pytest.raises(Forbidden):
        services.review(both, revision, Review.Decision.APPROVE)
    response = client_for(both).post(
        skill_url("skill_review", "beta"), {"digest": revision.digest, "decision": "approve"}
    )
    assert response.status_code == 403
    assert not revision.reviews.exists()

    # Another reviewer may approve it.
    services.review(team_roles["reviewer"], revision, Review.Decision.APPROVE)
    assert services.is_approved(revision)


def test_ac9_contributor_tracking_covers_changes_and_deletions(
    team_roles, workspace, make_user, grant
):
    author, reviewer = team_roles["author"], team_roles["reviewer"]
    editor = make_user("editor")  # Author and Reviewer
    grant(editor, Role.AUTHOR, workspace)
    grant(editor, Role.REVIEWER, workspace)
    skill = services.create_skill(author, workspace, "gamma")
    files = {**package("gamma"), "notes.txt": b"keep"}
    services.replace_draft(author, skill, files)
    services.freeze(author, skill)

    # Re-importing identical bytes is not an edit.
    services.replace_draft(editor, skill, files)
    same = services.freeze(editor, skill)
    services.review(editor, same, Review.Decision.APPROVE)

    # Deleting a file is an edit.
    services.replace_draft(editor, skill, package("gamma"))
    smaller = services.freeze(editor, skill)
    with pytest.raises(Forbidden):
        services.review(editor, smaller, Review.Decision.APPROVE)
    services.review(reviewer, smaller, Review.Decision.APPROVE)


def test_ac9_approval_of_a_cannot_publish_b(team_roles, workspace):
    author, reviewer, maintainer = (team_roles[k] for k in ("author", "reviewer", "maintainer"))
    skill = services.create_skill(author, workspace, "delta")
    services.replace_draft(author, skill, package("delta", b"A"))
    a = services.freeze(author, skill)
    services.review(reviewer, a, Review.Decision.APPROVE)
    services.replace_draft(author, skill, package("delta", b"B"))
    b = services.freeze(author, skill)

    response = client_for(maintainer).post(
        skill_url("skill_publish", "delta"), {"digest": b.digest, "expected_current": ""}
    )
    assert response.status_code == 400
    assert "no valid approval" in response.content.decode()
    skill.refresh_from_db()
    assert skill.published_revision is None

    # A later request for changes withdraws an approval.
    services.review(reviewer, a, Review.Decision.REQUEST_CHANGES)
    with pytest.raises(services.NotApproved):
        services.publish(maintainer, skill, a.digest, None)


def test_ac9_approval_by_later_contributor_is_invalid_at_publish(
    team_roles, workspace, make_user, grant
):
    author, maintainer = team_roles["author"], team_roles["maintainer"]
    sneaky = make_user("sneaky")
    grant(sneaky, Role.REVIEWER, workspace)
    grant(sneaky, Role.AUTHOR, workspace)
    skill = services.create_skill(author, workspace, "epsilon")
    original = package("epsilon", b"original")
    services.replace_draft(author, skill, original)
    revision = services.freeze(author, skill)
    services.review(sneaky, revision, Review.Decision.APPROVE)

    # The approver edits the draft and reverts it; refreezing reuses the same digest.
    services.replace_draft(sneaky, skill, package("epsilon", b"changed"))
    services.replace_draft(sneaky, skill, original)
    assert services.freeze(sneaky, skill).pk == revision.pk
    with pytest.raises(services.NotApproved):
        services.publish(maintainer, skill, revision.digest, None)


def test_ac9_import_only_identity_cannot_publish(team_roles, workspace, make_user, grant):
    author, reviewer = team_roles["author"], team_roles["reviewer"]
    skill = services.create_skill(author, workspace, "zeta")
    importer = make_user("gitea-import")
    grant(importer, Role.AUTHOR, workspace, skill=skill)

    services.replace_draft(importer, skill, package("zeta"))
    revision = services.freeze(importer, skill)
    services.review(reviewer, revision, Review.Decision.APPROVE)

    response = client_for(importer).post(
        skill_url("skill_publish", "zeta"), {"digest": revision.digest, "expected_current": ""}
    )
    assert response.status_code == 403
    with pytest.raises(Forbidden):
        services.review(importer, revision, Review.Decision.APPROVE)
    skill.refresh_from_db()
    assert skill.published_revision is None


def test_forbidden_actions_on_visible_skill_are_403(released, make_user, workspace, grant):
    reader = make_user("reader")
    grant(reader, Role.READER, workspace)
    client = client_for(reader)
    _, published, candidate = released
    assert client.post(skill_url("skill_freeze", "alpha")).status_code == 403
    assert client.post(skill_url("skill_import", "alpha")).status_code == 403
    response = client.post(
        skill_url("skill_rollback", "alpha"), {"digest": published, "expected_current": published}
    )
    assert response.status_code == 403


# Acceptance criterion 10 -----------------------------------------------------


def test_ac10_skill_scoped_grant_reveals_only_that_skill(
    released, team_roles, workspace, make_user, grant
):
    author = team_roles["author"]
    other = services.create_skill(author, workspace, "other")
    scoped = make_user("scoped")
    grant(scoped, Role.READER, workspace, skill=other)
    client = client_for(scoped)

    listing = client.get(reverse("web:skill_list")).content.decode()
    assert ">other<" in listing and ">alpha<" not in listing
    assert client.get(skill_url("skill_detail", "other")).status_code == 200
    assert client.get(skill_url("skill_detail", "alpha")).status_code == 404
    # A skill grant does not allow creating skills in the workspace.
    response = client.post(reverse("web:skill_create"), {"workspace": "team", "name": "new"})
    assert response.status_code == 403


def test_ac10_revoking_team_role_keeps_other_grants(released, workspace, make_user, grant, owner):
    _, published, _ = released
    member = make_user("member")
    team = access.create_team(owner, workspace, "readers", "Readers")
    access.add_team_member(owner, workspace, "readers", member)
    team_grant = grant(team, Role.READER, workspace)
    client = client_for(member)
    pinned = skill_url("version_manifest", "alpha", digest=published)
    assert client.get(pinned).status_code == 200

    direct = grant(member, Role.READER, workspace, skill=released[0])
    access.revoke_grant(owner, workspace, team_grant.pk)
    assert client.get(pinned).status_code == 200  # the direct skill grant still applies

    access.revoke_grant(owner, workspace, direct.pk)
    assert client.get(pinned).status_code == 404


def test_ac10_removing_team_member_removes_access(released, workspace, make_user, grant, owner):
    member = make_user("member")
    team = access.create_team(owner, workspace, "readers", "Readers")
    access.add_team_member(owner, workspace, "readers", member)
    grant(team, Role.READER, workspace)
    client = client_for(member)
    assert client.get(skill_url("skill_detail", "alpha")).status_code == 200
    access.remove_team_member(owner, workspace, "readers", member)
    assert client.get(skill_url("skill_detail", "alpha")).status_code == 404


# Administration --------------------------------------------------------------


def test_owner_alone_sees_no_content(released, owner):
    client = client_for(owner)
    assert client.get(skill_url("skill_detail", "alpha")).status_code == 404
    assert client.get(reverse("web:workspace_access", kwargs={"slug": "team"})).status_code == 200


def test_access_page_is_403_for_members_and_404_for_outsiders(released, team_roles, make_user):
    url = reverse("web:workspace_access", kwargs={"slug": "team"})
    assert client_for(team_roles["author"]).get(url).status_code == 403
    assert client_for(make_user("outsider")).get(url).status_code == 404


def test_last_owner_cannot_be_removed(workspace, owner, make_user, grant):
    only = RoleGrant.objects.get(workspace=workspace, role=Role.OWNER)
    with pytest.raises(access.LastOwnerError):
        access.revoke_grant(owner, workspace, only.pk)

    response = client_for(owner).post(
        reverse("web:grant_revoke", kwargs={"slug": "team"}), {"grant": only.pk}
    )
    assert response.status_code == 400

    second = make_user("second")
    grant(second, Role.OWNER, workspace)
    access.revoke_grant(owner, workspace, only.pk)
    assert not RoleGrant.objects.filter(pk=only.pk).exists()


def test_owner_grants_are_user_and_workspace_scoped(workspace, owner, released):
    team = Team.objects.create(workspace=workspace, slug="t", name="T")
    with pytest.raises(access.GrantError):
        access.grant_role(owner, workspace, Role.OWNER, team=team)
    with pytest.raises(access.GrantError):
        access.grant_role(owner, workspace, Role.OWNER, user=owner, skill=released[0])


def test_grant_changes_are_audited(workspace, owner, make_user, grant):
    user = make_user("someone")
    g = grant(user, Role.READER, workspace)
    access.revoke_grant(owner, workspace, g.pk)
    access.create_team(owner, workspace, "t", "T")
    access.add_team_member(owner, workspace, "t", user)
    access.remove_team_member(owner, workspace, "t", user)

    events = list(GrantEvent.objects.filter(workspace=workspace).order_by("id"))
    assert [(e.action, e.subject, e.scope, e.role, e.actor.username) for e in events] == [
        ("grant", "user:owner", "workspace", "owner", "owner"),
        ("grant", "user:someone", "workspace", "reader", "owner"),
        ("revoke", "user:someone", "workspace", "reader", "owner"),
        ("team_add", "user:someone", "team:t", "", "owner"),
        ("team_remove", "user:someone", "team:t", "", "owner"),
    ]


def test_non_owner_cannot_manage_access(workspace, team_roles):
    author = team_roles["author"]
    with pytest.raises(Forbidden):
        access.grant_role(author, workspace, Role.MAINTAINER, user=author)


def test_web_workspace_flow(make_user):
    creator = make_user("creator")
    client = client_for(creator)
    assert client.post(reverse("web:workspace_create"), {"name": "Docs Team"}).status_code == 302
    page = reverse("web:workspace_access", kwargs={"slug": "docs-team"})
    assert client.get(page).status_code == 200
    # Owner grants themselves Author through the web form, then creates a skill.
    response = client.post(
        reverse("web:grant_add", kwargs={"slug": "docs-team"}),
        {"subject": "user", "username": "creator", "role": "author", "skill": ""},
    )
    assert response.status_code == 302
    response = client.post(
        reverse("web:skill_create"), {"workspace": "docs-team", "name": "doc-skill"}
    )
    assert response.status_code == 302
    # Workspaces of others stay invisible.
    stranger = client_for(make_user("stranger"))
    assert "docs-team" not in stranger.get(reverse("web:workspace_list")).content.decode()
    assert (
        stranger.post(
            reverse("web:skill_create"), {"workspace": "docs-team", "name": "x"}
        ).status_code
        == 404
    )
