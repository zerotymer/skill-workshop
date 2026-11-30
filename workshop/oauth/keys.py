"""JWT signing key loading (references/ARCHITECTURE.md §4).

Order: `JWT_SIGNING_KEY` (PEM text), then `JWT_SIGNING_KEY_FILE` (PEM path). With
neither, a key is generated once and persisted to `<keys_dir>/jwt-signing.pem`.
The generated file is published with an exclusive hard link, so concurrent
processes either create it or read the one another process created, and never
see a partial file.
"""

import base64
import hashlib
import json
import logging
import os
import tempfile
from functools import cache
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

logger = logging.getLogger(__name__)

GENERATED_KEY_NAME = "jwt-signing.pem"
RSA_KEY_BITS = 3072
MIN_RSA_KEY_BITS = 2048


class SigningKeyError(RuntimeError):
    """The configured signing key cannot be used."""


def _parse_private_key(pem: bytes, source: str) -> rsa.RSAPrivateKey:
    try:
        key = serialization.load_pem_private_key(pem, password=None)
    except (ValueError, TypeError) as exc:
        raise SigningKeyError(f"{source} is not an unencrypted PEM private key") from exc
    if not isinstance(key, rsa.RSAPrivateKey):
        raise SigningKeyError(f"{source} must be an RSA key for RS256")
    if key.key_size < MIN_RSA_KEY_BITS:
        raise SigningKeyError(f"{source} must be at least {MIN_RSA_KEY_BITS} bits")
    return key


def _serialize(key: rsa.RSAPrivateKey) -> bytes:
    return key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )


def _load_or_generate(keys_dir: Path) -> rsa.RSAPrivateKey:
    target = keys_dir / GENERATED_KEY_NAME
    if not target.exists():
        keys_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        key = rsa.generate_private_key(public_exponent=65537, key_size=RSA_KEY_BITS)
        fd, tmp = tempfile.mkstemp(dir=keys_dir, prefix=".jwt-signing-", suffix=".tmp")
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(_serialize(key))
                handle.flush()
                os.fsync(handle.fileno())
            try:
                os.link(tmp, target)  # fails if another process published first
                logger.warning(
                    "Generated a JWT signing key at %s. Set JWT_SIGNING_KEY or "
                    "JWT_SIGNING_KEY_FILE for a managed key.",
                    target,
                )
                return key
            except FileExistsError:
                pass
        finally:
            os.unlink(tmp)
    logger.warning("Using the automatically generated JWT signing key at %s.", target)
    return _parse_private_key(target.read_bytes(), str(target))


def load_signing_key(
    key_pem: str | None, key_file: str | Path | None, keys_dir: Path
) -> rsa.RSAPrivateKey:
    """Return the RS256 private key from the configured source."""
    if key_pem:
        return _parse_private_key(key_pem.replace("\\n", "\n").encode(), "JWT_SIGNING_KEY")
    if key_file:
        path = Path(key_file)
        try:
            pem = path.read_bytes()
        except OSError as exc:
            raise SigningKeyError(f"cannot read JWT_SIGNING_KEY_FILE {path}: {exc}") from exc
        return _parse_private_key(pem, f"JWT_SIGNING_KEY_FILE {path}")
    return _load_or_generate(keys_dir)


@cache
def get_signing_key() -> rsa.RSAPrivateKey:
    """The process-wide signing key, loaded from Django settings on first use."""
    from django.conf import settings

    return load_signing_key(
        settings.JWT_SIGNING_KEY, settings.JWT_SIGNING_KEY_FILE, Path(settings.JWT_KEYS_DIR)
    )


def _b64url_uint(value: int) -> str:
    raw = value.to_bytes((value.bit_length() + 7) // 8, "big")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def public_jwk(key: rsa.RSAPrivateKey | rsa.RSAPublicKey) -> dict[str, str]:
    """Public JWK for the JWKS endpoint, with `kid` set to the RFC 7638 thumbprint."""
    public = key.public_key() if isinstance(key, rsa.RSAPrivateKey) else key
    numbers = public.public_numbers()
    required = {"e": _b64url_uint(numbers.e), "kty": "RSA", "n": _b64url_uint(numbers.n)}
    return {**required, "kid": jwk_thumbprint(required), "alg": "RS256", "use": "sig"}


def jwk_thumbprint(required_members: dict[str, str]) -> str:
    """RFC 7638 thumbprint: SHA-256 of the required members as compact sorted JSON."""
    canonical = json.dumps(
        {k: required_members[k] for k in ("e", "kty", "n")},
        separators=(",", ":"),
        sort_keys=True,
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
