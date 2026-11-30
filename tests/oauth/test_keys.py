import base64
import hashlib
import json
import multiprocessing
import stat

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from workshop.oauth.keys import (
    GENERATED_KEY_NAME,
    SigningKeyError,
    jwk_thumbprint,
    load_signing_key,
    public_jwk,
)


def pem(key) -> bytes:
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


@pytest.fixture(scope="module")
def rsa_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def same(a, b) -> bool:
    return a.private_numbers() == b.private_numbers()


def test_env_pem_takes_precedence(tmp_path, rsa_key):
    other = tmp_path / "other.pem"
    other.write_bytes(pem(rsa.generate_private_key(public_exponent=65537, key_size=2048)))
    key = load_signing_key(pem(rsa_key).decode(), other, tmp_path / "keys")
    assert same(key, rsa_key)
    assert not (tmp_path / "keys").exists()


def test_env_pem_with_escaped_newlines(tmp_path, rsa_key):
    escaped = pem(rsa_key).decode().replace("\n", "\\n")
    assert same(load_signing_key(escaped, None, tmp_path), rsa_key)


def test_key_file_is_used_when_env_pem_is_empty(tmp_path, rsa_key):
    path = tmp_path / "signing.pem"
    path.write_bytes(pem(rsa_key))
    assert same(load_signing_key("", str(path), tmp_path / "keys"), rsa_key)
    assert not (tmp_path / "keys").exists()


def test_missing_key_file_is_an_error(tmp_path):
    with pytest.raises(SigningKeyError, match="cannot read"):
        load_signing_key(None, tmp_path / "missing.pem", tmp_path)


def test_non_rsa_key_is_rejected(tmp_path):
    ec_pem = pem(ec.generate_private_key(ec.SECP256R1())).decode()
    with pytest.raises(SigningKeyError, match="RSA"):
        load_signing_key(ec_pem, None, tmp_path)


def test_garbage_is_rejected(tmp_path):
    with pytest.raises(SigningKeyError, match="PEM"):
        load_signing_key("not a key", None, tmp_path)


def test_generated_once_then_reused(tmp_path, caplog):
    keys_dir = tmp_path / "keys"
    first = load_signing_key(None, None, keys_dir)
    second = load_signing_key(None, None, keys_dir)
    assert same(first, second)
    target = keys_dir / GENERATED_KEY_NAME
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert [p.name for p in keys_dir.iterdir()] == [GENERATED_KEY_NAME]
    assert "generated" in caplog.text.lower()


def _load_in_child(keys_dir, queue):
    key = load_signing_key(None, None, keys_dir)
    queue.put(key.private_numbers().d)


def test_concurrent_generation_yields_one_key(tmp_path):
    keys_dir = tmp_path / "keys"
    ctx = multiprocessing.get_context("spawn")
    queue = ctx.Queue()
    procs = [ctx.Process(target=_load_in_child, args=(keys_dir, queue)) for _ in range(4)]
    for p in procs:
        p.start()
    results = [queue.get(timeout=60) for _ in procs]
    for p in procs:
        p.join(timeout=60)
        assert p.exitcode == 0
    on_disk = load_signing_key(None, None, keys_dir).private_numbers().d
    assert set(results) == {on_disk}
    assert [p.name for p in keys_dir.iterdir()] == [GENERATED_KEY_NAME]


def test_public_jwk_and_rfc7638_thumbprint(rsa_key):
    jwk = public_jwk(rsa_key)
    assert jwk["kty"] == "RSA" and jwk["alg"] == "RS256" and "d" not in jwk
    canonical = json.dumps({"e": jwk["e"], "kty": "RSA", "n": jwk["n"]}, separators=(",", ":"))
    expected = base64.urlsafe_b64encode(hashlib.sha256(canonical.encode()).digest())
    assert jwk["kid"] == expected.rstrip(b"=").decode()
    assert jwk["e"] == "AQAB"


def test_rfc7638_example_thumbprint():
    # RFC 7638 §3.1 example key.
    example = {
        "kty": "RSA",
        "n": (
            "0vx7agoebGcQSuuPiLJXZptN9nndrQmbXEps2aiAFbWhM78LhWx4cbbfAAtVT86zwu1RK7aPFFxuhDR1L6tSoc"
            "_BJECPebWKRXjBZCiFV4n3oknjhMstn64tZ_2W-5JsGY4Hc5n9yBXArwl93lqt7_RN5w6Cf0h4QyQ5v-65YGjQR"
            "0_FDW2QvzqY368QQMicAtaSqzs8KJZgnYb9c7d0zgdAZHzu6qMQvRL5hajrn1n91CbOpbISD08qNLyrdkt-bFTW"
            "hAI4vMQFh6WeZu0fM4lFd2NcRwr3XPksINHaQ-G_xBniIqbw0Ls1jF44-csFCur-kEgU8awapJzKnqDKgw"
        ),
        "e": "AQAB",
    }
    assert jwk_thumbprint(example) == "NzbLsXh8uDCcd-6MNwXF4W_7noWXFZAfHkxZsRGC9Xs"
