"""Webhook signatures: HMAC-SHA256 over "<timestamp>.<body>" (SPEC §10 hook contract).

Header: `Workshop-Signature: t=<unix seconds>,v1=<hex>[,v1=<hex>...]`. During a secret
rotation every valid secret signs, so receivers holding either secret accept the
delivery. Receivers recompute the HMAC with their secret and reject stale timestamps.
"""

import hashlib
import hmac
import time
from collections.abc import Iterable

DEFAULT_TOLERANCE_SECONDS = 300


def _hmac(secret: str, timestamp: int, body: bytes) -> str:
    message = str(timestamp).encode() + b"." + body
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def signature(secret: str, timestamp: int, body: bytes) -> str:
    return signatures([secret], timestamp, body)


def signatures(secrets: Iterable[str], timestamp: int, body: bytes) -> str:
    parts = [f"t={timestamp}"] + [f"v1={_hmac(s, timestamp, body)}" for s in secrets]
    return ",".join(parts)


def verify(
    header: str,
    secret: str,
    body: bytes,
    *,
    tolerance: int = DEFAULT_TOLERANCE_SECONDS,
    now: float | None = None,
) -> bool:
    """Receiver-side check: a v1 signature matches and the timestamp is recent."""
    timestamp, candidates = None, []
    for part in header.split(","):
        key, _, value = part.strip().partition("=")
        if key == "t" and value.isdigit():
            timestamp = int(value)
        elif key == "v1":
            candidates.append(value)
    if timestamp is None or not candidates:
        return False
    if abs((now if now is not None else time.time()) - timestamp) > tolerance:
        return False
    expected = _hmac(secret, timestamp, body)
    return any(hmac.compare_digest(expected, c) for c in candidates)
