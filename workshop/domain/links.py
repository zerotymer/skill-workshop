"""Local Markdown link resolution (SPEC §2).

Local links are resolved relative to the referring file. External links (with a
scheme or network location) stay links and are not checked. A local link must
point to a file or directory inside the package.
"""

import posixpath
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

from markdown_it import MarkdownIt
from markdown_it.token import Token

MARKDOWN_SUFFIXES = (".md", ".markdown")

_md = MarkdownIt("commonmark", {"html": False})


@dataclass(frozen=True)
class LinkProblem:
    source: str
    target: str
    reason: str

    def __str__(self) -> str:
        return f"{self.source}: {self.reason}: {self.target}"


def _walk(tokens: Iterable[Token]) -> Iterable[Token]:
    for token in tokens:
        yield token
        if token.children:
            yield from _walk(token.children)


def extract_links(markdown: str) -> list[str]:
    """Return link and image targets in document order, as written after normalization."""
    targets: list[str] = []
    for token in _walk(_md.parse(markdown)):
        if token.type == "link_open":
            href = token.attrGet("href")
            if href is not None:
                targets.append(str(href))
        elif token.type == "image":
            src = token.attrGet("src")
            if src is not None:
                targets.append(str(src))
    return targets


def resolve_local(source: str, target: str) -> str | None:
    """Resolve `target` from file `source` to a package path.

    Returns None for external links and same-document anchors. Raises ValueError
    when the target is absolute or leaves the package.
    """
    parts = urlsplit(target)
    if parts.scheme or parts.netloc:
        return None
    path = unquote(parts.path)
    if not path:
        return None  # "#anchor" or "?query" within the same document
    if path.startswith("/"):
        raise ValueError("absolute link")
    joined = posixpath.normpath(posixpath.join(posixpath.dirname(source), path))
    if joined == ".":
        return ""
    if joined == ".." or joined.startswith("../"):
        raise ValueError("link leaves the package")
    return joined


def check_links(files: Mapping[str, bytes]) -> list[LinkProblem]:
    """Check every local link in the package's Markdown files."""
    directories = {""}
    for path in files:
        segments = path.split("/")
        directories.update("/".join(segments[:i]) for i in range(1, len(segments)))

    problems: list[LinkProblem] = []
    for source in sorted(files):
        if not source.lower().endswith(MARKDOWN_SUFFIXES):
            continue
        try:
            text = files[source].decode("utf-8")
        except UnicodeDecodeError:
            problems.append(LinkProblem(source, "", "not valid UTF-8"))
            continue
        for target in extract_links(text):
            try:
                resolved = resolve_local(source, target)
            except ValueError as exc:
                problems.append(LinkProblem(source, target, str(exc)))
                continue
            if resolved is None:
                continue
            if resolved not in files and resolved.rstrip("/") not in directories:
                problems.append(LinkProblem(source, target, "missing target"))
    return problems
