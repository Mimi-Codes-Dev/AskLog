#!/usr/bin/env python3
from __future__ import annotations

from sqlmodel import Session, select

from app import db
from app.models import Post, PostPromptResponseBlock, User, utcnow
from app.security import hash_password


def ensure_writer_user(session: Session, username: str, password: str) -> User:
    existing = session.exec(select(User).where(User.username == username)).first()
    if existing is not None:
        return existing
    writer = User(
        username=username,
        password_hash=hash_password(password),
        role="writer",
        is_active=True,
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    session.add(writer)
    session.commit()
    session.refresh(writer)
    return writer


def ensure_sample_post(session: Session, author: User, title: str) -> Post:
    existing = session.exec(select(Post).where(Post.title == title)).first()
    if existing is not None:
        return existing
    post = Post(
        title=title,
        model="gpt-4.1",
        model_version="local-seed",
        tags=["seed", "local"],
        author_user_id=author.id,
        author_username=author.username,
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    session.add(post)
    session.commit()
    session.refresh(post)
    session.add(
        PostPromptResponseBlock(
            post_id=post.id,
            position=1,
            prompt="What should I verify before promoting to production?",
            response="Validate auth, CSRF, audit logs, and data integrity in staging first.",
            created_at=utcnow(),
            updated_at=utcnow(),
        )
    )
    session.commit()
    return post


def main() -> None:
    writer_username = "local_writer"
    writer_password = "LocalWriterPass1!"
    sample_title = "Local Seed Post"
    with Session(db.engine) as session:
        writer = ensure_writer_user(session, writer_username, writer_password)
        post = ensure_sample_post(session, writer, sample_title)
    print("Seed complete:")
    print(f"- writer username: {writer.username}")
    print(f"- writer password: {writer_password}")
    print(f"- post id: {post.id}")


if __name__ == "__main__":
    main()
