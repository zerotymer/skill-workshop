from django.conf import settings
from django.db import models


class Workspace(models.Model):
    """A private container of skills. Access comes only from role grants (SPEC §6)."""

    slug = models.SlugField(max_length=64, unique=True)
    name = models.CharField(max_length=200)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return self.slug


class Team(models.Model):
    """A group of users inside one workspace that can receive role grants."""

    workspace = models.ForeignKey(Workspace, on_delete=models.PROTECT, related_name="teams")
    slug = models.SlugField(max_length=64)
    name = models.CharField(max_length=200)
    members = models.ManyToManyField(settings.AUTH_USER_MODEL, related_name="teams", blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["workspace", "slug"], name="unique_team_slug"),
        ]

    def __str__(self) -> str:
        return f"{self.workspace.slug}/{self.slug}"


class ServiceIdentity(models.Model):
    """Marks a user as a non-human identity (e.g. a Git import or CI client).

    Service identities may hold content roles for importing, but never approve,
    publish or administer access, whatever their grants say (SPEC §6).
    """

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="service_identity"
    )
    description = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return self.user.get_username()
