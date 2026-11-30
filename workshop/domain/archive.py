"""Reading package ZIP archives (SPEC §2, §3).

Only regular files are kept, with their original bytes. Directory entries, entry
order, permissions and timestamps are ignored. Links, encrypted entries,
ambiguous names and archives over the configured limits are rejected. Sizes are
enforced while decompressing, so a forged header cannot bypass them.
"""

import io
import stat
import zipfile
from dataclasses import dataclass

from .paths import PathError, check_unambiguous

_CHUNK = 64 * 1024
_UTF8_FLAG = 0x800


class ArchiveError(ValueError):
    """The archive cannot be accepted as a package."""


@dataclass(frozen=True)
class ArchiveLimits:
    max_files: int = 1_000
    max_file_bytes: int = 10 * 1024 * 1024
    max_total_bytes: int = 50 * 1024 * 1024


def _entry_name(info: zipfile.ZipInfo) -> str:
    # Without the UTF-8 flag, zipfile decodes names as CP437. Only plain ASCII is
    # unambiguous in that case.
    if not info.flag_bits & _UTF8_FLAG and not info.filename.isascii():
        raise ArchiveError(f"entry name is not marked UTF-8: {info.filename!r}")
    return info.filename


def _is_link(info: zipfile.ZipInfo) -> bool:
    mode = info.external_attr >> 16
    return bool(mode) and stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR)


def read_zip(data: bytes, limits: ArchiveLimits | None = None) -> dict[str, bytes]:
    """Return `{path: original bytes}` for every regular file in the archive."""
    limits = limits or ArchiveLimits()
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise ArchiveError(f"not a ZIP archive: {exc}") from exc

    files: dict[str, bytes] = {}
    total = 0
    with archive:
        for info in archive.infolist():
            name = _entry_name(info)
            if info.is_dir():
                continue
            if _is_link(info):
                raise ArchiveError(f"links and special files are not allowed: {name!r}")
            if info.flag_bits & 0x1:
                raise ArchiveError(f"encrypted entry: {name!r}")
            if len(files) >= limits.max_files:
                raise ArchiveError(f"more than {limits.max_files} files")
            if name in files:
                raise ArchiveError(f"duplicate entry: {name!r}")

            buffer = bytearray()
            try:
                with archive.open(info) as stream:
                    while chunk := stream.read(_CHUNK):
                        buffer += chunk
                        total += len(chunk)
                        if len(buffer) > limits.max_file_bytes:
                            raise ArchiveError(
                                f"{name!r} expands beyond {limits.max_file_bytes} bytes"
                            )
                        if total > limits.max_total_bytes:
                            raise ArchiveError(
                                f"archive expands beyond {limits.max_total_bytes} bytes"
                            )
            except (zipfile.BadZipFile, NotImplementedError, OSError) as exc:
                raise ArchiveError(f"cannot read {name!r}: {exc}") from exc
            files[name] = bytes(buffer)

    try:
        check_unambiguous(files)
    except PathError as exc:
        raise ArchiveError(str(exc)) from exc
    return files


def split_package_root(files: dict[str, bytes]) -> tuple[str, dict[str, bytes]]:
    """Split `<name>/...` archive paths into the root name and package-root-relative paths.

    The archive must contain exactly one top-level directory holding `SKILL.md`.
    """
    roots = {path.split("/", 1)[0] for path in files}
    if len(roots) != 1 or any("/" not in path for path in files):
        raise ArchiveError("archive must contain exactly one top-level package directory")
    (root,) = roots
    package = {path.split("/", 1)[1]: content for path, content in files.items()}
    if "SKILL.md" not in package:
        raise ArchiveError(f"missing {root}/SKILL.md")
    return root, package
