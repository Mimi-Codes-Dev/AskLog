import os
from typing import Generator

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlmodel import Session, SQLModel, create_engine, select

from app.models import (
    ALLOWED_ROLES,
    DISPLAY_NAME_MAX_LENGTH,
    PostPromptResponseBlock,
    USERNAME_MAX_LENGTH,
    User,
    utcnow,
)
from app.security import hash_password, validate_password_strength

DEFAULT_DATABASE_URL = "postgresql+psycopg://asklog:asklog@localhost:5432/asklog"


def parse_csv_env(name: str) -> list[str]:
    raw = os.getenv(name, "")
    return [item.strip() for item in raw.split(",") if item.strip()]


def normalize_runtime_env(raw: str | None) -> str:
    cleaned = (raw or "").strip().lower()
    if cleaned:
        return cleaned
    return "local"


def is_protected_database_host(database_host: str, protected_hosts: list[str]) -> bool:
    normalized_host = (database_host or "").strip().lower()
    if not normalized_host:
        return False
    for protected_host in protected_hosts:
        candidate = protected_host.strip().lower()
        if not candidate:
            continue
        if normalized_host == candidate or normalized_host.endswith(f".{candidate}"):
            return True
    return False


def assert_non_production_database_target_is_safe(database_url: str) -> None:
    runtime_env = normalize_runtime_env(os.getenv("ASKLOG_RUNTIME_ENV"))
    if runtime_env == "production":
        return

    protected_hosts = parse_csv_env("ASKLOG_PRODUCTION_DB_HOSTS")
    if not protected_hosts:
        return

    database_host = make_url(database_url).host or ""
    if is_protected_database_host(database_host, protected_hosts):
        raise RuntimeError(
            "Refusing to start: ASKLOG_RUNTIME_ENV is non-production but DATABASE_URL resolves to a protected host. "
            "Update ASKLOG_PRODUCTION_DB_HOSTS or switch ASKLOG_RUNTIME_ENV=production for production runtime."
        )


def resolve_database_url() -> str:
    # Prefer direct (unpooled) URL when provided by Neon/Vercel integration.
    raw = (
        os.getenv("DATABASE_URL_UNPOOLED")
        or os.getenv("POSTGRES_URL_NON_POOLING")
        or os.getenv("DATABASE_URL")
        or DEFAULT_DATABASE_URL
    )
    normalized = raw
    if normalized.startswith("postgresql://"):
        normalized = normalized.replace("postgresql://", "postgresql+psycopg://", 1)
    elif normalized.startswith("postgres://"):
        normalized = normalized.replace("postgres://", "postgresql+psycopg://", 1)
    assert_non_production_database_target_is_safe(normalized)
    return normalized


DATABASE_URL = resolve_database_url()

engine = create_engine(DATABASE_URL, echo=False)


def init_db() -> None:
    SQLModel.metadata.create_all(engine)
    apply_non_destructive_migrations()
    backfill_post_prompt_response_blocks_from_legacy_columns()
    bootstrap_admin()


def validate_username_or_raise(username: str) -> str:
    clean_username = username.strip()
    if not clean_username:
        raise RuntimeError("username is required")
    if len(clean_username) > USERNAME_MAX_LENGTH:
        raise RuntimeError(f"username must be {USERNAME_MAX_LENGTH} characters or fewer")
    return clean_username


