import pytest

from workshop.domain.links import check_links, extract_links, resolve_local
from workshop.domain.package import validate_package, validate_skill_name


def test_extract_links_inline_reference_and_images():
    md = "[a](x.md) ![i](img/p.png) [r][ref] <https://example.com> [h](#top)\n\n[ref]: y/z.md\n"
    assert extract_links(md) == ["x.md", "img/p.png", "y/z.md", "https://example.com", "#top"]


def test_raw_html_links_are_ignored():
    assert extract_links('<a href="nope.md">x</a>\n') == []


@pytest.mark.parametrize(
    ("source", "target", "expected"),
    [
        ("SKILL.md", "references/a.md", "references/a.md"),
        ("references/a.md", "../SKILL.md", "SKILL.md"),
        ("references/a.md", "b.md#section", "references/b.md"),
        ("references/a.md", "my%20file.md", "references/my file.md"),
        ("references/a.md", "./", "references"),
        ("SKILL.md", "https://example.com/x.md", None),
        ("SKILL.md", "mailto:someone@example.com", None),
        ("SKILL.md", "//cdn.example.com/x.js", None),
        ("SKILL.md", "#anchor", None),
    ],
)
def test_resolve_local(source, target, expected):
    assert resolve_local(source, target) == expected


@pytest.mark.parametrize("target", ["/etc/passwd", "../outside.md", "a/../../outside.md"])
def test_resolve_local_rejects_escapes(target):
    with pytest.raises(ValueError):
        resolve_local("SKILL.md", target)


def test_check_links_reports_missing_and_accepts_directories():
    files = {
        "SKILL.md": b"[ok](references/a.md) [dir](references/) [bad](references/missing.md)",
        "references/a.md": b"[up](../SKILL.md)",
        "notes.txt": b"[ignored](missing.md)",
    }
    problems = check_links(files)
    assert [(p.source, p.target, p.reason) for p in problems] == [
        ("SKILL.md", "references/missing.md", "missing target")
    ]


def test_validate_package_accepts_minimal_package():
    assert validate_package("demo", {"SKILL.md": b"---\nname: demo\ndescription: D.\n---\n"}) == []


def test_validate_package_requires_uppercase_entry_point():
    errors = validate_package("demo", {"skill.md": b"---\nname: demo\ndescription: D.\n---\n"})
    assert errors == ["missing required file: SKILL.md"]


def test_validate_package_rejects_unknown_frontmatter_fields():
    errors = validate_package(
        "demo", {"SKILL.md": b"---\nname: demo\ndescription: D.\nfoo: 1\n---\n"}
    )
    assert any("Unexpected fields" in e for e in errors)


@pytest.mark.parametrize(
    "name", ["", "Upper", "a--b", "-a", "a-", "a_b", "x" * 65, "문서-도구", "café", "ａｂｃ"]
)
def test_invalid_skill_names(name):
    assert validate_skill_name(name)


@pytest.mark.parametrize("name", ["pdf-tools", "a1", "x" * 64, "0-9"])
def test_valid_skill_names(name):
    assert validate_skill_name(name) == []
