"""Static files come from the app itself through WhiteNoise (container image, 0015)."""

import re

import pytest
from django.core.management import call_command
from django.test import Client, override_settings

MANIFEST = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}


@pytest.mark.django_db
def test_collected_static_files_are_hashed_compressed_and_cached_forever(tmp_path):
    with override_settings(STATIC_ROOT=tmp_path, STORAGES=MANIFEST, WHITENOISE_USE_FINDERS=False):
        call_command("collectstatic", interactive=False, verbosity=0)
        assert (tmp_path / "staticfiles.json").is_file()

        client = Client()  # a new handler, so WhiteNoise scans the new STATIC_ROOT
        page = client.get("/admin/login/").content.decode()
        css = re.search(r'href="(/static/admin/css/base\.[0-9a-f]{12}\.css)"', page)
        assert css, "pages link the hashed name from the manifest"

        response = client.get(css[1], headers={"accept-encoding": "gzip"})
        assert response.status_code == 200
        assert "immutable" in response["Cache-Control"]
        assert response["Content-Encoding"] == "gzip"
        assert client.get("/static/admin/css/missing.css").status_code == 404


def test_debug_serves_app_static_files_without_collectstatic():
    with override_settings(STATIC_ROOT=None, WHITENOISE_USE_FINDERS=True):
        response = Client().get("/static/admin/css/base.css")
        assert response.status_code == 200
        assert b"".join(response.streaming_content)
