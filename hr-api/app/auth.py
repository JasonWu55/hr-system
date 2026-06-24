"""FastAPI auth dependencies: admin token OR managed API key, with scopes."""
import hmac
import os
from dataclasses import dataclass, field

from fastapi import Depends, HTTPException
from fastapi.security import APIKeyHeader
from sqlmodel import Session

from .apikeys import lookup_and_validate_key
from .db import get_session

# Root/superuser credential. Guards key-management endpoints + bypasses scope checks.
HR_ADMIN_TOKEN = os.getenv("HR_ADMIN_TOKEN", "")

# auto_error=False so a missing header doesn't 403 before we can check the other one.
_bearer = APIKeyHeader(name="Authorization", auto_error=False)
_apikey = APIKeyHeader(name="X-API-Key", auto_error=False)


@dataclass
class Principal:
    name: str  # key name, or "admin" for the superuser
    scopes: set[str] = field(default_factory=set)
    is_admin: bool = False


def _extract_token(authorization: str | None, x_api_key: str | None) -> str | None:
    if authorization:
        # Accept "Bearer <x>" or a bare token.
        parts = authorization.split(" ", 1)
        if len(parts) == 2 and parts[0].lower() == "bearer":
            return parts[1].strip()
        return authorization.strip()
    if x_api_key:
        return x_api_key.strip()
    return None


def require_principal(
    authorization: str | None = Depends(_bearer),
    x_api_key: str | None = Depends(_apikey),
    session: Session = Depends(get_session),
) -> Principal:
    token = _extract_token(authorization, x_api_key)
    if not token:
        raise HTTPException(401, "missing credentials")
    if HR_ADMIN_TOKEN and hmac.compare_digest(token, HR_ADMIN_TOKEN):
        return Principal(name="admin", scopes={"read", "write"}, is_admin=True)
    key = lookup_and_validate_key(session, token)
    if key is None:
        raise HTTPException(401, "invalid or revoked API key")
    scopes = {s.strip() for s in key.scopes.split(",") if s.strip()}
    return Principal(name=key.name, scopes=scopes, is_admin=False)


def require_scope(scope: str):
    def _dep(principal: Principal = Depends(require_principal)) -> Principal:
        if scope not in principal.scopes:
            raise HTTPException(403, f"missing required scope: {scope}")
        return principal

    return _dep


def require_admin(
    authorization: str | None = Depends(_bearer),
    x_api_key: str | None = Depends(_apikey),
) -> Principal:
    token = _extract_token(authorization, x_api_key)
    if not HR_ADMIN_TOKEN or not token:
        raise HTTPException(401, "admin credentials required")
    if not hmac.compare_digest(token, HR_ADMIN_TOKEN):
        raise HTTPException(403, "admin privileges required")
    return Principal(name="admin", scopes={"read", "write"}, is_admin=True)
