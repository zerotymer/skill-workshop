"""Static reader edition renderer (SPEC §4). No Django imports: input in, file tree out.

Tree layout (paths relative to the edition root):

    index.html              overview, SKILL.md summary, reference index
    pages/<path>.html       one page per Markdown or text file
    files/<path>            original bytes; active types get a `.download` suffix
    style.css               the only stylesheet
    edition.json            deterministic metadata (no edition digest)

Raw HTML in Markdown is escaped, external links are limited to http, https and
mailto, internal links become relative paths, and no script, remote style or
remote image is ever emitted. `validate_export()` checks the finished tree.
"""

import html
import json
import posixpath
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import PurePosixPath
from urllib.parse import quote, unquote, urlsplit

from markdown_it import MarkdownIt
from markdown_it.token import Token

from workshop.domain.links import resolve_local

RENDERER_VERSION = "skill-workshop-renderer/1"
METADATA_FORMAT = "skill-edition-metadata/1"

ENTRY_POINT = "SKILL.md"
SKILL_SECTIONS = ("purpose", "when_to_use", "prerequisites", "expected_output")
REFERENCE_SECTIONS = ("summary",)
PAGE_SUFFIXES = frozenset({".md", ".markdown", ".txt"})
MARKDOWN_SUFFIXES = frozenset({".md", ".markdown"})
IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp"})
# Opening these from disk could run code, so they are offered as downloads only.
ACTIVE_SUFFIXES = frozenset(
    {".html", ".htm", ".xhtml", ".shtml", ".svg", ".svgz", ".js", ".mjs", ".xml", ".xsl", ".hta"}
)
ACTIVE_RENAME_SUFFIX = ".download"
EXTERNAL_SCHEMES = frozenset({"http", "https", "mailto"})

STRINGS: dict[str, dict[str, str]] = {
    "en": {
        "purpose": "Purpose",
        "when_to_use": "When to use",
        "prerequisites": "Prerequisites",
        "expected_output": "Expected output",
        "summary": "Summary",
        "original": "Original",
        "untranslated": "No {locale} summary. Showing the original.",
        "reviewed": "Summary reviewed by {reviewer}",
        "references": "References",
        "downloads": "Original files",
        "package_digest": "Package digest",
        "locale": "Locale",
        "renderer": "Renderer",
        "review_state": "Review state",
        "review_counts": "{reviewed} of {total} documents have a reviewed summary",
        "back": "Back to index",
        "download_original": "Download original",
        "download_only": "download only",
    },
    "ko": {
        "purpose": "목적",
        "when_to_use": "사용 시점",
        "prerequisites": "전제조건",
        "expected_output": "기대 결과",
        "summary": "요약",
        "original": "원문",
        "untranslated": "한국어 요약이 없습니다. 원문을 표시합니다.",
        "reviewed": "요약 검토: {reviewer}",
        "references": "참조 문서",
        "downloads": "원본 파일",
        "package_digest": "패키지 다이제스트",
        "locale": "언어",
        "renderer": "렌더러",
        "review_state": "검토 상태",
        "review_counts": "문서 {total}개 중 {reviewed}개에 검토된 요약이 있습니다",
        "back": "목차로",
        "download_original": "원본 내려받기",
        "download_only": "다운로드 전용",
    },
}

STYLE = """\
body { font: 16px/1.6 system-ui, sans-serif; max-width: 52rem; margin: 2rem auto; padding: 0 1rem;
  color: #1f2328; }
code, pre { font: 14px ui-monospace, monospace; }
pre { background: #f6f8fa; padding: .75rem; overflow-x: auto; white-space: pre-wrap; }
.meta { color: #59636e; font-size: 14px; }
.meta code { word-break: break-all; }
.summary { border-left: 4px solid #0969da; padding: .25rem 1rem; background: #f6f8fa; }
.untranslated { border-left: 4px solid #9a6700; padding: .25rem 1rem; background: #fff8c5; }
.original { border-top: 1px solid #d0d7de; margin-top: 2rem; }
img { max-width: 100%; }
"""


