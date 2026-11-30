from django.urls import path

from workshop.web.urls import DigestConverter  # noqa: F401  registers the "digest" converter

from . import views

app_name = "api"
urlpatterns = [
    path("skills", views.SkillList.as_view(), name="skill_list"),
    path("skills/<str:name>", views.SkillDetail.as_view(), name="skill_detail"),
    path("skills/<str:name>/draft", views.Draft.as_view(), name="draft"),
    path("skills/<str:name>/freeze", views.Freeze.as_view(), name="freeze"),
    path("skills/<str:name>/publish", views.Publish.as_view(), name="publish"),
    path("skills/<str:name>/rollback", views.Rollback.as_view(), name="rollback"),
    path(
        "skills/<str:name>/versions/<digest:digest>/manifest",
        views.Manifest.as_view(),
        name="manifest",
    ),
    path(
        "skills/<str:name>/versions/<digest:digest>/package.zip",
        views.PackageZip.as_view(),
        name="package",
    ),
    path(
        "skills/<str:name>/versions/<digest:digest>/files/<path:path>",
        views.RevisionFile.as_view(),
        name="file",
    ),
    path(
        "skills/<str:name>/versions/<digest:digest>/reviews",
        views.Reviews.as_view(),
        name="reviews",
    ),
    path(
        "skills/<str:name>/versions/<digest:digest>/visibility",
        views.Visibility.as_view(),
        name="visibility",
    ),
    path(
        "skills/<str:name>/versions/<digest:digest>/evaluations",
        views.Evaluations.as_view(),
        name="evaluations",
    ),
    path("events", views.Events.as_view(), name="events"),
    path("editions/<digest:edigest>/export.zip", views.EditionExport.as_view(), name="export"),
]
