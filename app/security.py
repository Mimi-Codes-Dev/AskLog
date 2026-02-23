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


def _session_serializer() -> URLSafeTimedSerializer:
    secret = os.getenv("ASKLOG_SESSION_SECRET", "dev-session-secret-change-me")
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
