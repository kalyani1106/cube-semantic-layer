import hmac
import logging
import os
import time
from dataclasses import dataclass
from typing import Any

import jwt
from fastapi import HTTPException

logger = logging.getLogger(__name__)

DEFAULT_TOKEN_TTL_SECONDS = 3600
TOKEN_ISSUER = "ai-semantic-layer"


@dataclass
class AuthenticatedIdentity:
    """Verified identity extracted from a signed JWT."""

    user_id: str | None
    role: str
    department: str | None
    groups: list[str]
    auth_method: str = "jwt"


def get_jwt_signing_secret() -> str:
    """Return signing secret from environment without hardcoding secrets."""
    secret = os.getenv("AUTH_JWT_SECRET") or os.getenv("CUBEJS_API_SECRET", "")
    if not secret:
        raise HTTPException(
            status_code=500,
            detail="Server authentication secret is not configured.",
        )
    return secret


def verify_admin_credential(provided_secret: str | None) -> bool:
    """Constant-time verification of administrator credential against configured server secret."""
    expected = os.getenv("ADMIN_ACCESS_SECRET") or os.getenv("CUBEJS_API_SECRET", "")
    if not expected or not provided_secret:
        return False
    return hmac.compare_digest(provided_secret.strip(), expected.strip())


def create_access_token(
    role: str,
    department: str | None = None,
    user_id: str | None = None,
    expires_seconds: int = DEFAULT_TOKEN_TTL_SECONDS,
    secret_override: str | None = None,
) -> str:
    """Issue a signed HS256 authentication JWT for verified sessions."""
    signing_secret = secret_override or get_jwt_signing_secret()
    now = int(time.time())
    clean_role = (role or "none").strip()
    groups = [] if clean_role in ("", "none", "guest", "anonymous") else [clean_role]

    payload: dict[str, Any] = {
        "iss": TOKEN_ISSUER,
        "iat": now,
        "exp": now + int(expires_seconds),
        "role": clean_role,
        "groups": groups,
    }
    if department and department.strip() and department.strip().lower() not in ("none", "all"):
        payload["department"] = department.strip()
    if user_id and user_id.strip():
        payload["sub"] = user_id.strip()

    return jwt.encode(payload, signing_secret, algorithm="HS256")


def verify_bearer_token(
    authorization_header: str | None,
    secret_override: str | None = None,
) -> AuthenticatedIdentity:
    """Strictly verify an Authorization: Bearer <jwt> header.

    Raises HTTPException(401) for missing, malformed, tampered, or expired credentials.
    """
    if not authorization_header:
        raise HTTPException(
            status_code=401,
            detail="Authentication required: missing Authorization Bearer token.",
        )

    parts = authorization_header.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        raise HTTPException(
            status_code=401,
            detail="Authentication failed: Authorization header must use Bearer <token> format.",
        )

    token = parts[1].strip()
    signing_secret = secret_override or get_jwt_signing_secret()

    try:
        decoded = jwt.decode(
            token,
            signing_secret,
            algorithms=["HS256"],
            issuer=TOKEN_ISSUER,
            options={"require": ["exp", "iat", "iss"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise HTTPException(
            status_code=401,
            detail="Authentication failed: token has expired.",
        ) from exc
    except jwt.InvalidTokenError as exc:
        raise HTTPException(
            status_code=401,
            detail="Authentication failed: invalid or tampered token.",
        ) from exc

    raw_role = str(decoded.get("role") or "").strip()
    raw_groups = decoded.get("groups")
    if isinstance(raw_groups, list):
        groups = [str(g).strip() for g in raw_groups if str(g).strip()]
    elif raw_role and raw_role != "none":
        groups = [raw_role]
    else:
        groups = []

    if not raw_role:
        raw_role = groups[0] if groups else "none"

    dept = decoded.get("department")
    clean_dept = str(dept).strip() if dept is not None and str(dept).strip() else None
    sub = decoded.get("sub")
    clean_sub = str(sub).strip() if sub is not None and str(sub).strip() else None

    return AuthenticatedIdentity(
        user_id=clean_sub,
        role=raw_role,
        department=clean_dept,
        groups=groups,
        auth_method="jwt",
    )
