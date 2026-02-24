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
