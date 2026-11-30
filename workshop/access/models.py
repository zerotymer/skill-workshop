"""Role grants and their audit trail (SPEC §6)."""

from django.conf import settings
from django.db import models
from django.db.models import Q


class Role(models.TextChoices):
    OWNER = "owner"
    READER = "reader"
    AUTHOR = "author"
    REVIEWER = "reviewer"
    MAINTAINER = "maintainer"


CONTENT_ROLES = frozenset({Role.READER, Role.AUTHOR, Role.REVIEWER, Role.MAINTAINER})


class RoleGrant(models.Model):
    """One role for one user or team, scoped to a workspace or to one skill in it."""

    workspace = models.ForeignKey(
        "accounts.Workspace", on_delete=models.PROTECT, related_name="grants"
    )
    skill = models.ForeignKey(
        "skills.Skill", on_delete=models.PROTECT, null=True, blank=True, related_name="grants"
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="role_grants",
    )
    team = models.ForeignKey(
        "accounts.Team", on_delete=models.PROTECT, null=True, blank=True, related_name="grants"
    )
    role = models.CharField(max_length=16, choices=Role.choices)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(user__isnull=False, team__isnull=True)
                | Q(user__isnull=True, team__isnull=False),
                name="grant_has_one_subject",
            ),
            # Ownership administers a whole workspace and belongs to people, not teams.
            models.CheckConstraint(
                condition=~Q(role="owner") | Q(skill__isnull=True, user__isnull=False),
                name="owner_is_workspace_user_grant",
            ),
            models.UniqueConstraint(
                fields=["workspace", "skill", "user", "team", "role"],
                nulls_distinct=False,
                name="unique_role_grant",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.subject_label} {self.role} @ {self.workspace.slug} {self.scope_label}"

    @property
    def subject_label(self) -> str:
        return f"user:{self.user.get_username()}" if self.user_id else f"team:{self.team.slug}"

    @property
    def scope_label(self) -> str:
        return f"skill:{self.skill.name}" if self.skill_id else "workspace"


class AppendOnlyError(RuntimeError):
    pass


class GrantEvent(models.Model):
    """Append-only record of grant and team-membership changes (SPEC §6)."""

    class Action(models.TextChoices):
        GRANT = "grant"
        REVOKE = "revoke"
        TEAM_ADD = "team_add"
        TEAM_REMOVE = "team_remove"

    workspace = models.ForeignKey(
        "accounts.Workspace", on_delete=models.PROTECT, related_name="grant_events"
    )
    action = models.CharField(max_length=16, choices=Action.choices)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    subject = models.CharField(max_length=200)  # "user:<name>" or "team:<slug>"
    scope = models.CharField(max_length=200)  # "workspace", "skill:<name>" or "team:<slug>"
    role = models.CharField(max_length=16, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"{self.action} {self.subject} {self.role} {self.scope}"

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise AppendOnlyError("grant events cannot be modified")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise AppendOnlyError("grant events cannot be deleted")
