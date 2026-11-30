import hashlib

import pytest

from workshop.domain.digest import (
    EDITION_PREFIX,
    PACKAGE_PREFIX,
    edition_digest,
    manifest_digest_from_hashes,
    package_digest,
)
from workshop.domain.paths import PathError

PACKAGE = {
    "SKILL.md": b"---\nname: demo\ndescription: Demo skill.\n---\n\n# Demo\n",
    "references/guide.md": b"# Guide\n\nSee [api](api/index.md).\n",
    "references/api/index.md": b"# API\n",
    "scripts/run.sh": b"#!/bin/sh\necho hi\n",
}

# Fixed test vectors. Changing the algorithm changes every revision ID, so these
# values must never be regenerated to make a failing test pass.
PACKAGE_VECTOR = "sha256:bfd75e78f9625394d8a6e52f6a3cea4185ab479e4637a291e7b253fe521e6b79"
EDITION_VECTOR = "sha256:7c7eb667c66cf2ba9194759a548e2a7066a2cd3615684afd2d86e91c68bff303"


def spelled_out(prefix: bytes, files: dict[str, bytes]) -> str:
    """Independent construction of the SPEC §3 byte stream."""
    stream = prefix + b"\x00"
    for path in sorted(files, key=lambda p: p.encode("utf-8")):
        stream += path.encode("utf-8") + b"\x00" + hashlib.sha256(files[path]).digest()
    return "sha256:" + hashlib.sha256(stream).hexdigest()


def test_package_digest_matches_spelled_out_stream():
    assert package_digest(PACKAGE) == spelled_out(PACKAGE_PREFIX, PACKAGE)


def test_digests_match_fixed_vectors():
    assert package_digest(PACKAGE) == PACKAGE_VECTOR
    assert edition_digest(PACKAGE) == EDITION_VECTOR


def test_minimal_package_fixed_vector():
    files = {"SKILL.md": b"x"}
    expected_stream = b"skill-package-v1\x00" + b"SKILL.md\x00" + hashlib.sha256(b"x").digest()
    assert package_digest(files) == "sha256:" + hashlib.sha256(expected_stream).hexdigest()


def test_edition_digest_uses_its_own_prefix():
    assert edition_digest(PACKAGE) == spelled_out(EDITION_PREFIX, PACKAGE)
    assert edition_digest(PACKAGE) != package_digest(PACKAGE)


def test_insertion_order_does_not_matter():
    reversed_files = dict(reversed(list(PACKAGE.items())))
    assert package_digest(reversed_files) == package_digest(PACKAGE)


def test_sorting_is_byte_order_not_case_insensitive_or_locale():
    # Byte order puts "Z" (0x5A) before "a" (0x61) and ASCII before multi-byte UTF-8.
    files = {"a.md": b"1", "Z.md": b"2", "\u00e9.md": b"3", "SKILL.md": b"4"}
    stream = b"skill-package-v1\x00"
    for path in ["SKILL.md", "Z.md", "a.md", "\u00e9.md"]:
        stream += path.encode() + b"\x00" + hashlib.sha256(files[path]).digest()
    assert package_digest(files) == "sha256:" + hashlib.sha256(stream).hexdigest()


def test_changing_one_reference_changes_the_digest():
    changed = {**PACKAGE, "references/api/index.md": b"# API v2\n"}
    assert package_digest(changed) != package_digest(PACKAGE)


def test_renaming_a_file_changes_the_digest():
    renamed = dict(PACKAGE)
    renamed["references/guide2.md"] = renamed.pop("references/guide.md")
    assert package_digest(renamed) != package_digest(PACKAGE)


def test_line_endings_are_significant():
    crlf = {**PACKAGE, "SKILL.md": PACKAGE["SKILL.md"].replace(b"\n", b"\r\n")}
    assert package_digest(crlf) != package_digest(PACKAGE)


def test_invalid_paths_are_rejected():
    with pytest.raises(PathError):
        package_digest({"SKILL.md": b"", "../escape.md": b""})
    with pytest.raises(PathError):
        package_digest({"SKILL.md": b"", "skill.md": b""})


def test_hash_length_is_checked():
    with pytest.raises(ValueError, match="32-byte"):
        manifest_digest_from_hashes(PACKAGE_PREFIX, {"SKILL.md": b"short"})
