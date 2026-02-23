import os
from typing import Generator

from sqlalchemy import text
from sqlmodel import Session, SQLModel, create_engine, select

from app.models import ALLOWED_ROLES, User, utcnow
from app.security import hash_password, validate_password_strength

DEFAULT_DATABASE_URL = "postgresql+psycopg://asklog:asklog@localhost:5432/asklog"


def resolve_database_url() -> str:
    # Prefer direct (unpooled) URL when provided by Neon/Vercel integration.
    raw = (
        os.getenv("DATABASE_URL_UNPOOLED")
        or os.getenv("POSTGRES_URL_NON_POOLING")
        or os.getenv("DATABASE_URL")
        or DEFAULT_DATABASE_URL
    )
    if raw.startswith("postgresql://"):
        return raw.replace("postgresql://", "postgresql+psycopg://", 1)
    if raw.startswith("postgres://"):
        return raw.replace("postgres://", "postgresql+psycopg://", 1)
    return raw


DATABASE_URL = resolve_database_url()

engine = create_engine(DATABASE_URL, echo=False)


def init_db() -> None:
    SQLModel.metadata.create_all(engine)
    apply_non_destructive_migrations()
    bootstrap_admin()


def apply_non_destructive_migrations() -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                ALTER TABLE verifications
                ADD COLUMN IF NOT EXISTS reviewer_user_id UUID
                """
            )
        )
        conn.execute(
            text(
                """
                DO $$
                BEGIN
                    IF NOT EXISTS (
                        SELECT 1
                        FROM pg_constraint
                        WHERE conname = 'fk_verifications_reviewer_user_id'
                    ) THEN
                        ALTER TABLE verifications
                        ADD CONSTRAINT fk_verifications_reviewer_user_id
                        FOREIGN KEY (reviewer_user_id)
                        REFERENCES users(id)
                        ON DELETE SET NULL;
                    END IF;
                END $$;
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE INDEX IF NOT EXISTS ix_verifications_reviewer_user_id
                ON verifications(reviewer_user_id)
                """
            )
        )
        conn.execute(
            text(
                """
                ALTER TABLE posts
                ADD COLUMN IF NOT EXISTS author_user_id UUID
                """
            )
        )
        conn.execute(
            text(
                """
                ALTER TABLE posts
                ADD COLUMN IF NOT EXISTS author_username VARCHAR
                """
            )
        )
        conn.execute(
            text(
                """
                DO $$
                BEGIN
                    IF NOT EXISTS (
                        SELECT 1
                        FROM pg_constraint
                        WHERE conname = 'fk_posts_author_user_id'
                    ) THEN
                        ALTER TABLE posts
                        ADD CONSTRAINT fk_posts_author_user_id
                        FOREIGN KEY (author_user_id)
                        REFERENCES users(id)
                        ON DELETE SET NULL;
                    END IF;
                END $$;
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE INDEX IF NOT EXISTS ix_posts_author_user_id
                ON posts(author_user_id)
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS audit_logs (
                    id UUID PRIMARY KEY,
                    actor_user_id UUID NULL REFERENCES users(id) ON DELETE SET NULL,
                    actor_username VARCHAR NULL,
                    action VARCHAR NOT NULL,
                    target_type VARCHAR NULL,
                    target_id VARCHAR NULL,
                    ip VARCHAR NULL,
                    user_agent VARCHAR NULL,
                    result VARCHAR NOT NULL,
                    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
                """
            )
        )
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_audit_logs_actor_user_id ON audit_logs(actor_user_id)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_audit_logs_actor_username ON audit_logs(actor_username)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_audit_logs_action ON audit_logs(action)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_audit_logs_target_type ON audit_logs(target_type)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_audit_logs_target_id ON audit_logs(target_id)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_audit_logs_result ON audit_logs(result)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_audit_logs_created_at ON audit_logs(created_at)"))


def bootstrap_admin() -> None:
    username = os.getenv("ASKLOG_BOOTSTRAP_ADMIN_USERNAME", "").strip()
    password = os.getenv("ASKLOG_BOOTSTRAP_ADMIN_PASSWORD", "")
    if not username:
        raise RuntimeError("ASKLOG_BOOTSTRAP_ADMIN_USERNAME is required")
    if not password:
        raise RuntimeError("ASKLOG_BOOTSTRAP_ADMIN_PASSWORD is required")
    validate_password_strength(password)

    with Session(engine) as session:
        existing = session.exec(select(User).where(User.username == username)).first()
        if existing:
            return

        role = "admin"
        if role not in ALLOWED_ROLES:
            role = "admin"

        user = User(
            username=username,
            password_hash=hash_password(password),
            role=role,
            is_active=True,
            created_at=utcnow(),
            updated_at=utcnow(),
        )
        session.add(user)
        session.commit()


def get_session() -> Generator[Session, None, None]:
    with Session(engine) as session:
        yield session
