import os
from uuid import UUID

import bcrypt
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer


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
