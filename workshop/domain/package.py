"""Package validation before a revision is frozen (SPEC §2).

Frontmatter and name rules come from the pinned `skills-ref` reference library.
The canonical entry point is `SKILL.md` (uppercase only).
"""

import re
from collections.abc import Mapping
from pathlib import PurePosixPath

from skills_ref.errors import ParseError
from skills_ref.parser import parse_frontmatter
from skills_ref.validator import validate_metadata

from .links import check_links
from .paths import PathError, check_unambiguous

ENTRY_POINT = "SKILL.md"

# Workshop policy, stricter than skills-ref (which allows any lowercase letter):
# ASCII only, so names work in URLs and in `npx skills` discovery (SPEC §10 BL-05).
SKILL_NAME_PATTERN = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
MAX_SKILL_NAME_LENGTH = 64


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
    """Workshop ASCII name policy plus the `skills-ref` rules, checked before a skill is created."""
    errors: list[str] = []
    if not (0 < len(name) <= MAX_SKILL_NAME_LENGTH) or not SKILL_NAME_PATTERN.fullmatch(name):
        errors.append(
            f"skill name {name!r} must be 1-{MAX_SKILL_NAME_LENGTH} characters of a-z, 0-9 "
            "and single hyphens, not starting or ending with a hyphen"
        )
    errors.extend(validate_metadata({"name": name, "description": "-"}, PurePosixPath(name)))
    return errors
