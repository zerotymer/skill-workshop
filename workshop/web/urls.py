from django.urls import path, register_converter

from . import access_views, edition_views, evaluation_views, hook_views, views


class DigestConverter:
    regex = r"sha256:[0-9a-f]{64}"

    def to_python(self, value: str) -> str:
        return value

    def to_url(self, value: str) -> str:
        return value


register_converter(DigestConverter, "digest")

app_name = "web"
urlpatterns = [
    path("healthz", views.healthz, name="healthz"),
    path("connect", views.connect, name="connect"),
    path("workspaces/", access_views.workspace_list, name="workspace_list"),
    path("workspaces/new", access_views.workspace_create, name="workspace_create"),
    path("workspaces/<slug:slug>/access", access_views.workspace_access, name="workspace_access"),
    path("workspaces/<slug:slug>/grants/add", access_views.grant_add, name="grant_add"),
    path(
        "workspaces/<slug:slug>/evaluations",
        evaluation_views.profiles,
        name="evaluation_profiles",
    ),
    path(
        "workspaces/<slug:slug>/evaluations/new",
        evaluation_views.profile_create,
        name="evaluation_profile_create",
    ),
    path(
        "workspaces/<slug:slug>/evaluations/<int:pk>/disable",
        evaluation_views.profile_disable,
        name="evaluation_profile_disable",
    ),
    path("skills/<str:name>/evaluate", evaluation_views.evaluate, name="skill_evaluate"),
    path(
        "skills/<str:name>/evaluations/<int:pk>",
        evaluation_views.evaluation_detail,
        name="evaluation_detail",
    ),
    path("hooks/compatibility", hook_views.hook_compatibility, name="hook_compatibility"),
    path("workspaces/<slug:slug>/hooks", hook_views.hooks_list, name="hooks_list"),
    path(
        "workspaces/<slug:slug>/hooks/<int:pk>/replay", hook_views.hook_replay, name="hook_replay"
    ),
    path(
        "workspaces/<slug:slug>/hooks/<int:pk>/rotate", hook_views.hook_rotate, name="hook_rotate"
    ),
    path("workspaces/<slug:slug>/hooks/new", hook_views.hook_create, name="hook_create"),
    path("workspaces/<slug:slug>/hooks/<int:pk>", hook_views.hook_detail, name="hook_detail"),
    path(
        "workspaces/<slug:slug>/hooks/<int:pk>/versions",
        hook_views.hook_version,
        name="hook_version",
    ),
    path(
        "workspaces/<slug:slug>/hooks/<int:pk>/dry-run",
        hook_views.hook_dry_run,
        name="hook_dry_run",
    ),
    path(
        "workspaces/<slug:slug>/hooks/<int:pk>/review", hook_views.hook_review, name="hook_review"
    ),
    path(
        "workspaces/<slug:slug>/hooks/<int:pk>/activate",
        hook_views.hook_activate,
        name="hook_activate",
    ),
    path(
        "workspaces/<slug:slug>/hooks/<int:pk>/disable",
        hook_views.hook_disable,
        name="hook_disable",
    ),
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
    path(
        "skills/<str:name>/.well-known/agent-skills/index.json",
        views.skill_discovery_index,
        name="skill_discovery_index",
    ),
    path("skills/<str:name>/import", views.skill_import, name="skill_import"),
    path("skills/<str:name>/freeze", views.skill_freeze, name="skill_freeze"),
    path("skills/<str:name>/publish", views.skill_publish, name="skill_publish"),
    path("skills/<str:name>/rollback", views.skill_rollback, name="skill_rollback"),
    path("skills/<str:name>/review", views.skill_review, name="skill_review"),
    path("skills/<str:name>/visibility", views.skill_visibility, name="skill_visibility"),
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
        "skills/<str:name>/versions/<digest:digest>/skill.zip",
        views.version_skill_zip,
        name="version_skill_zip",
    ),
    path(
        "skills/<str:name>/versions/<digest:digest>/files/<path:path>",
        views.version_file,
        name="version_file",
    ),
    path(
        "skills/<str:name>/versions/<digest:digest>/editions/<str:locale>",
        edition_views.editor,
        name="edition_editor",
    ),
    path(
        "skills/<str:name>/versions/<digest:digest>/editions/<str:locale>/summary",
        edition_views.summary_save,
        name="summary_save",
    ),
    path(
        "skills/<str:name>/versions/<digest:digest>/editions/<str:locale>/summary-review",
        edition_views.summary_review,
        name="summary_review",
    ),
    path(
        "skills/<str:name>/versions/<digest:digest>/editions/<str:locale>/carry-over",
        edition_views.carry_over,
        name="summary_carry_over",
    ),
    path(
        "skills/<str:name>/versions/<digest:digest>/editions/<str:locale>/build",
        edition_views.build,
        name="edition_build",
    ),
    path("editions/<digest:edigest>/review", edition_views.edition_review, name="edition_review"),
    path(
        "editions/<digest:edigest>/publish", edition_views.edition_publish, name="edition_publish"
    ),
    path(
        "editions/<digest:edigest>/export.zip", edition_views.edition_export, name="edition_export"
    ),
    path("editions/<digest:edigest>/<path:path>", edition_views.edition_file, name="edition_file"),
]
