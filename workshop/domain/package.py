"""Package validation before a revision is frozen (SPEC §2).

Frontmatter and name rules come from the pinned `skills-ref` reference library.
The canonical entry point is `SKILL.md` (uppercase only).
"""

from collections.abc import Mapping
from pathlib import PurePosixPath

from skills_ref.errors import ParseError
from skills_ref.parser import parse_frontmatter
from skills_ref.validator import validate_metadata

from .links import check_links
from .paths import PathError, check_unambiguous

ENTRY_POINT = "SKILL.md"


def validate_package(name: str, files: Mapping[str, bytes]) -> list[str]:
    """Return validation errors for package `name` with package-root-relative `files`.

    An empty list means the package may be frozen.
    """
    try:
        check_unambiguous(files)
    except PathError as exc:
        return [str(exc)]

    errors: list[str] = []
    entry = files.get(ENTRY_POINT)
    if entry is None:
        errors.append(f"missing required file: {ENTRY_POINT}")
    else:
        try:
            metadata, _ = parse_frontmatter(entry.decode("utf-8"))
        except UnicodeDecodeError:
            errors.append(f"{ENTRY_POINT} is not valid UTF-8")
        except ParseError as exc:
            errors.append(f"{ENTRY_POINT}: {exc}")
        else:
            # skills-ref compares the directory name with the frontmatter name.
            errors.extend(validate_metadata(metadata, PurePosixPath(name)))

    errors.extend(str(problem) for problem in check_links(files))
    return errors


def validate_skill_name(name: str) -> list[str]:
    """Name rules from `skills-ref`, checked before a skill is created."""
    return validate_metadata({"name": name, "description": "-"}, PurePosixPath(name))
