import unicodedata

import pytest

from workshop.domain.paths import PathError, check_unambiguous, validate_path


@pytest.mark.parametrize(
    "path",
    ["SKILL.md", "references/guide.md", "assets/img/logo.png", "참고/문서.md", ".hidden"],
)
def test_valid_paths(path):
    assert validate_path(path) == path


@pytest.mark.parametrize(
    "path",
    [
        "",
        "/etc/passwd",
        "../escape.md",
        "references/../SKILL.md",
        "./SKILL.md",
        "references//guide.md",
        "references/",
        "a\x00b",
        "references\\guide.md",
        unicodedata.normalize("NFD", "참고.md"),
    ],
)
def test_invalid_paths(path):
    with pytest.raises(PathError):
        validate_path(path)


def test_lone_surrogate_is_rejected():
    with pytest.raises(PathError):
        validate_path("bad\udc80.md")


@pytest.mark.parametrize(
    "paths",
    [
        ["README.md", "readme.md"],
        ["Docs/a.md", "docs/b.md"],
        ["straße.md", "STRASSE.md"],
        ["a", "a/b"],
        ["a/b", "a"],
        ["x.md", "x.md"],
    ],
)
def test_ambiguous_sets(paths):
    with pytest.raises(PathError):
        check_unambiguous(paths)


def test_unambiguous_set_keeps_order():
    paths = ["SKILL.md", "references/a.md", "references/b/c.md"]
    assert check_unambiguous(paths) == paths