@dataclass(frozen=True)
class ApprovedSummary:
    """An approved summary of one file, as it goes into the edition."""

    path: str
    sections: Mapping[str, str]
    source_sha256: str
    authors: tuple[str, ...]
    generator: str
    reviewer: str


@dataclass(frozen=True)
class EditionInput:
    skill: str
    package_digest: str
    locale: str
    files: Mapping[str, bytes]
    summaries: Mapping[str, ApprovedSummary] = field(default_factory=dict)


class ExportInvalid(ValueError):
    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


# Paths -------------------------------------------------------------------------


def is_page(path: str) -> bool:
    return PurePosixPath(path).suffix.lower() in PAGE_SUFFIXES


def page_path(path: str) -> str:
    return f"pages/{path}.html"


def file_path(path: str) -> str:
    suffix = PurePosixPath(path).suffix.lower()
    return f"files/{path}{ACTIVE_RENAME_SUFFIX}" if suffix in ACTIVE_SUFFIXES else f"files/{path}"


def _href(from_file: str, to_file: str, fragment: str = "") -> str:
    relative = posixpath.relpath(to_file, posixpath.dirname(from_file) or ".")
    return quote(relative, safe="/") + (f"#{quote(fragment, safe='')}" if fragment else "")


def summary_sections(path: str) -> tuple[str, ...]:
    return SKILL_SECTIONS if path == ENTRY_POINT else REFERENCE_SECTIONS


# Markdown ----------------------------------------------------------------------

_md = MarkdownIt("commonmark", {"html": False})


def _walk(tokens: list[Token]):
    for token in tokens:
        yield token
        if token.children:
            yield from _walk(token.children)


class _Linker:
    def __init__(self, source: str, out_path: str, files: Mapping[str, bytes]):
        self.source = source
        self.out_path = out_path
        self.files = files
        self.directories = {
            "/".join(p.split("/")[:i]) for p in files for i in range(1, p.count("/") + 1)
        }

    def link(self, href: str) -> str | None:
        parts = urlsplit(href)
        if parts.scheme or parts.netloc:
            scheme = parts.scheme.lower()
            if scheme in {"http", "https"} and parts.netloc:
                return href
            return href if scheme == "mailto" else None
        if not parts.path:
            return f"#{quote(unquote(parts.fragment), safe='')}" if parts.fragment else None
        try:
            target = resolve_local(self.source, href)
        except ValueError:
            return None
        fragment = unquote(parts.fragment)
        if target in self.files:
            if is_page(target):
                return _href(self.out_path, page_path(target), fragment)
            return _href(self.out_path, file_path(target))
        if target == "" or target in self.directories:
            return _href(self.out_path, "index.html", "references")
        return None

    def image(self, src: str) -> str | None:
        parts = urlsplit(src)
        if parts.scheme or parts.netloc:
            return None  # no remote resources in an offline edition
        try:
            target = resolve_local(self.source, src)
        except ValueError:
            return None
        if target in self.files and PurePosixPath(target).suffix.lower() in IMAGE_SUFFIXES:
            return _href(self.out_path, file_path(target))
        return None


def render_markdown(text: str, source: str, out_path: str, files: Mapping[str, bytes]) -> str:
    linker = _Linker(source, out_path, files)
    tokens = _md.parse(text)
    for token in _walk(tokens):
        if token.type == "link_open":
            href = linker.link(str(token.attrGet("href") or ""))
            if href is None:
                token.attrs.pop("href", None)
            else:
                token.attrSet("href", href)
        elif token.type == "image":
            src = linker.image(str(token.attrGet("src") or ""))
            if src is None:
                # Replace the image with its alt text.
                token.type = "text"
                token.tag = ""
                token.attrs = {}
                token.content = token.content or ""
                token.children = None
            else:
                token.attrSet("src", src)
    return _md.renderer.render(tokens, _md.options, {})


