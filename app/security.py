import os
import re
import secrets
from hmac import compare_digest
from uuid import UUID

import bcrypt
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

COMMON_WEAK_PASSWORDS = {
    "123456",
    "12345678",
    "123456789",
    "1234567890",
    "password",
    "password123",
    "qwerty",
    "qwerty123",
    "admin",
    "admin123",
    "letmein",
    "welcome",
    "changeme",
}


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))
    except ValueError:
        return False


def validate_password_strength(password: str) -> None:
    if len(password) < 12:
        raise ValueError("Password must be at least 12 characters long")
    if password.lower() in COMMON_WEAK_PASSWORDS:
        raise ValueError("Password is too common and easy to guess")
    if re.search(r"[a-z]", password) is None:
        raise ValueError("Password must include at least one lowercase letter")
    if re.search(r"[A-Z]", password) is None:
        raise ValueError("Password must include at least one uppercase letter")
    if re.search(r"\d", password) is None:
        raise ValueError("Password must include at least one digit")
    if re.search(r"[^A-Za-z0-9]", password) is None:
        raise ValueError("Password must include at least one symbol")


def _session_serializer() -> URLSafeTimedSerializer:
    secret = os.getenv("ASKLOG_SESSION_SECRET")
    if not secret:
        raise RuntimeError("ASKLOG_SESSION_SECRET is required")
    if len(secret) < 32:
        raise RuntimeError("ASKLOG_SESSION_SECRET must be at least 32 characters long")
    return URLSafeTimedSerializer(secret_key=secret, salt="asklog-session")


def create_session_token(user_id: UUID) -> str:
    serializer = _session_serializer()
    return serializer.dumps({"user_id": str(user_id)})


def read_session_token(token: str, max_age_seconds: int = 60 * 60 * 24 * 7) -> UUID | None:
    serializer = _session_serializer()
    try:
        payload = serializer.loads(token, max_age=max_age_seconds)
        return UUID(payload["user_id"])
    except (BadSignature, SignatureExpired, KeyError, ValueError):
        return None


def _csrf_serializer() -> URLSafeTimedSerializer:
    secret = os.getenv("ASKLOG_SESSION_SECRET")
    if not secret:
        raise RuntimeError("ASKLOG_SESSION_SECRET is required")
    if len(secret) < 32:
        raise RuntimeError("ASKLOG_SESSION_SECRET must be at least 32 characters long")
    return URLSafeTimedSerializer(secret_key=secret, salt="asklog-csrf")


def create_csrf_token() -> str:
    return secrets.token_urlsafe(32)


def sign_csrf_token(token: str) -> str:
    serializer = _csrf_serializer()
    return serializer.dumps({"csrf_token": token})


def read_signed_csrf_token(
    signed_token: str, max_age_seconds: int = 60 * 60 * 24 * 7
) -> str | None:
    serializer = _csrf_serializer()
    try:
        payload = serializer.loads(signed_token, max_age=max_age_seconds)
        token = payload["csrf_token"]
        if not isinstance(token, str):
            return None
        return token
    except (BadSignature, SignatureExpired, KeyError, ValueError):
        return None


def csrf_tokens_match(form_token: str, cookie_token: str) -> bool:
    return compare_digest(form_token, cookie_token)
