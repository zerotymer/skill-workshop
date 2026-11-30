from django.db import models


class Workspace(models.Model):
    """A private container of skills. Roles and grants arrive in M3."""

    slug = models.SlugField(max_length=64, unique=True)
    name = models.CharField(max_length=200)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return self.slug
