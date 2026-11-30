from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path
from django.views.generic import RedirectView

from workshop.oauth import views as oauth_views
from workshop.web import views as web_views

urlpatterns = [
    path("", RedirectView.as_view(pattern_name="web:skill_list"), name="home"),
    path("admin/", admin.site.urls),
    path("accounts/login/", auth_views.LoginView.as_view(), name="login"),
    path("accounts/logout/", auth_views.LogoutView.as_view(), name="logout"),
    # OAuth 2.0 authorization server (Django OAuth Toolkit) and discovery documents.
    path("o/jwks.json", oauth_views.jwks, name="jwks"),
    path("o/token/", oauth_views.TokenView.as_view(), name="token"),
    path("o/", include("oauth2_provider.urls", namespace="oauth2_provider")),
    path(
        ".well-known/oauth-authorization-server",
        oauth_views.authorization_server_metadata,
        name="oauth_authorization_server",
    ),
    path(
        ".well-known/oauth-protected-resource/<str:resource>",
        oauth_views.protected_resource_metadata,
        name="oauth_protected_resource",
    ),
    path(
        ".well-known/agent-skills/index.json",
        web_views.discovery_index,
        name="discovery_index",
    ),
    path("api/", include("workshop.api.urls")),
    path("", include("workshop.web.urls")),
]
