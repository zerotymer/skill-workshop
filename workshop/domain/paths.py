"""Package path rules (SPEC §2, §3).

Paths are package-root-relative, use `/`, are already NFC UTF-8, and contain no
NUL, empty, `.` or `..` segments. A set of paths must also be unambiguous on
case-insensitive file systems.
"""

import unicodedata
from collections.abc import Iterable


class PathError(ValueError):
    """A path or set of paths violates the package path rules."""


def validate_path(path: str) -> str:
    """Return `path` unchanged if it is a valid package path, else raise PathError."""
    if not path:
        raise PathError("empty path")
    if "\x00" in path:
        raise PathError(f"NUL in path: {path!r}")
    if "\\" in path:
        raise PathError(f"backslash in path: {path!r}")
    if path.startswith("/"):
        raise PathError(f"absolute path: {path!r}")
    try:
        path.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise PathError(f"path is not valid UTF-8: {path!r}") from exc
    if unicodedata.normalize("NFC", path) != path:
        raise PathError(f"path is not NFC: {path!r}")
    for segment in path.split("/"):
        if segment in ("", ".", ".."):
            raise PathError(f"empty, '.' or '..' segment in path: {path!r}")
    return path


def check_unambiguous(paths: Iterable[str]) -> list[str]:
    """Validate every path and reject duplicates, case-fold collisions and file/directory clashes.

    A collision exists when two different spellings fold to the same name at any
    level, e.g. `README.md` and `readme.md`, or `Docs/a.md` and `docs/b.md`.
    A clash exists when one path is both a file and a parent directory, e.g. `a` and `a/b`.
    Returns the paths as a list in input order.
    """
    result: list[str] = []
    files: set[str] = set()
    seen_prefix: dict[str, str] = {}  # casefolded prefix -> original spelling
    dirs: set[str] = set()
    for path in paths:
        validate_path(path)
        if path in files:
            raise PathError(f"duplicate path: {path!r}")
        segments = path.split("/")
        for i in range(1, len(segments) + 1):
            prefix = "/".join(segments[:i])
            folded = prefix.casefold()
            existing = seen_prefix.setdefault(folded, prefix)
            if existing != prefix:
                raise PathError(f"case-fold collision: {existing!r} and {prefix!r}")
        parents = {"/".join(segments[:i]) for i in range(1, len(segments))}
        if path in dirs or parents & files:
            raise PathError(f"path is both a file and a directory: {path!r}")
        dirs |= parents
        files.add(path)
        result.append(path)
    return result


def sort_key(path: str) -> bytes:
    """Sort key for unsigned UTF-8 byte order."""
    return path.encode("utf-8")
