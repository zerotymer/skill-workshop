import pytest

from workshop.domain.digest import edition_digest
from workshop.editions.render import (
    ApprovedSummary,
    EditionInput,
    ExportInvalid,
    build_edition,
    validate_export,
)

DIGEST = "sha256:" + "a" * 64
FILES = {
    "SKILL.md": (
        b"---\nname: demo\ndescription: Demo.\n---\n# Demo\n\n"
        b"Read [guide](references/guide.md#setup) and [api](references/api/index.md).\n"
        b"<b>raw</b> <script>alert(1)</script> [js](javascript:alert(1))\n"
        b"![local](assets/logo.png) ![remote](https://tracker.example/p.png) "
        b"[site](https://example.com) [mail](mailto:a@example.com) [dir](references/)\n"
    ),
    "references/guide.md": b"# Guide\n\n[up](../SKILL.md) [svg](../assets/x.svg)\n",
    "references/api/index.md": b"# API\n\n[guide](../guide.md)\n",
    "notes.txt": b"<not html>\n",
    "assets/logo.png": b"\x89PNG\r\n",
    "assets/x.svg": b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"/>',
}


def summary(path, **sections):
    return ApprovedSummary(path, sections, "0" * 64, ("author",), "manual", "reviewer")


def data(**summaries):
    return EditionInput("demo", DIGEST, "ko", FILES, summaries)


def test_tree_layout():
    tree = build_edition(data())
    assert sorted(tree) == [
        "edition.json",
        "files/SKILL.md",
        "files/assets/logo.png",
        "files/assets/x.svg.download",
        "files/notes.txt",
        "files/references/api/index.md",
        "files/references/guide.md",
        "index.html",
        "pages/SKILL.md.html",
        "pages/notes.txt.html",
        "pages/references/api/index.md.html",
        "pages/references/guide.md.html",
        "style.css",
    ]
    for path, content in FILES.items():
        stored = tree.get(f"files/{path}", tree.get(f"files/{path}.download"))
        assert stored == content


def test_links_are_rewritten_and_sanitized():
    page = build_edition(data())["pages/SKILL.md.html"].decode()
    assert 'href="references/guide.md.html#setup"' in page
    assert 'href="references/api/index.md.html"' in page
    assert 'href="../index.html#references"' in page
    assert 'src="../files/assets/logo.png"' in page
    assert 'href="https://example.com"' in page and 'href="mailto:a@example.com"' in page
    assert "tracker.example" not in page
    assert "<script" not in page and "&lt;script&gt;" in page and "&lt;b&gt;" in page
    assert 'href="javascript' not in page
    guide = build_edition(data())["pages/references/guide.md.html"].decode()
    assert 'href="../SKILL.md.html"' in guide
    assert 'href="../../files/assets/x.svg.download"' in guide


def test_untranslated_pages_are_labelled():
    tree = build_edition(data(**{"SKILL.md": summary("SKILL.md", purpose="목적 설명")}))
    assert "한국어 요약이 없습니다" in tree["pages/references/guide.md.html"].decode()
    index = tree["index.html"].decode()
    assert "목적 설명" in index and "요약 검토: reviewer" in index
    assert "문서 4개 중 1개" in index


def test_metadata_is_deterministic_and_has_no_edition_digest():
    one = build_edition(data(**{"SKILL.md": summary("SKILL.md", purpose="p")}))
    two = build_edition(data(**{"SKILL.md": summary("SKILL.md", purpose="p")}))
    assert one == two
    assert edition_digest(one) == edition_digest(two)
    meta = one["edition.json"].decode()
    assert DIGEST in meta and '"locale": "ko"' in meta and "skill-workshop-renderer/1" in meta
    assert "edition_digest" not in meta


def test_summary_change_changes_edition_digest_only():
    a = build_edition(data(**{"SKILL.md": summary("SKILL.md", purpose="p")}))
    b = build_edition(data(**{"SKILL.md": summary("SKILL.md", purpose="p2")}))
    assert edition_digest(a) != edition_digest(b)
    assert {k: v for k, v in a.items() if k.startswith("files/")} == {
        k: v for k, v in b.items() if k.startswith("files/")
    }


def test_summary_markdown_is_sanitized_too():
    tree = build_edition(
        data(
            **{"SKILL.md": summary("SKILL.md", purpose="<img src=x onerror=alert(1)> [x](../../x)")}
        )
    )
    index = tree["index.html"].decode()
    assert "onerror" not in index.replace("&lt;img src=x onerror=alert(1)&gt;", "")


def test_summary_for_missing_file_is_rejected():
    with pytest.raises(ExportInvalid):
        build_edition(data(**{"missing.md": summary("missing.md", summary="x")}))


@pytest.mark.parametrize(
    ("html", "problem"),
    [
        (b'<a href="missing.html">x</a>', "broken href"),
        (b'<a href="../outside.html">x</a>', "broken href"),
        (b'<img src="https://cdn.example/x.png">', "external src"),
        (b'<link rel="stylesheet" href="https://cdn.example/x.css">', "external href"),
        (b"<script>alert(1)</script>", "forbidden <script>"),
        (b'<p onclick="x()">x</p>', "event handler"),
        (b'<a href="javascript:alert(1)">x</a>', "external href"),
    ],
)
def test_validate_export_catches_problems(html, problem):
    errors = validate_export({"index.html": html, "style.css": b""})
    assert any(problem in e for e in errors), errors


def test_validate_export_accepts_built_tree():
    assert validate_export(build_edition(data())) == []
