"""Two credentials, two services.

REVIEW_API_TOKEN can approve and cannot send. MAILER_TOKEN can send and cannot
approve. Neither service accepts the other's token.
"""
from __future__ import annotations

import hmac

from fastapi import Header, HTTPException


def _bearer(authorization: str | None) -> str | None:
    if not authorization:
        return None
    parts = authorization.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    return parts[1].strip()


def require_token(expected: str, role: str):
    def dependency(authorization: str | None = Header(default=None)) -> str:
        token = _bearer(authorization)
        if not token or not hmac.compare_digest(token, expected):
            raise HTTPException(status_code=403, detail=f"{role} credential required")
        return role

    return dependency
