from django.urls import path, register_converter

from . import access_views, views


class DigestConverter:
    regex = r"sha256:[0-9a-f]{64}"

    def to_python(self, value: str) -> str:
        return value

    def to_url(self, value: str) -> str:
        return value


register_converter(DigestConverter, "digest")

app_name = "web"
urlpatterns = [
    path("workspaces/", access_views.workspace_list, name="workspace_list"),
    path("workspaces/new", access_views.workspace_create, name="workspace_create"),
    path("workspaces/<slug:slug>/access", access_views.workspace_access, name="workspace_access"),
    path("workspaces/<slug:slug>/grants/add", access_views.grant_add, name="grant_add"),
    path("workspaces/<slug:slug>/grants/revoke", access_views.grant_revoke, name="grant_revoke"),
    path("workspaces/<slug:slug>/teams/new", access_views.team_create, name="team_create"),
    path(
        "workspaces/<slug:slug>/teams/<slug:team>/members",
        access_views.team_member,
        name="team_member",
    ),
    path("skills/", views.skill_list, name="skill_list"),
    path("skills/new", views.skill_create, name="skill_create"),
    path("skills/<str:name>", views.skill_detail, name="skill_detail"),
    path("skills/<str:name>/import", views.skill_import, name="skill_import"),
    path("skills/<str:name>/freeze", views.skill_freeze, name="skill_freeze"),
    path("skills/<str:name>/publish", views.skill_publish, name="skill_publish"),
    path("skills/<str:name>/rollback", views.skill_rollback, name="skill_rollback"),
    path("skills/<str:name>/review", views.skill_review, name="skill_review"),
    path(
        "skills/<str:name>/versions/<digest:digest>/manifest",
        views.version_manifest,
        name="version_manifest",
    ),
    path(
        "skills/<str:name>/versions/<digest:digest>/package.zip",
        views.version_package,
        name="version_package",
    ),
    path(
        "skills/<str:name>/versions/<digest:digest>/files/<path:path>",
        views.version_file,
        name="version_file",
    ),
]
