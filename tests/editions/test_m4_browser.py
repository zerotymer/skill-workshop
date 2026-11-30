"""Acceptance criterion 5 in a real browser: the unpacked export works offline from disk.

Run only these with `uv run pytest -m browser`. The test is skipped when Playwright's
Chromium is not installed (`uv run playwright install chromium`).

The browser starts only after all database work: Playwright's sync API runs an
event loop, and Django refuses ORM calls from inside one.
"""

from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest

from .helpers import (
    FILES,
    NAME,
    edition_url,
    korean_edition,
    publish_edition,
    review_summary,
    save_summary,
    unzip,
)

pytestmark = [pytest.mark.django_db, pytest.mark.browser]

SCREENSHOTS = Path(__file__).resolve().parents[2] / ".output" / "browser"


@pytest.fixture
def export_root(published, clients, tmp_path) -> Path:
    save_summary(
        clients["author"],
        published,
        "references/guide/setup.md",
        summary="설치 절차를 설명한다.",
    )
    review_summary(clients["reviewer"], published, "references/guide/setup.md")
    edition = korean_edition(clients, published)
    publish_edition(clients, edition)
    export = clients["reader"].get(edition_url("edition_export", edition.digest))
    assert export.status_code == 200
    return unzip(export.content, tmp_path)


def _launch(playwright):
    try:
        return playwright.chromium.launch()
    except Exception as exc:  # browser binary or system libraries missing
        pytest.skip(f"Chromium is not available: {exc}")


def test_ac5_export_in_offline_browser(export_root):
    sync_api = pytest.importorskip("playwright.sync_api")
    SCREENSHOTS.mkdir(parents=True, exist_ok=True)
    root = export_root.resolve()

    with sync_api.sync_playwright() as playwright:
        browser = _launch(playwright)
        context = browser.new_context(offline=True)
        requests: list[str] = []
        problems: list[str] = []
        context.on("request", lambda request: requests.append(request.url))
        page = context.new_page()
        page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda error: problems.append(str(error)))
        page.on("requestfailed", lambda request: problems.append(f"failed: {request.url}"))

        page.goto((root / "index.html").as_uri())
        assert page.locator("h1").inner_text() == NAME
        assert "PDF 파일을 읽고 변환한다." in page.inner_text("body")
        # The local stylesheet is applied: 52rem at the default 16px font size.
        assert page.evaluate("getComputedStyle(document.body).maxWidth") == "832px"
        page.screenshot(path=str(SCREENSHOTS / "index.png"), full_page=True)

        # Navigate by clicking the reference index, then follow links between pages.
        page.locator('#references + ul a[href="pages/references/guide/setup.md.html"]').click()
        assert page.url.endswith("/pages/references/guide/setup.md.html")
        assert "설치 절차를 설명한다." in page.inner_text("body")
        page.screenshot(path=str(SCREENSHOTS / "setup.png"), full_page=True)

        page.get_by_role("link", name="API").first.click()
        assert page.url.endswith("/pages/references/api/index.md.html#calls")
        assert "한국어 요약이 없습니다" in page.inner_text("body")
        image = page.locator("img")
        assert image.evaluate("img => img.complete && img.naturalWidth") == 1
        page.screenshot(path=str(SCREENSHOTS / "api.png"), full_page=True)

        page.get_by_role("link", name="목차로").click()
        assert page.url.endswith("/index.html")

        # Every original-file link resolves to the original bytes on disk.
        hrefs = page.eval_on_selector_all("a[download]", "links => links.map(a => a.href)")
        downloads = {Path(_file_path(h)).resolve() for h in hrefs if "/files/" in h}
        for path, content in FILES.items():
            target = (root / "files" / path).resolve()
            assert target in downloads, path
            assert target.read_bytes() == content

        browser.close()

    assert problems == []
    assert requests, "the browser made no requests at all"
    assert all(url.startswith("file://") for url in requests), [
        u for u in requests if not u.startswith("file://")
    ]


def _file_path(uri: str) -> str:
    return unquote(urlsplit(uri).path)