_FRONTMATTER = re.compile(r"\A---\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.S)


def _render_text_block(text: str) -> str:
    return f"<pre>{html.escape(text)}</pre>"


# Pages -------------------------------------------------------------------------


def _page(title: str, body: str, out_path: str, lang: str) -> bytes:
    style = _href(out_path, "style.css")
    document = f"""<!doctype html>
<html lang="{html.escape(lang)}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<title>{html.escape(title)}</title>
<link rel="stylesheet" href="{style}">
</head>
<body>
{body}
</body>
</html>
"""
    return document.encode("utf-8")


def _summary_block(
    summary: ApprovedSummary | None, path: str, out_path: str, data: EditionInput, t: dict[str, str]
) -> str:
    if summary is None:
        message = t["untranslated"].format(locale=data.locale)
        return f'<div class="untranslated" lang="{data.locale}"><p>{html.escape(message)}</p></div>'
    parts = [f'<div class="summary" lang="{html.escape(data.locale)}">']
    for key in summary_sections(path):
        text = summary.sections.get(key, "").strip()
        if not text:
            continue
        parts.append(f"<h3>{html.escape(t[key])}</h3>")
        # Summaries are Markdown too, resolved relative to the summarized file.
        parts.append(render_markdown(text, path, out_path, data.files))
    reviewed = t["reviewed"].format(reviewer=summary.reviewer)
    parts.append(f'<p class="meta">{html.escape(reviewed)}</p></div>')
    return "\n".join(parts)


def _original_block(path: str, out_path: str, data: EditionInput, t: dict[str, str]) -> str:
    try:
        text = data.files[path].decode("utf-8")
    except UnicodeDecodeError:
        return ""
    if PurePosixPath(path).suffix.lower() in MARKDOWN_SUFFIXES:
        frontmatter = _FRONTMATTER.match(text)
        rendered = ""
        if frontmatter:
            rendered = _render_text_block(frontmatter.group(1)) + "\n"
            text = text[frontmatter.end() :]
        rendered += render_markdown(text, path, out_path, data.files)
    else:
        rendered = _render_text_block(text)
    download = _href(out_path, file_path(path))
    return (
        f'<section class="original"><h2>{html.escape(t["original"])}</h2>\n'
        f'<p class="meta"><a href="{download}" download>{html.escape(t["download_original"])}</a>'
        f"</p>\n{rendered}</section>"
    )


def _meta_block(data: EditionInput, t: dict[str, str], reviewed: int, total: int) -> str:
    counts = t["review_counts"].format(reviewed=reviewed, total=total)
    rows = [
        (t["package_digest"], f"<code>{html.escape(data.package_digest)}</code>"),
        (t["locale"], html.escape(data.locale)),
        (t["review_state"], html.escape(counts)),
        (t["renderer"], html.escape(RENDERER_VERSION)),
    ]
    items = "".join(f"<li>{html.escape(k)}: {v}</li>" for k, v in rows)
    return f'<ul class="meta">{items}</ul>'


def _file_page(path: str, data: EditionInput, t: dict[str, str]) -> bytes:
    out = page_path(path)
    body = [
        f'<p class="meta"><a href="{_href(out, "index.html")}">{html.escape(t["back"])}</a></p>',
        f"<h1><code>{html.escape(path)}</code></h1>",
        _summary_block(data.summaries.get(path), path, out, data, t),
        _original_block(path, out, data, t),
    ]
    return _page(f"{path} · {data.skill}", "\n".join(body), out, data.locale)


def _index(data: EditionInput, t: dict[str, str], pages: list[str]) -> bytes:
    out = "index.html"
    reviewed = sum(1 for p in pages if p in data.summaries)
    body = [
        f"<h1>{html.escape(data.skill)}</h1>",
        _meta_block(data, t, reviewed, len(pages)),
    ]
    if ENTRY_POINT in data.files:
        body.append(f"<h2>{html.escape(t['summary'])}</h2>")
        body.append(_summary_block(data.summaries.get(ENTRY_POINT), ENTRY_POINT, out, data, t))
    body.append(f'<h2 id="references">{html.escape(t["references"])}</h2><ul>')
    for path in pages:
        mark = " ✓" if path in data.summaries else ""
        body.append(
            f'<li><a href="{_href(out, page_path(path))}"><code>{html.escape(path)}</code></a>'
            f"{mark}</li>"
        )
    body.append(f"</ul><h2>{html.escape(t['downloads'])}</h2><ul>")
    for path in sorted(data.files, key=str.encode):
        note = ""
        if PurePosixPath(path).suffix.lower() in ACTIVE_SUFFIXES:
            note = f" ({html.escape(t['download_only'])})"
        body.append(
            f'<li><a href="{_href(out, file_path(path))}" download><code>{html.escape(path)}</code>'
            f"</a>{note}</li>"
        )
    body.append("</ul>")
    return _page(data.skill, "\n".join(body), out, data.locale)


def _metadata(data: EditionInput, pages: list[str]) -> bytes:
    summaries = []
    for path in sorted(data.summaries, key=str.encode):
        s = data.summaries[path]
        summaries.append(
            {
                "path": path,
                "source_sha256": s.source_sha256,
                "sections": {k: s.sections.get(k, "") for k in summary_sections(path)},
                "authors": sorted(s.authors),
                "generator": s.generator,
                "review_state": "approved",
                "reviewed_by": s.reviewer,
            }
        )
    body = {
        "format": METADATA_FORMAT,
        "skill": data.skill,
        "package_digest": data.package_digest,
        "locale": data.locale,
        "renderer": RENDERER_VERSION,
        "summaries": summaries,
        "untranslated": [p for p in pages if p not in data.summaries],
    }
    return (json.dumps(body, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()


def build_edition(data: EditionInput) -> dict[str, bytes]:
    """Render the complete static tree. Raises ExportInvalid if the result fails validation."""
    t = STRINGS.get(data.locale, STRINGS["en"])
    unknown = set(data.summaries) - set(data.files)
    if unknown:
        raise ExportInvalid([f"summary for missing file: {p}" for p in sorted(unknown)])
    pages = sorted((p for p in data.files if is_page(p)), key=str.encode)
    tree: dict[str, bytes] = {
        "index.html": _index(data, t, pages),
        "style.css": STYLE.encode(),
        "edition.json": _metadata(data, pages),
    }
    for path in pages:
        tree[page_path(path)] = _file_page(path, data, t)
    for path, content in data.files.items():
        tree[file_path(path)] = content
    errors = validate_export(tree)
    if errors:
        raise ExportInvalid(errors)
    return tree


# Validation --------------------------------------------------------------------

_FORBIDDEN_TAGS = frozenset(
    {"script", "iframe", "object", "embed", "frame", "frameset", "base", "form", "applet"}
)


class _Collector(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.refs: list[tuple[str, str, str]] = []  # (tag, attribute, value)
        self.problems: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in _FORBIDDEN_TAGS:
            self.problems.append(f"forbidden <{tag}>")
        if tag == "meta" and any(name == "http-equiv" for name, _ in attrs):
            self.problems.append("forbidden <meta http-equiv>")
        for name, value in attrs:
            if name.startswith("on"):
                self.problems.append(f"event handler attribute {name}")
            if name == "style":
                self.problems.append("inline style attribute")
            if name in {"href", "src", "srcset", "action", "formaction", "poster"} and value:
                self.refs.append((tag, name, value))


def validate_export(tree: Mapping[str, bytes]) -> list[str]:
    """Every reference must stay inside the tree; only <a> may point outside, to safe schemes."""
    errors: list[str] = []
    for path in sorted(tree, key=str.encode):
        if not path.endswith(".html"):
            continue
        collector = _Collector()
        collector.feed(tree[path].decode("utf-8"))
        collector.close()
        errors.extend(f"{path}: {p}" for p in collector.problems)
        for tag, attribute, value in collector.refs:
            parts = urlsplit(value)
            if parts.scheme or parts.netloc:
                if tag == "a" and attribute == "href" and parts.scheme.lower() in EXTERNAL_SCHEMES:
                    continue
                errors.append(f"{path}: external {attribute} on <{tag}>: {value}")
                continue
            if not parts.path:
                continue  # same-page anchor
            target = posixpath.normpath(
                posixpath.join(posixpath.dirname(path), unquote(parts.path))
            )
            if target.startswith("../") or target == ".." or target not in tree:
                errors.append(f"{path}: broken {attribute} on <{tag}>: {value}")
    return errors