def apply_non_destructive_migrations() -> None:
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS verifications"))
        conn.execute(text("ALTER TABLE posts DROP COLUMN IF EXISTS status"))
        conn.execute(text(f"ALTER TABLE users ADD COLUMN IF NOT EXISTS display_name VARCHAR({DISPLAY_NAME_MAX_LENGTH})"))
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
        conn.execute(text("UPDATE users SET role = 'writer' WHERE role IN ('viewer', 'expert')"))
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
        conn.execute(
            text(
                """
                CREATE INDEX IF NOT EXISTS ix_posts_search_fts
                ON posts
                USING GIN (
                    to_tsvector(
                        'simple',
                        coalesce(title, '') || ' ' || coalesce(tags::text, '')
                    )
                )
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS post_prompt_response_blocks (
                    id UUID PRIMARY KEY,
                    post_id UUID NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
                    position INTEGER NOT NULL,
                    prompt TEXT NOT NULL,
                    response TEXT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
                """
            )
        )
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_post_prompt_response_blocks_post_id ON post_prompt_response_blocks(post_id)"))
        conn.execute(
            text(
                """
                CREATE INDEX IF NOT EXISTS ix_post_prompt_response_blocks_post_id_position
                ON post_prompt_response_blocks(post_id, position)
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE INDEX IF NOT EXISTS ix_post_prompt_response_blocks_search_fts
                ON post_prompt_response_blocks
                USING GIN (
                    to_tsvector(
                        'simple',
                        coalesce(prompt, '') || ' ' || coalesce(response, '')
                    )
                )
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
                        WHERE conname = 'uq_post_prompt_response_blocks_post_position'
                    ) THEN
                        ALTER TABLE post_prompt_response_blocks
                        ADD CONSTRAINT uq_post_prompt_response_blocks_post_position
                        UNIQUE (post_id, position);
                    END IF;
                END $$;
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
                        WHERE conname = 'ck_post_prompt_response_blocks_position_positive'
                    ) THEN
                        ALTER TABLE post_prompt_response_blocks
                        ADD CONSTRAINT ck_post_prompt_response_blocks_position_positive
                        CHECK (position >= 1);
                    END IF;
                END $$;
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
                        WHERE conname = 'ck_post_prompt_response_blocks_prompt_not_blank'
                    ) THEN
                        ALTER TABLE post_prompt_response_blocks
                        ADD CONSTRAINT ck_post_prompt_response_blocks_prompt_not_blank
                        CHECK (length(btrim(prompt)) > 0);
                    END IF;
                END $$;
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
                        WHERE conname = 'ck_post_prompt_response_blocks_response_not_blank'
                    ) THEN
                        ALTER TABLE post_prompt_response_blocks
                        ADD CONSTRAINT ck_post_prompt_response_blocks_response_not_blank
                        CHECK (length(btrim(response)) > 0);
                    END IF;
                END $$;
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS post_comments (
                    id UUID PRIMARY KEY,
                    post_id UUID NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
                    parent_comment_id UUID NULL REFERENCES post_comments(id) ON DELETE CASCADE,
                    author_user_id UUID NULL REFERENCES users(id) ON DELETE SET NULL,
                    author_username VARCHAR NULL,
                    content TEXT NOT NULL,
                    is_deleted BOOLEAN NOT NULL DEFAULT false,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
                """
            )
        )
        conn.execute(text("ALTER TABLE post_comments ADD COLUMN IF NOT EXISTS parent_comment_id UUID NULL"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_post_comments_post_id ON post_comments(post_id)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_post_comments_parent_comment_id ON post_comments(parent_comment_id)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_post_comments_author_user_id ON post_comments(author_user_id)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_post_comments_created_at ON post_comments(created_at)"))
        conn.execute(
            text(
                """
                DO $$
                BEGIN
                    IF NOT EXISTS (
                        SELECT 1
                        FROM pg_constraint
                        WHERE conname = 'fk_post_comments_parent_comment_id'
                    ) THEN
                        ALTER TABLE post_comments
                        ADD CONSTRAINT fk_post_comments_parent_comment_id
                        FOREIGN KEY (parent_comment_id)
                        REFERENCES post_comments(id)
                        ON DELETE CASCADE;
                    END IF;
                END $$;
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS post_votes (
                    id UUID PRIMARY KEY,
                    post_id UUID NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
                    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    vote SMALLINT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS comment_votes (
                    id UUID PRIMARY KEY,
                    comment_id UUID NOT NULL REFERENCES post_comments(id) ON DELETE CASCADE,
                    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    vote SMALLINT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
                """
            )
        )
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_comment_votes_comment_id ON comment_votes(comment_id)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_comment_votes_user_id ON comment_votes(user_id)"))
        conn.execute(
            text(
                """
                DO $$
                BEGIN
                    IF NOT EXISTS (
                        SELECT 1
                        FROM pg_constraint
                        WHERE conname = 'uq_comment_votes_comment_user'
                    ) THEN
                        ALTER TABLE comment_votes
                        ADD CONSTRAINT uq_comment_votes_comment_user
                        UNIQUE (comment_id, user_id);
                    END IF;
                END $$;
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
                        WHERE conname = 'ck_comment_votes_vote'
                    ) THEN
                        ALTER TABLE comment_votes
                        ADD CONSTRAINT ck_comment_votes_vote
                        CHECK (vote IN (-1, 1));
                    END IF;
                END $$;
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS comment_cooldowns (
                    id UUID PRIMARY KEY,
                    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    post_id UUID NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
                    last_commented_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
                """
            )
        )
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_comment_cooldowns_user_id ON comment_cooldowns(user_id)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_comment_cooldowns_post_id ON comment_cooldowns(post_id)"))
        conn.execute(
            text(
                """
                DO $$
                BEGIN
                    IF NOT EXISTS (
                        SELECT 1
                        FROM pg_constraint
                        WHERE conname = 'uq_comment_cooldowns_user_post'
                    ) THEN
                        ALTER TABLE comment_cooldowns
                        ADD CONSTRAINT uq_comment_cooldowns_user_post
                        UNIQUE (user_id, post_id);
                    END IF;
                END $$;
                """
            )
        )
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_post_votes_post_id ON post_votes(post_id)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_post_votes_user_id ON post_votes(user_id)"))
        conn.execute(
            text(
                """
                DO $$
                BEGIN
                    IF NOT EXISTS (
                        SELECT 1
                        FROM pg_constraint
                        WHERE conname = 'uq_post_votes_post_user'
                    ) THEN
                        ALTER TABLE post_votes
                        ADD CONSTRAINT uq_post_votes_post_user
                        UNIQUE (post_id, user_id);
                    END IF;
                END $$;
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
                        WHERE conname = 'ck_post_votes_vote'
                    ) THEN
                        ALTER TABLE post_votes
                        ADD CONSTRAINT ck_post_votes_vote
                        CHECK (vote IN (-1, 1));
                    END IF;
                END $$;
                """
            )
        )


def backfill_post_prompt_response_blocks_from_legacy_columns() -> None:
    with Session(engine) as session:
        prompt_col_exists_row = session.exec(
            text(
                """
                SELECT EXISTS (
                    SELECT 1
                    FROM information_schema.columns
                    WHERE table_name = 'posts' AND column_name = 'prompt'
                )
                """
            )
        ).first()
        response_col_exists_row = session.exec(
            text(
                """
                SELECT EXISTS (
                    SELECT 1
                    FROM information_schema.columns
                    WHERE table_name = 'posts' AND column_name = 'response'
                )
                """
            )
        ).first()
        prompt_col_exists = bool(prompt_col_exists_row and prompt_col_exists_row[0])
        response_col_exists = bool(response_col_exists_row and response_col_exists_row[0])
        if not prompt_col_exists or not response_col_exists:
            return

        rows = session.exec(
            text(
                """
                SELECT p.id, p.prompt, p.response
                FROM posts p
                WHERE NOT EXISTS (
                    SELECT 1
                    FROM post_prompt_response_blocks b
                    WHERE b.post_id = p.id
                )
                ORDER BY p.created_at ASC
                """
            )
        ).all()

        changed = False
        for row in rows:
            post_id = row[0]
            prompt_value = (row[1] or "").strip()
            response_value = (row[2] or "").strip()
            session.add(
                PostPromptResponseBlock(
                    post_id=post_id,
                    position=1,
                    prompt=prompt_value or "(empty prompt)",
                    response=response_value or "(empty response)",
                    created_at=utcnow(),
                    updated_at=utcnow(),
                )
            )
            changed = True

        if changed:
            session.commit()


def apply_destructive_post_content_cleanup() -> None:
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE posts DROP COLUMN IF EXISTS prompt"))
        conn.execute(text("ALTER TABLE posts DROP COLUMN IF EXISTS response"))


def bootstrap_admin() -> None:
    username = validate_username_or_raise(os.getenv("ASKLOG_BOOTSTRAP_ADMIN_USERNAME", ""))
    password = os.getenv("ASKLOG_BOOTSTRAP_ADMIN_PASSWORD", "")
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
            display_name=None,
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
