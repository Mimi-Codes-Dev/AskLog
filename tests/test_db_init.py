from app import db


def test_init_db_skips_destructive_cleanup(monkeypatch):
    calls: list[str] = []

    monkeypatch.setattr(db.SQLModel.metadata, "create_all", lambda engine: calls.append("create_all"))
    monkeypatch.setattr(db, "apply_non_destructive_migrations", lambda: calls.append("non_destructive"))
    monkeypatch.setattr(db, "backfill_post_prompt_response_blocks_from_legacy_columns", lambda: calls.append("backfill"))
    monkeypatch.setattr(db, "bootstrap_admin", lambda: calls.append("bootstrap"))
    monkeypatch.setattr(db, "apply_destructive_post_content_cleanup", lambda: calls.append("destructive"))

    db.init_db()

    assert calls == ["create_all", "non_destructive", "backfill", "bootstrap"]
    assert "destructive" not in calls


def test_assert_non_production_database_target_is_safe_blocks_protected_host(monkeypatch):
    monkeypatch.setenv("ASKLOG_RUNTIME_ENV", "local")
    monkeypatch.setenv("ASKLOG_PRODUCTION_DB_HOSTS", "prod-db.neon.tech,primary.db.internal")

    try:
        db.assert_non_production_database_target_is_safe(
            "postgresql+psycopg://asklog:secret@prod-db.neon.tech:5432/asklog"
        )
        assert False, "expected RuntimeError for protected host"
    except RuntimeError as exc:
        assert "Refusing to start" in str(exc)


def test_assert_non_production_database_target_is_safe_allows_local_host(monkeypatch):
    monkeypatch.setenv("ASKLOG_RUNTIME_ENV", "local")
    monkeypatch.setenv("ASKLOG_PRODUCTION_DB_HOSTS", "prod-db.neon.tech")

    db.assert_non_production_database_target_is_safe(
        "postgresql+psycopg://asklog:secret@localhost:5432/asklog"
    )


def test_assert_non_production_database_target_is_safe_skips_check_in_production(monkeypatch):
    monkeypatch.setenv("ASKLOG_RUNTIME_ENV", "production")
    monkeypatch.setenv("ASKLOG_PRODUCTION_DB_HOSTS", "prod-db.neon.tech")

    db.assert_non_production_database_target_is_safe(
        "postgresql+psycopg://asklog:secret@prod-db.neon.tech:5432/asklog"
    )


def test_apply_non_destructive_migrations_adds_display_name_without_backfill(monkeypatch):
    statements = []

    class FakeConn:
        def execute(self, statement):
            statements.append(str(statement))

    class FakeBegin:
        def __enter__(self):
            return FakeConn()

        def __exit__(self, exc_type, exc, tb):
            return False

    monkeypatch.setattr(db.engine, "begin", lambda: FakeBegin())

    db.apply_non_destructive_migrations()

    combined = "\n".join(statements)
    assert "ALTER TABLE users ADD COLUMN IF NOT EXISTS display_name VARCHAR(64)" in combined
    assert "SET display_name = username" not in combined
    assert "WHERE display_name IS NULL" not in combined
