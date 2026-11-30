"""Manifest digests (SPEC §3 and §4).

The byte stream is `prefix + NUL`, then for each regular file sorted by unsigned
UTF-8 path bytes: `path bytes + NUL + raw 32-byte SHA-256 of the contents`.
The digest is the SHA-256 of that stream, written as `sha256:<lowercase hex>`.
"""

import hashlib
from collections.abc import Mapping

from .paths import check_unambiguous, sort_key

PACKAGE_PREFIX = b"skill-package-v1"
EDITION_PREFIX = b"skill-edition-v1"


def file_sha256(content: bytes) -> bytes:
    """Raw 32-byte SHA-256 of a file's original contents."""
    return hashlib.sha256(content).digest()


def manifest_digest_from_hashes(prefix: bytes, file_hashes: Mapping[str, bytes]) -> str:
    """Digest of a tree given each path's raw 32-byte SHA-256."""
    check_unambiguous(file_hashes)
    stream = hashlib.sha256()
    stream.update(prefix + b"\x00")
    for path in sorted(file_hashes, key=sort_key):
        file_hash = file_hashes[path]
        if len(file_hash) != 32:
            raise ValueError(f"expected a raw 32-byte SHA-256 for {path!r}")
        stream.update(path.encode("utf-8") + b"\x00" + file_hash)
    return "sha256:" + stream.hexdigest()


def manifest_digest(prefix: bytes, files: Mapping[str, bytes]) -> str:
    """Digest of a tree given each path's original contents."""
    return manifest_digest_from_hashes(
        prefix, {path: file_sha256(content) for path, content in files.items()}
    )


def package_digest(files: Mapping[str, bytes]) -> str:
    """Package revision ID: manifest v1 with prefix `skill-package-v1`."""
    return manifest_digest(PACKAGE_PREFIX, files)


def edition_digest(files: Mapping[str, bytes]) -> str:
    """Reader edition digest: the same algorithm with prefix `skill-edition-v1`."""
    return manifest_digest(EDITION_PREFIX, files)
