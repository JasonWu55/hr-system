"""API-key generation/hashing/lookup — stdlib only (secrets/hashlib/hmac).

Keys are high-entropy (token_urlsafe(32)), so plain SHA-256 is the correct,
simplest choice — bcrypt/passlib buys nothing here. Format: hrk_<prefix>_<secret>.
"""
import hashlib
import hmac
import secrets
from datetime import datetime, timezone

from sqlmodel import Session, select

from .models import ApiKey


def generate_api_key() -> tuple[str, str, str]:
    """Return (full_plaintext, prefix, sha256_hex)."""
    secret = secrets.token_urlsafe(32)
    prefix = secrets.token_hex(4)
    full = f"hrk_{prefix}_{secret}"
    return full, prefix, hashlib.sha256(full.encode()).hexdigest()


def hash_key(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def keys_match(raw: str, stored: str) -> bool:
    return hmac.compare_digest(hash_key(raw), stored)


def prefix_for(raw: str) -> str:
    """Derive the lookup prefix for a presented token.

    Managed keys are hrk_<prefix>_<secret> -> the middle segment. Legacy bearers
    (the MCP_BEARER shim) don't follow that format -> fall back to the first 8 chars,
    matching how the shim stores them.
    """
    parts = raw.split("_")
    if len(parts) >= 3 and parts[0] == "hrk":
        return parts[1]
    return raw[:8]


def lookup_and_validate_key(session: Session, raw: str) -> ApiKey | None:
    """Find the row by prefix, constant-time compare, bump last_used_at."""
    prefix = prefix_for(raw)
    key = session.exec(select(ApiKey).where(ApiKey.prefix == prefix)).first()
    if key is None or key.revoked:
        return None
    if not keys_match(raw, key.hashed_secret):
        return None
    key.last_used_at = datetime.now(timezone.utc)
    session.add(key)
    session.commit()
    session.refresh(key)
    return key
