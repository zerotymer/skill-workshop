"""Webhook signatures: HMAC-SHA256 over "<timestamp>.<body>" (SPEC §10 hook contract).

Header: `Workshop-Signature: t=<unix seconds>,v1=<hex>`. Receivers recompute the HMAC
with their copy of the secret and reject stale timestamps.
"""

import hashlib
import hmac


def signature(secret: str, timestamp: int, body: bytes) -> str:
    message = str(timestamp).encode() + b"." + body
    digest = hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={digest}"
