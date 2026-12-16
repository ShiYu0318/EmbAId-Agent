"""Anonymous device tokens: a random id signed by the server, so no table is needed."""

import hashlib
import hmac
import secrets

PREFIX = "gst_"


def _signature(device_id: str, secret: str) -> str:
    digest = hmac.new(secret.encode(), f"guest-device:{device_id}".encode(), hashlib.sha256)
    return digest.hexdigest()[:32]


def issue_device_token(secret: str) -> str:
    device_id = secrets.token_urlsafe(18)
    return f"{PREFIX}{device_id}.{_signature(device_id, secret)}"


def verify_device_token(token: str | None, secret: str) -> str | None:
    """The device id inside a genuine token, or None."""
    if not token or not token.startswith(PREFIX) or len(token) > 120:
        return None
    device_id, _, signature = token[len(PREFIX) :].partition(".")
    if not device_id or not signature:
        return None
    if not hmac.compare_digest(signature, _signature(device_id, secret)):
        return None
    return device_id
