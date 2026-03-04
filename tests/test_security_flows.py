import re
import ipaddress
import xml.etree.ElementTree as ET
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.models import (
    AuditLog,
    CommentCooldown,
    CommentVote,
    Post,
    PostComment,
    PostPromptResponseBlock,
    PostVote,
    User,
    utcnow,
)
from app.rate_limit import LoginRateLimiter
from app.security import hash_password, verify_password


class _ExecResult:
    def __init__(self, rows):
        self._rows = rows

    def first(self):
        return self._rows[0] if self._rows else None

    def all(self):
        return list(self._rows)

    def one(self):
        return self._rows[0] if self._rows else None


class FakeSession:
    def __init__(self):
        self.users_by_username = {}
        self.users_by_id = {}
        self.posts = {}
        self.comments = {}
        self.post_prompt_response_blocks = {}
        self.post_votes = {}
        self.comment_votes = {}
        self.comment_cooldowns = {}
        self.votes = self.post_votes
        self.audit_logs = []
        self.added = []
        self.commits = 0
        self.exec_statements = []

    def _extract_username(self, statement):
        where = getattr(statement, "whereclause", None)
        if where is None:
            return None
        right = getattr(where, "right", None)
        value = getattr(right, "value", None)
        return value if isinstance(value, str) else None

    def exec(self, statement):
        text = str(statement)
        text_lower = text.lower()
        self.exec_statements.append(text)
        is_posts_count_query = (
            re.search(r"select\s+count\(", text_lower) is not None
            and re.search(r"from\s+posts\b", text_lower) is not None
            and re.search(r"select\s+posts\.", text_lower) is None
        )
        if is_posts_count_query:
            return _ExecResult([len(self.posts)])
        is_posts_row_query = (
            re.search(r"select\s+posts\.", text_lower) is not None
            and re.search(r"from\s+posts\b", text_lower) is not None
        )
        if is_posts_row_query:
            return _ExecResult(list(self.posts.values()))
        if "FROM users" in text and "users.username" in text:
            username = self._extract_username(statement)
            user = self.users_by_username.get(username)
            return _ExecResult([user] if user else [])
        if "FROM users" in text:
            return _ExecResult(list(self.users_by_id.values()))
        if "FROM audit_logs" in text:
            logs = sorted(self.audit_logs, key=lambda item: item.created_at, reverse=True)
            return _ExecResult(logs)
        if "FROM post_comments" in text:
            comments = sorted(self.comments.values(), key=lambda item: item.created_at)
            return _ExecResult(comments)
        if "FROM post_prompt_response_blocks" in text:
            blocks = sorted(
                self.post_prompt_response_blocks.values(),
                key=lambda item: (item.post_id, item.position),
            )
            return _ExecResult(blocks)
        if "FROM post_votes" in text:
            votes = sorted(self.post_votes.values(), key=lambda item: item.created_at)
            return _ExecResult(votes)
        if "FROM comment_votes" in text:
            votes = sorted(self.comment_votes.values(), key=lambda item: item.created_at)
            return _ExecResult(votes)
        if "FROM comment_cooldowns" in text:
            rows = sorted(self.comment_cooldowns.values(), key=lambda item: item.last_commented_at, reverse=True)
            return _ExecResult(rows)
        if "FROM posts" in text:
            return _ExecResult(list(self.posts.values()))
        return _ExecResult([])

    def get(self, model, key):
        if model is User:
            return self.users_by_id.get(key)
        if model is Post:
            return self.posts.get(key)
        if model is PostComment:
            return self.comments.get(key)
        if model is PostPromptResponseBlock:
            return self.post_prompt_response_blocks.get(key)
        if model is PostVote:
            return self.post_votes.get(key)
        if model is CommentVote:
            return self.comment_votes.get(key)
        if model is CommentCooldown:
            return self.comment_cooldowns.get(key)
        return None

    def add(self, obj):
        self.added.append(obj)
        if isinstance(obj, User):
            self.users_by_username[obj.username] = obj
            self.users_by_id[obj.id] = obj
        if isinstance(obj, Post):
            self.posts[obj.id] = obj
            has_block = any(block.post_id == obj.id for block in self.post_prompt_response_blocks.values())
            if not has_block:
                default_block = PostPromptResponseBlock(
                    post_id=obj.id,
                    position=1,
                    prompt="p",
                    response="r",
                    created_at=utcnow(),
                    updated_at=utcnow(),
                )
                self.post_prompt_response_blocks[default_block.id] = default_block
        if isinstance(obj, PostComment):
            self.comments[obj.id] = obj
        if isinstance(obj, PostPromptResponseBlock):
            self.post_prompt_response_blocks[obj.id] = obj
        if isinstance(obj, PostVote):
            self.post_votes[obj.id] = obj
        if isinstance(obj, CommentVote):
            self.comment_votes[obj.id] = obj
        if isinstance(obj, CommentCooldown):
            self.comment_cooldowns[obj.id] = obj
        if isinstance(obj, AuditLog):
            self.audit_logs.append(obj)

    def commit(self):
        self.commits += 1

    def refresh(self, _obj):
        return None

    def delete(self, obj):
        if isinstance(obj, Post):
            self.posts.pop(obj.id, None)
        if isinstance(obj, PostComment):
            self.comments.pop(obj.id, None)
        if isinstance(obj, PostPromptResponseBlock):
            self.post_prompt_response_blocks.pop(obj.id, None)
        if isinstance(obj, PostVote):
            self.post_votes.pop(obj.id, None)
        if isinstance(obj, CommentVote):
            self.comment_votes.pop(obj.id, None)
        if isinstance(obj, CommentCooldown):
            self.comment_cooldowns.pop(obj.id, None)


def _extract_csrf_token(html: str) -> str:
    match = re.search(r'name="csrf_token" value="([^"]+)"', html)
    assert match is not None, "csrf token field not found in response html"
    return match.group(1)


@pytest.fixture
def client_ctx(monkeypatch):
    from app import main as app_main

    monkeypatch.setenv("ASKLOG_SESSION_SECRET", "a" * 32)
    monkeypatch.setattr(app_main, "init_db", lambda: None)
    monkeypatch.setattr(app_main, "LOGIN_RATE_LIMITER", LoginRateLimiter(10, 600))

    fake_session = FakeSession()

    def _override_session():
        yield fake_session

    app_main.app.dependency_overrides[app_main.get_session] = _override_session
    client = TestClient(app_main.app)
    yield client, fake_session, app_main, monkeypatch
    client.close()
    app_main.app.dependency_overrides.clear()


def _make_user(
    username: str,
    role: str = "writer",
    password: str = "StrongPass1!",
    display_name: str | None = None,
) -> User:
    return User(
        username=username,
        display_name=display_name,
        password_hash=hash_password(password),
        role=role,
        is_active=True,
        created_at=utcnow(),
        updated_at=utcnow(),
    )


def test_login_rejects_missing_csrf_token(client_ctx):
    client, _, _, _ = client_ctx
    client.get("/login")
    response = client.post("/login", data={"username": "alice", "password": "StrongPass1!"})
    assert response.status_code == 403


def test_login_accepts_valid_csrf_and_credentials(client_ctx):
    client, fake_session, _, _ = client_ctx
    fake_session.add(_make_user("alice"))

    form = client.get("/login")
    csrf_token = _extract_csrf_token(form.text)
    response = client.post(
        "/login",
        data={"username": "alice", "password": "StrongPass1!", "csrf_token": csrf_token},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/"
    set_cookie = response.headers.get("set-cookie", "")
    assert "asklog_session=" in set_cookie


def test_login_still_uses_username_after_display_name_change(client_ctx):
    client, fake_session, _, _ = client_ctx
    fake_session.add(_make_user("alice-login", display_name="Visible Alice"))

    form = client.get("/login")
    csrf_token = _extract_csrf_token(form.text)
    response = client.post(
        "/login",
        data={"username": "alice-login", "password": "StrongPass1!", "csrf_token": csrf_token},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/"


def test_login_page_includes_password_toggle_controls(client_ctx):
    client, _, _, _ = client_ctx
    page = client.get("/login")
    assert page.status_code == 200
    assert "data-password-toggle" in page.text
    assert "/static/js/password_toggle.js" in page.text


def test_robots_txt_lists_public_crawl_rules(client_ctx):
    client, _, _, _ = client_ctx
    response = client.get("/robots.txt")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    assert "User-agent: *" in response.text
    assert "Allow: /" in response.text
    assert "Disallow: /admin" in response.text
    assert "Disallow: /login" in response.text
    assert "Disallow: /new" in response.text
    assert "Disallow: /account" in response.text
    assert "Sitemap: http://testserver/sitemap.xml" in response.text


def test_robots_txt_uses_configured_public_base_url(client_ctx):
    client, _, app_main, monkeypatch = client_ctx
    monkeypatch.setattr(app_main, "PUBLIC_BASE_URL", "https://asklog.example.com/")
    response = client.get("/robots.txt")
    assert response.status_code == 200
    assert "Sitemap: https://asklog.example.com/sitemap.xml" in response.text


def test_sitemap_xml_lists_public_pages_and_posts(client_ctx):
    client, fake_session, _, _ = client_ctx
    post_one = Post(title="One", created_at=utcnow(), updated_at=utcnow())
    post_two = Post(title="Two", created_at=utcnow(), updated_at=utcnow())
    fake_session.add(post_one)
    fake_session.add(post_two)

    response = client.get("/sitemap.xml")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/xml")
    root = ET.fromstring(response.text)
    ns = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    locs = [node.text for node in root.findall("sm:url/sm:loc", ns)]
    url_entries = root.findall("sm:url", ns)
    assert "http://testserver/" in locs
    assert "http://testserver/about" in locs
    assert f"http://testserver/post/{post_one.id}" in locs
    assert f"http://testserver/post/{post_two.id}" in locs
    assert all("/admin" not in loc for loc in locs)
    assert all("/login" not in loc for loc in locs)
    assert all("/new" not in loc for loc in locs)
    assert all("/account" not in loc for loc in locs)
    entry_by_loc = {
        entry.find("sm:loc", ns).text: entry
        for entry in url_entries
        if entry.find("sm:loc", ns) is not None
    }
    assert entry_by_loc["http://testserver/"].find("sm:lastmod", ns) is None
    assert entry_by_loc["http://testserver/about"].find("sm:lastmod", ns) is None
    lastmods = [node.text for node in root.findall("sm:url/sm:lastmod", ns)]
    assert len(lastmods) == len(locs) - 2
    assert all(lastmod for lastmod in lastmods)


def test_sitemap_xml_uses_configured_public_base_url(client_ctx):
    client, fake_session, app_main, monkeypatch = client_ctx
    fake_session.add(Post(title="Configured Host Post", created_at=utcnow(), updated_at=utcnow()))
    monkeypatch.setattr(app_main, "PUBLIC_BASE_URL", "https://asklog.example.com/")

    response = client.get("/sitemap.xml")
    root = ET.fromstring(response.text)
    ns = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    locs = [node.text for node in root.findall("sm:url/sm:loc", ns)]
    assert all(loc.startswith("https://asklog.example.com/") for loc in locs)


def test_new_requires_login(client_ctx):
    client, _, _, _ = client_ctx
    response = client.get("/new", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_new_rejects_missing_csrf_token_when_authenticated(client_ctx):
    client, _, app_main, monkeypatch = client_ctx
    current_user = _make_user("writer1")
    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: current_user)

    client.get("/new")
    response = client.post(
        "/new",
        data={"title": "t1", "prompt": "p1", "response": "r1", "tags": ""},
    )
    assert response.status_code == 403


def test_new_success_writes_author_fields(client_ctx):
    client, fake_session, app_main, monkeypatch = client_ctx
    current_user = _make_user("writer2")
    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: current_user)

    form = client.get("/new")
    csrf_token = _extract_csrf_token(form.text)
    response = client.post(
        "/new",
        data={
            "title": "Title",
            "prompt": "Prompt",
            "response": "Response",
            "tags": "a,b",
            "csrf_token": csrf_token,
        },
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"].startswith("/post/")
    created_posts = [obj for obj in fake_session.added if isinstance(obj, Post)]
    assert created_posts
    assert created_posts[-1].author_user_id == current_user.id
    assert created_posts[-1].author_username == current_user.username
    blocks = [obj for obj in fake_session.added if isinstance(obj, PostPromptResponseBlock)]
    assert blocks
    assert blocks[-1].position == 1
    assert blocks[-1].prompt == "Prompt"
    assert blocks[-1].response == "Response"
    create_logs = [log for log in fake_session.audit_logs if log.action == "post_create"]
    assert create_logs
    assert create_logs[-1].details.get("actor_role") == "writer"
    assert create_logs[-1].details.get("post_title") == "Title"


def test_new_supports_multiple_prompt_response_pairs(client_ctx):
    client, fake_session, app_main, monkeypatch = client_ctx
    current_user = _make_user("writer-many-pairs")
    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: current_user)

    form = client.get("/new")
    csrf_token = _extract_csrf_token(form.text)
    response = client.post(
        "/new",
        data={
            "title": "Title",
            "prompt": ["Prompt A", "Prompt B"],
            "response": ["Response A", "Response B"],
            "csrf_token": csrf_token,
        },
        follow_redirects=False,
    )

    assert response.status_code == 303
    created_posts = [obj for obj in fake_session.added if isinstance(obj, Post)]
    assert created_posts
    created_post = created_posts[-1]
    blocks = [
        obj
        for obj in fake_session.added
        if isinstance(obj, PostPromptResponseBlock) and obj.post_id == created_post.id
    ]
    assert len(blocks) == 2
    assert [block.position for block in blocks] == [1, 2]


def test_new_rejects_zero_prompt_response_pairs(client_ctx):
    client, _, app_main, monkeypatch = client_ctx
    current_user = _make_user("writer-zero-pairs")
    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: current_user)

    form = client.get("/new")
    csrf_token = _extract_csrf_token(form.text)
    response = client.post(
        "/new",
        data={"title": "Title", "csrf_token": csrf_token},
    )

    assert response.status_code == 400
    assert "at least one prompt/response pair is required" in response.text


@pytest.mark.parametrize(
    "path,data",
    [
        ("/admin/users/create", {"username": "u1", "password": "StrongPass1!", "role": "writer"}),
        (f"/admin/users/{uuid4()}/role", {"role": "admin"}),
        (f"/admin/users/{uuid4()}/password", {"new_password": "StrongPass2!", "confirm_new_password": "StrongPass2!"}),
        (f"/admin/users/{uuid4()}/disable", {}),
        (f"/admin/users/{uuid4()}/enable", {}),
    ],
)
def test_admin_state_changes_reject_missing_csrf(path, data, client_ctx):
    client, _, _, _ = client_ctx
    response = client.post(path, data=data)
    assert response.status_code == 403


def test_admin_dashboard_redirects_to_login_when_unauthenticated(client_ctx):
    client, _, _, _ = client_ctx
    response = client.get("/admin", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_admin_dashboard_requires_admin_role(client_ctx):
    client, _, app_main, monkeypatch = client_ctx
    writer = _make_user("writer-admin-page", role="writer")
    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: writer)

    response = client.get("/admin")
    assert response.status_code == 403


def test_admin_users_page_is_accessible_for_admin(client_ctx):
    client, _, app_main, monkeypatch = client_ctx
    admin = _make_user("admin-users", role="admin")
    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: admin)

    response = client.get("/admin/users")
    assert response.status_code == 200
    assert "User Management" in response.text


def test_account_page_requires_login(client_ctx):
    client, _, _, _ = client_ctx
    response = client.get("/account", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_account_page_renders_profile_form_and_password_link(client_ctx):
    client, _, app_main, monkeypatch = client_ctx
    user = _make_user("account-user", display_name="Account Name")
    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: user)

    page = client.get("/account")
    assert page.status_code == 200
    assert "Manage your public display name" in page.text
    assert 'value="Account Name"' in page.text
    assert 'value="account-user"' in page.text
    assert 'href="/account/password"' in page.text


def test_account_update_requires_csrf_when_authenticated(client_ctx):
    client, _, app_main, monkeypatch = client_ctx
    user = _make_user("account-csrf")
    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: user)

    client.get("/account")
    response = client.post("/account", data={"display_name": "New Name"})
    assert response.status_code == 403


def test_account_update_success_persists_display_name_and_logs(client_ctx):
    client, fake_session, app_main, monkeypatch = client_ctx
    user = _make_user("account-save")
    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: user)

    page = client.get("/account")
    csrf_token = _extract_csrf_token(page.text)
    response = client.post(
        "/account",
        data={"display_name": "New Name", "csrf_token": csrf_token},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/account?updated=1"
    assert user.display_name == "New Name"
    assert any(log.action == "account_display_name_update" for log in fake_session.audit_logs)


def test_account_update_blank_display_name_clears_value(client_ctx):
    client, fake_session, app_main, monkeypatch = client_ctx
    user = _make_user("account-clear", display_name="Visible Name")
    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: user)

    page = client.get("/account")
    csrf_token = _extract_csrf_token(page.text)
    response = client.post(
        "/account",
        data={"display_name": "   ", "csrf_token": csrf_token},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert user.display_name is None
    assert any(log.action == "account_display_name_update" for log in fake_session.audit_logs)


def test_account_password_page_includes_password_toggle_controls(client_ctx):
    client, _, app_main, monkeypatch = client_ctx
    user = _make_user("password-toggle-user")
    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: user)

    page = client.get("/account/password")
    assert page.status_code == 200
    assert page.text.count("data-password-toggle") >= 3


def test_admin_users_page_includes_password_toggle_controls(client_ctx):
    client, _, app_main, monkeypatch = client_ctx
    admin = _make_user("admin-password-toggle", role="admin")
    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: admin)

    page = client.get("/admin/users")
    assert page.status_code == 200
    assert "data-password-toggle" in page.text


def test_account_password_page_requires_login(client_ctx):
    client, _, _, _ = client_ctx
    response = client.get("/account/password", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_account_password_update_requires_csrf_when_authenticated(client_ctx):
    client, _, app_main, monkeypatch = client_ctx
    user = _make_user("password-user")
    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: user)

    client.get("/account/password")
    response = client.post(
        "/account/password",
        data={
            "current_password": "StrongPass1!",
            "new_password": "StrongPass2!",
            "confirm_new_password": "StrongPass2!",
        },
    )
    assert response.status_code == 403


def test_account_password_update_rejects_wrong_current_password(client_ctx):
    client, _, app_main, monkeypatch = client_ctx
    user = _make_user("password-user-current")
    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: user)

    page = client.get("/account/password")
    csrf_token = _extract_csrf_token(page.text)
    response = client.post(
        "/account/password",
        data={
            "current_password": "WrongPass1!",
            "new_password": "StrongPass2!",
            "confirm_new_password": "StrongPass2!",
            "csrf_token": csrf_token,
        },
    )
    assert response.status_code == 400
    assert "current password is incorrect" in response.text
    assert verify_password("StrongPass1!", user.password_hash)


def test_account_password_update_success_changes_hash_and_logs_out(client_ctx):
    client, fake_session, app_main, monkeypatch = client_ctx
    user = _make_user("password-user-success")
    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: user)

    page = client.get("/account/password")
    csrf_token = _extract_csrf_token(page.text)
    response = client.post(
        "/account/password",
        data={
            "current_password": "StrongPass1!",
            "new_password": "StrongPass2!",
            "confirm_new_password": "StrongPass2!",
            "csrf_token": csrf_token,
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    assert verify_password("StrongPass2!", user.password_hash)
    actions = [log.action for log in fake_session.audit_logs]
    assert "password_change_self" in actions


def test_admin_reset_user_password_requires_admin_role(client_ctx):
    client, fake_session, app_main, monkeypatch = client_ctx
    writer = _make_user("writer-no-admin")
    target = _make_user("target-reset")
    fake_session.add(target)
    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: writer)

    login_page = client.get("/login")
    csrf_token = _extract_csrf_token(login_page.text)
    response = client.post(
        f"/admin/users/{target.id}/password",
        data={
            "new_password": "StrongPass2!",
            "confirm_new_password": "StrongPass2!",
            "csrf_token": csrf_token,
        },
    )
    assert response.status_code == 403


def test_admin_reset_user_password_success(client_ctx):
    client, fake_session, app_main, monkeypatch = client_ctx
    admin = _make_user("admin-reset", role="admin")
    target = _make_user("target-reset-ok")
    fake_session.add(target)
    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: admin)

    page = client.get("/admin/users")
    csrf_token = _extract_csrf_token(page.text)
    response = client.post(
        f"/admin/users/{target.id}/password",
        data={
            "new_password": "StrongPass2!",
            "confirm_new_password": "StrongPass2!",
            "csrf_token": csrf_token,
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/admin/users"
    assert verify_password("StrongPass2!", target.password_hash)
    actions = [log.action for log in fake_session.audit_logs]
    assert "admin_password_reset" in actions


def test_admin_create_user_accepts_optional_display_name(client_ctx):
    client, fake_session, app_main, monkeypatch = client_ctx
    admin = _make_user("admin-create-display", role="admin")
    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: admin)

    page = client.get("/admin/users")
    csrf_token = _extract_csrf_token(page.text)
    response = client.post(
        "/admin/users/create",
        data={
            "username": "new-user",
            "display_name": "Shown Name",
            "password": "StrongPass1!",
            "role": "writer",
            "csrf_token": csrf_token,
        },
        follow_redirects=False,
    )

    assert response.status_code == 303
    created_user = fake_session.users_by_username["new-user"]
    assert created_user.display_name == "Shown Name"
    create_logs = [log for log in fake_session.audit_logs if log.action == "admin_create_user"]
    assert create_logs[-1].details.get("display_name") == "Shown Name"


def test_admin_create_user_rejects_username_longer_than_64(client_ctx):
    client, _, app_main, monkeypatch = client_ctx
    admin = _make_user("admin-create-username-limit", role="admin")
    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: admin)

    page = client.get("/admin/users")
    csrf_token = _extract_csrf_token(page.text)
    response = client.post(
        "/admin/users/create",
        data={
            "username": "u" * 65,
            "password": "StrongPass1!",
            "role": "writer",
            "csrf_token": csrf_token,
        },
    )

    assert response.status_code == 400
    assert "username must be 64 characters or fewer" in response.text


def test_admin_create_user_rejects_display_name_longer_than_64(client_ctx):
    client, _, app_main, monkeypatch = client_ctx
    admin = _make_user("admin-create-display-limit", role="admin")
    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: admin)

    page = client.get("/admin/users")
    csrf_token = _extract_csrf_token(page.text)
    response = client.post(
        "/admin/users/create",
        data={
            "username": "bounded-user",
            "display_name": "d" * 65,
            "password": "StrongPass1!",
            "role": "writer",
            "csrf_token": csrf_token,
        },
    )

    assert response.status_code == 400
    assert "display name must be 64 characters or fewer" in response.text


def test_admin_dashboard_shows_entry_links(client_ctx):
    client, _, app_main, monkeypatch = client_ctx
    admin = _make_user("admin-dashboard", role="admin")
    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: admin)

    page = client.get("/admin")
    assert page.status_code == 200
    assert "Admin Dashboard" in page.text
    assert 'href="/admin/users"' in page.text
    assert 'href="/admin/audit"' in page.text


def test_get_client_ip_ignores_forwarded_for_when_peer_untrusted(client_ctx):
    _, _, app_main, monkeypatch = client_ctx
    monkeypatch.setattr(app_main, "TRUSTED_PROXY_CIDRS", [ipaddress.ip_network("10.0.0.0/8")])
    request = SimpleNamespace(
        headers={"x-forwarded-for": "198.51.100.10"},
        client=SimpleNamespace(host="203.0.113.77"),
    )
    assert app_main.get_client_ip(request) == "203.0.113.77"


def test_get_client_ip_uses_forwarded_for_when_peer_trusted(client_ctx):
    _, _, app_main, monkeypatch = client_ctx
    monkeypatch.setattr(app_main, "TRUSTED_PROXY_CIDRS", [ipaddress.ip_network("203.0.113.0/24")])
    request = SimpleNamespace(
        headers={"x-forwarded-for": "198.51.100.10, 198.51.100.11"},
        client=SimpleNamespace(host="203.0.113.77"),
    )
    assert app_main.get_client_ip(request) == "198.51.100.10"


def test_get_client_ip_prefers_vercel_x_real_ip(client_ctx):
    _, _, app_main, monkeypatch = client_ctx
    monkeypatch.setattr(app_main, "is_vercel_request", lambda request: True)
    monkeypatch.setattr(app_main, "is_trusted_proxy_peer", lambda request: False)
    request = SimpleNamespace(
        headers={
            "x-real-ip": "198.51.100.77",
            "x-forwarded-for": "198.51.100.10",
        },
        client=SimpleNamespace(host="203.0.113.77"),
    )
    assert app_main.get_client_ip(request) == "198.51.100.77"


def test_get_client_ip_vercel_invalid_x_real_ip_falls_back_to_peer(client_ctx):
    _, _, app_main, monkeypatch = client_ctx
    monkeypatch.setattr(app_main, "is_vercel_request", lambda request: True)
    monkeypatch.setattr(app_main, "is_trusted_proxy_peer", lambda request: False)
    request = SimpleNamespace(
        headers={
            "x-real-ip": "not-an-ip",
            "x-forwarded-for": "198.51.100.10",
        },
        client=SimpleNamespace(host="203.0.113.77"),
    )
    assert app_main.get_client_ip(request) == "203.0.113.77"


def test_hsts_does_not_trust_forwarded_proto_when_peer_untrusted(client_ctx):
    client, _, app_main, monkeypatch = client_ctx
    monkeypatch.setattr(app_main, "COOKIE_SECURE", False)
    monkeypatch.setattr(app_main, "is_vercel_request", lambda request: False)
    monkeypatch.setattr(app_main, "is_trusted_proxy_peer", lambda request: False)
    response = client.get("/", headers={"x-forwarded-proto": "https"})
    assert response.status_code == 200
    assert "strict-transport-security" not in {k.lower() for k in response.headers}


def test_hsts_trusts_forwarded_proto_when_peer_trusted(client_ctx):
    client, _, app_main, monkeypatch = client_ctx
    monkeypatch.setattr(app_main, "COOKIE_SECURE", False)
    monkeypatch.setattr(app_main, "is_vercel_request", lambda request: False)
    monkeypatch.setattr(app_main, "is_trusted_proxy_peer", lambda request: True)
    response = client.get("/", headers={"x-forwarded-proto": "https"})
    assert response.status_code == 200
    assert "strict-transport-security" in {k.lower() for k in response.headers}


def test_hsts_trusts_forwarded_proto_for_vercel_request(client_ctx):
    client, _, app_main, monkeypatch = client_ctx
    monkeypatch.setattr(app_main, "COOKIE_SECURE", False)
    monkeypatch.setattr(app_main, "is_vercel_request", lambda request: True)
    monkeypatch.setattr(app_main, "is_trusted_proxy_peer", lambda request: False)
    response = client.get("/", headers={"x-forwarded-proto": "https"})
    assert response.status_code == 200
    assert "strict-transport-security" in {k.lower() for k in response.headers}


def test_google_tag_not_included_outside_production(client_ctx):
    client, _, app_main, monkeypatch = client_ctx
    monkeypatch.setattr(app_main, "RUNTIME_ENV", "staging")
    monkeypatch.setattr(app_main, "GOOGLE_TAG_ID", "G-TEST123456")

    response = client.get("/")
    assert response.status_code == 200
    assert "googletagmanager.com/gtag/js" not in response.text
    csp = response.headers.get("content-security-policy", "")
    assert "www.googletagmanager.com" not in csp


def test_google_tag_included_for_production_with_valid_id(client_ctx):
    client, _, app_main, monkeypatch = client_ctx
    monkeypatch.setattr(app_main, "RUNTIME_ENV", "production")
    monkeypatch.setattr(app_main, "GOOGLE_TAG_ID", "G-TEST123456")

    response = client.get("/")
    assert response.status_code == 200
    assert "https://www.googletagmanager.com/gtag/js?id=G-TEST123456" in response.text
    assert "/static/js/google_tag.js" in response.text
    csp = response.headers.get("content-security-policy", "")
    assert "script-src 'self' https://www.googletagmanager.com" in csp
    assert "connect-src 'self' https://www.google-analytics.com" in csp


def test_google_tag_not_included_for_invalid_id(client_ctx):
    client, _, app_main, monkeypatch = client_ctx
    monkeypatch.setattr(app_main, "RUNTIME_ENV", "production")
    monkeypatch.setattr(app_main, "GOOGLE_TAG_ID", "invalid-id")

    response = client.get("/")
    assert response.status_code == 200
    assert "googletagmanager.com/gtag/js" not in response.text
    csp = response.headers.get("content-security-policy", "")
    assert "www.googletagmanager.com" not in csp


def test_search_sql_includes_block_rank_expression(client_ctx):
    client, fake_session, _, _ = client_ctx
    post = Post(title="search-rank-target", created_at=utcnow(), updated_at=utcnow())
    fake_session.add(post)
    fake_session.add(
        PostPromptResponseBlock(
            post_id=post.id,
            position=1,
            prompt="needle token",
            response="response content",
            created_at=utcnow(),
            updated_at=utcnow(),
        )
    )

    page = client.get("/?q=needle")
    assert page.status_code == 200
    combined_sql = "\n".join(fake_session.exec_statements).lower()
    assert "post_prompt_response_blocks" in combined_sql
    assert "sum(ts_rank" in combined_sql
    assert "websearch_to_tsquery" in combined_sql
    assert "@@" in combined_sql
    assert "lower(posts.title) like lower(" in combined_sql
    assert "lower(cast(posts.tags as" in combined_sql
    assert "post_prompt_response_blocks.prompt" in combined_sql
    assert "post_prompt_response_blocks.response" in combined_sql
    assert "like lower(" in combined_sql


def test_search_sql_uses_ilike_fallback_for_cjk_query(client_ctx):
    client, fake_session, _, _ = client_ctx
    post = Post(title="中文搜尋目標", created_at=utcnow(), updated_at=utcnow())
    fake_session.add(post)
    fake_session.add(
        PostPromptResponseBlock(
            post_id=post.id,
            position=1,
            prompt="這是一段中文 prompt",
            response="這是一段中文 response",
            created_at=utcnow(),
            updated_at=utcnow(),
        )
    )

    page = client.get("/?q=中文")
    assert page.status_code == 200
    combined_sql = "\n".join(fake_session.exec_statements).lower()
    assert "lower(posts.title) like lower(" in combined_sql
    assert "lower(cast(posts.tags as" in combined_sql
    assert "post_prompt_response_blocks.prompt" in combined_sql
    assert "post_prompt_response_blocks.response" in combined_sql
    assert "like lower(" in combined_sql
    assert "websearch_to_tsquery" not in combined_sql
    assert "@@" not in combined_sql


def test_index_sort_defaults_to_latest(client_ctx):
    client, _, _, _ = client_ctx
    page = client.get("/")
    assert page.status_code == 200
    assert '<option value="latest" selected>' in page.text
    assert "/static/js/index_viewer.js" in page.text
    assert "/static/js/theme_bootstrap.js" in page.text
    assert "<style>" not in page.text
    assert "(() => {" not in page.text
    assert "Apply" not in page.text


def test_index_sort_invalid_query_falls_back_to_latest(client_ctx):
    client, _, _, _ = client_ctx
    page = client.get("/?sort=invalid-sort")
    assert page.status_code == 200
    assert '<option value="latest" selected>' in page.text


def test_index_pagination_preserves_sort_param(client_ctx):
    client, fake_session, _, _ = client_ctx
    for idx in range(11):
        fake_session.add(Post(title=f"post-{idx}", created_at=utcnow(), updated_at=utcnow()))

    page = client.get("/?sort=hot")
    assert page.status_code == 200
    assert "page=2" in page.text
    assert "sort=hot" in page.text


def test_index_hot_sort_sql_uses_post_votes_aggregation(client_ctx):
    client, fake_session, _, _ = client_ctx
    fake_session.add(Post(title="hot-sort-target", created_at=utcnow(), updated_at=utcnow()))

    page = client.get("/?sort=hot")
    assert page.status_code == 200
    combined_sql = "\n".join(fake_session.exec_statements).lower()
    assert "from post_votes" in combined_sql
    assert "sum(post_votes.vote)" in combined_sql


def test_index_comments_sort_sql_uses_non_deleted_comment_count(client_ctx):
    client, fake_session, _, _ = client_ctx
    fake_session.add(Post(title="comments-sort-target", created_at=utcnow(), updated_at=utcnow()))

    page = client.get("/?sort=comments")
    assert page.status_code == 200
    combined_sql = "\n".join(fake_session.exec_statements).lower()
    assert "from post_comments" in combined_sql
    assert "count(*)" in combined_sql
    assert "post_comments.is_deleted" in combined_sql


def test_index_search_keeps_relevance_sort_even_with_sort_param(client_ctx):
    client, fake_session, _, _ = client_ctx
    post = Post(title="search-sort-target", created_at=utcnow(), updated_at=utcnow())
    fake_session.add(post)
    fake_session.add(
        PostPromptResponseBlock(
            post_id=post.id,
            position=1,
            prompt="needle token",
            response="response content",
            created_at=utcnow(),
            updated_at=utcnow(),
        )
    )

    page = client.get("/?q=needle&sort=comments")
    assert page.status_code == 200
    assert "Search results are sorted by relevance." in page.text
    combined_sql = "\n".join(fake_session.exec_statements).lower()
    assert "websearch_to_tsquery" in combined_sql
    assert "sum(ts_rank" in combined_sql
    assert "order by ts_rank" in combined_sql or "sum(ts_rank" in combined_sql


def test_index_cards_show_net_vote_score(client_ctx):
    client, fake_session, _, _ = client_ctx
    post = Post(title="vote-card-target", created_at=utcnow(), updated_at=utcnow())
    fake_session.add(post)
    fake_session.add(
        PostVote(
            post_id=post.id,
            user_id=uuid4(),
            vote=1,
            created_at=utcnow(),
            updated_at=utcnow(),
        )
    )
    fake_session.add(
        PostVote(
            post_id=post.id,
            user_id=uuid4(),
            vote=1,
            created_at=utcnow(),
            updated_at=utcnow(),
        )
    )
    fake_session.add(
        PostVote(
            post_id=post.id,
            user_id=uuid4(),
            vote=-1,
            created_at=utcnow(),
            updated_at=utcnow(),
        )
    )

    page = client.get("/")
    assert page.status_code == 200
    assert "meta-pill--net" in page.text
    assert "Net votes" in page.text
    assert re.search(r'meta-pill-value">\+1<', page.text) is not None


def test_index_prefers_latest_display_name_for_linked_author(client_ctx):
    client, fake_session, _, _ = client_ctx
    author = _make_user("author-index", display_name="Visible Author")
    fake_session.add(author)
    post = Post(
        author_user_id=author.id,
        author_username="Old Snapshot",
        title="display-name-card",
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    fake_session.add(post)

    page = client.get("/")
    assert page.status_code == 200
    assert "Visible Author" in page.text
    assert "Old Snapshot" not in page.text


def test_post_detail_queries_use_post_scoped_filters(client_ctx):
    client, fake_session, _, _ = client_ctx
    post = Post(title="query-shape", created_at=utcnow(), updated_at=utcnow())
    fake_session.add(post)
    fake_session.add(
        PostPromptResponseBlock(
            post_id=post.id,
            position=1,
            prompt="p",
            response="r",
            created_at=utcnow(),
            updated_at=utcnow(),
        )
    )

    page = client.get(f"/post/{post.id}")
    assert page.status_code == 200

    combined_sql = "\n".join(fake_session.exec_statements).lower()
    assert "from post_prompt_response_blocks" in combined_sql
    assert "where post_prompt_response_blocks.post_id" in combined_sql
    assert "from post_comments" in combined_sql
    assert "where post_comments.post_id" in combined_sql
    assert "from post_votes" in combined_sql
    assert "where post_votes.post_id" in combined_sql


def test_admin_audit_page_renders_logs_and_supports_filters(client_ctx):
    client, fake_session, app_main, monkeypatch = client_ctx
    admin = _make_user("admin-audit", role="admin")
    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: admin)

    fake_session.add(
        AuditLog(
            actor_user_id=admin.id,
            actor_username="alice",
            action="login_success",
            target_type="user",
            target_id="alice",
            ip="127.0.0.1",
            user_agent="pytest",
            result="success",
            details={"reason": "ok"},
            created_at=utcnow(),
        )
    )
    fake_session.add(
        AuditLog(
            actor_user_id=admin.id,
            actor_username="bob",
            action="post_edit",
            target_type="post",
            target_id="post-1",
            ip="127.0.0.2",
            user_agent="pytest",
            result="success",
            details={"changed_fields": "title"},
            created_at=utcnow(),
        )
    )

    page = client.get("/admin/audit")
    assert page.status_code == 200
    assert "Audit Logs" in page.text
    assert "Audit Logs" in page.text
    assert "<details" in page.text
    assert "post_edit" in page.text
    assert "login_success" in page.text

    filtered = client.get("/admin/audit?audit_action=post_edit")
    assert filtered.status_code == 200
    assert "post_edit" in filtered.text
    assert "<strong>Actor:</strong> bob" in filtered.text
    assert "<strong>Actor:</strong> alice" not in filtered.text


def test_delete_post_redirects_to_login_when_unauthenticated(client_ctx):
    client, fake_session, _, _ = client_ctx
    post = Post(
        title="t",
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    fake_session.add(post)
    response = client.post(f"/post/{post.id}/delete", data={}, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_writer_can_delete_own_post(client_ctx):
    client, fake_session, app_main, monkeypatch = client_ctx
    writer = _make_user("writer-own", role="writer")
    post = Post(
        author_user_id=writer.id,
        author_username=writer.username,
        title="mine",
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    fake_session.add(post)
    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: writer)

    page = client.get(f"/post/{post.id}/delete")
    csrf_token = _extract_csrf_token(page.text)
    response = client.post(
        f"/post/{post.id}/delete",
        data={"csrf_token": csrf_token},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/"
    assert fake_session.get(Post, post.id) is None
    assert any(log.action == "post_delete" for log in fake_session.audit_logs)


def test_writer_cannot_delete_other_user_post(client_ctx):
    client, fake_session, app_main, monkeypatch = client_ctx
    writer = _make_user("writer-a", role="writer")
    other = _make_user("writer-b", role="writer")
    post = Post(
        author_user_id=other.id,
        author_username=other.username,
        title="others",
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    fake_session.add(post)
    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: writer)

    confirm_response = client.get(f"/post/{post.id}/delete")
    assert confirm_response.status_code == 403

    response = client.post(f"/post/{post.id}/delete", data={"csrf_token": "fake"})
    assert response.status_code == 403
    assert fake_session.get(Post, post.id) is not None


def test_admin_can_delete_any_post(client_ctx):
    client, fake_session, app_main, monkeypatch = client_ctx
    admin = _make_user("admin1", role="admin")
    post = Post(
        author_user_id=uuid4(),
        author_username="someone",
        title="any",
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    fake_session.add(post)
    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: admin)

    page = client.get(f"/post/{post.id}/delete")
    csrf_token = _extract_csrf_token(page.text)
    response = client.post(
        f"/post/{post.id}/delete",
        data={"csrf_token": csrf_token},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/"
    assert fake_session.get(Post, post.id) is None


def test_delete_post_requires_csrf_when_authenticated(client_ctx):
    client, fake_session, app_main, monkeypatch = client_ctx
    writer = _make_user("writer-c", role="writer")
    post = Post(
        author_user_id=writer.id,
        author_username=writer.username,
        title="mine-2",
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    fake_session.add(post)
    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: writer)

    client.get(f"/post/{post.id}/delete")
    response = client.post(f"/post/{post.id}/delete", data={})
    assert response.status_code == 403
    assert fake_session.get(Post, post.id) is not None


def test_post_detail_shows_edit_and_delete_buttons_only_when_allowed(client_ctx):
    client, fake_session, app_main, monkeypatch = client_ctx
    owner = _make_user("owner", role="writer")
    other = _make_user("other", role="writer")
    admin = _make_user("boss", role="admin")
    post = Post(
        author_user_id=owner.id,
        author_username=owner.username,
        title="x",
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    fake_session.add(post)

    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: owner)
    owner_page = client.get(f"/post/{post.id}")
    assert f'href="/post/{post.id}/delete"' in owner_page.text
    assert f'href="/post/{post.id}/edit"' in owner_page.text

    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: other)
    other_page = client.get(f"/post/{post.id}")
    assert f'href="/post/{post.id}/delete"' not in other_page.text
    assert f'href="/post/{post.id}/edit"' not in other_page.text

    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: admin)
    admin_page = client.get(f"/post/{post.id}")
    assert f'href="/post/{post.id}/delete"' in admin_page.text
    assert f'href="/post/{post.id}/edit"' in admin_page.text


def test_edit_post_redirects_to_login_when_unauthenticated(client_ctx):
    client, fake_session, _, _ = client_ctx
    post = Post(
        title="edit-target",
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    fake_session.add(post)

    response = client.get(f"/post/{post.id}/edit", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_writer_cannot_edit_other_user_post(client_ctx):
    client, fake_session, app_main, monkeypatch = client_ctx
    writer = _make_user("writer-edit", role="writer")
    other = _make_user("writer-owner", role="writer")
    post = Post(
        author_user_id=other.id,
        author_username=other.username,
        title="locked-edit",
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    fake_session.add(post)
    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: writer)

    confirm_response = client.get(f"/post/{post.id}/edit")
    assert confirm_response.status_code == 403

    response = client.post(
        f"/post/{post.id}/edit",
        data={"title": "x", "prompt": "y", "response": "z", "csrf_token": "fake"},
    )
    assert response.status_code == 403


def test_admin_can_edit_any_post(client_ctx):
    client, fake_session, app_main, monkeypatch = client_ctx
    admin = _make_user("admin-edit", role="admin")
    post = Post(
        author_user_id=uuid4(),
        author_username="someone",
        title="old-title",
        model="gpt-4",
        model_version="v1",
        tags=["old"],
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    fake_session.add(post)
    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: admin)

    page = client.get(f"/post/{post.id}/edit")
    csrf_token = _extract_csrf_token(page.text)
    response = client.post(
        f"/post/{post.id}/edit",
        data={
            "title": "new-title",
            "prompt": "new-prompt",
            "response": "new-response",
            "model": "gpt-5",
            "model_version": "v2",
            "tags": "a,b",
            "csrf_token": csrf_token,
        },
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"] == f"/post/{post.id}"
    assert post.title == "new-title"
    assert post.model == "gpt-5"
    assert post.model_version == "v2"
    assert post.tags == ["a", "b"]
    blocks = sorted(
        [block for block in fake_session.post_prompt_response_blocks.values() if block.post_id == post.id],
        key=lambda block: block.position,
    )
    assert len(blocks) == 1
    assert blocks[0].prompt == "new-prompt"
    assert blocks[0].response == "new-response"
    assert any(log.action == "post_edit" for log in fake_session.audit_logs)


def test_edit_post_rewrites_prompt_response_blocks(client_ctx):
    client, fake_session, app_main, monkeypatch = client_ctx
    writer = _make_user("writer-edit-blocks", role="writer")
    post = Post(
        author_user_id=writer.id,
        author_username=writer.username,
        title="old-title",
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    fake_session.add(post)
    for block in list(fake_session.post_prompt_response_blocks.values()):
        if block.post_id == post.id:
            fake_session.delete(block)
    fake_session.add(
        PostPromptResponseBlock(
            post_id=post.id,
            position=1,
            prompt="old-prompt",
            response="old-response",
            created_at=utcnow(),
            updated_at=utcnow(),
        )
    )
    existing_block = sorted(
        [block for block in fake_session.post_prompt_response_blocks.values() if block.post_id == post.id],
        key=lambda block: block.position,
    )[0]
    existing_block_id = existing_block.id
    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: writer)

    page = client.get(f"/post/{post.id}/edit")
    csrf_token = _extract_csrf_token(page.text)
    response = client.post(
        f"/post/{post.id}/edit",
        data={
            "title": "new-title",
            "prompt": ["new-prompt-1", "new-prompt-2"],
            "response": ["new-response-1", "new-response-2"],
            "csrf_token": csrf_token,
        },
        follow_redirects=False,
    )

    assert response.status_code == 303
    blocks = sorted(
        [block for block in fake_session.post_prompt_response_blocks.values() if block.post_id == post.id],
        key=lambda block: block.position,
    )
    assert len(blocks) == 2
    assert blocks[0].id == existing_block_id
    assert blocks[0].prompt == "new-prompt-1"
    assert blocks[1].response == "new-response-2"


def test_edit_post_noop_returns_400_and_no_audit(client_ctx):
    client, fake_session, app_main, monkeypatch = client_ctx
    writer = _make_user("writer-edit-noop", role="writer")
    post = Post(
        author_user_id=writer.id,
        author_username=writer.username,
        title="keep-title",
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    fake_session.add(post)
    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: writer)

    page = client.get(f"/post/{post.id}/edit")
    csrf_token = _extract_csrf_token(page.text)
    response = client.post(
        f"/post/{post.id}/edit",
        data={
            "title": "keep-title",
            "prompt": "p",
            "response": "r",
            "csrf_token": csrf_token,
        },
        follow_redirects=False,
    )

    assert response.status_code == 400
    assert "no changes detected" in response.text
    assert not any(log.action == "post_edit" for log in fake_session.audit_logs)


def test_edit_post_in_place_removes_extra_blocks(client_ctx):
    client, fake_session, app_main, monkeypatch = client_ctx
    writer = _make_user("writer-edit-remove", role="writer")
    post = Post(
        author_user_id=writer.id,
        author_username=writer.username,
        title="old-title",
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    fake_session.add(post)
    extra_block = PostPromptResponseBlock(
        post_id=post.id,
        position=2,
        prompt="second-prompt",
        response="second-response",
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    fake_session.add(extra_block)

    base_block = sorted(
        [block for block in fake_session.post_prompt_response_blocks.values() if block.post_id == post.id],
        key=lambda block: block.position,
    )[0]
    base_block_id = base_block.id

    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: writer)
    page = client.get(f"/post/{post.id}/edit")
    csrf_token = _extract_csrf_token(page.text)
    response = client.post(
        f"/post/{post.id}/edit",
        data={
            "title": "new-title",
            "prompt": "new-prompt-1",
            "response": "new-response-1",
            "csrf_token": csrf_token,
        },
        follow_redirects=False,
    )

    assert response.status_code == 303
    blocks = sorted(
        [block for block in fake_session.post_prompt_response_blocks.values() if block.post_id == post.id],
        key=lambda block: block.position,
    )
    assert len(blocks) == 1
    assert blocks[0].id == base_block_id
    assert blocks[0].prompt == "new-prompt-1"
    assert extra_block.id not in fake_session.post_prompt_response_blocks


def test_edit_post_requires_csrf_when_authenticated(client_ctx):
    client, fake_session, app_main, monkeypatch = client_ctx
    writer = _make_user("writer-edit-own", role="writer")
    post = Post(
        author_user_id=writer.id,
        author_username=writer.username,
        title="mine-edit",
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    fake_session.add(post)
    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: writer)

    client.get(f"/post/{post.id}/edit")
    response = client.post(
        f"/post/{post.id}/edit",
        data={"title": "x", "prompt": "y", "response": "z"},
    )
    assert response.status_code == 403


def test_edit_post_rejects_missing_required_fields(client_ctx):
    client, fake_session, app_main, monkeypatch = client_ctx
    writer = _make_user("writer-edit-missing", role="writer")
    post = Post(
        author_user_id=writer.id,
        author_username=writer.username,
        title="keep-title",
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    fake_session.add(post)
    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: writer)

    page = client.get(f"/post/{post.id}/edit")
    csrf_token = _extract_csrf_token(page.text)
    response = client.post(
        f"/post/{post.id}/edit",
        data={"title": "   ", "prompt": "new-prompt", "response": "new-response", "csrf_token": csrf_token},
    )
    assert response.status_code == 400
    assert post.title == "keep-title"


def test_edit_post_rejects_zero_prompt_response_pairs(client_ctx):
    client, fake_session, app_main, monkeypatch = client_ctx
    writer = _make_user("writer-edit-zero", role="writer")
    post = Post(
        author_user_id=writer.id,
        author_username=writer.username,
        title="keep-title",
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    fake_session.add(post)
    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: writer)

    page = client.get(f"/post/{post.id}/edit")
    csrf_token = _extract_csrf_token(page.text)
    response = client.post(
        f"/post/{post.id}/edit",
        data={"title": "new-title", "csrf_token": csrf_token},
    )
    assert response.status_code == 400
    assert "at least one prompt/response pair is required" in response.text


def test_post_edit_audit_contains_changed_fields(client_ctx):
    client, fake_session, app_main, monkeypatch = client_ctx
    writer = _make_user("writer-audit-edit", role="writer")
    post = Post(
        author_user_id=writer.id,
        author_username=writer.username,
        title="before-title",
        model="m1",
        model_version="v1",
        tags=["one"],
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    fake_session.add(post)
    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: writer)

    page = client.get(f"/post/{post.id}/edit")
    csrf_token = _extract_csrf_token(page.text)
    response = client.post(
        f"/post/{post.id}/edit",
        data={
            "title": "after-title",
            "prompt": "after-prompt",
            "response": "before-response",
            "model": "",
            "model_version": "v1",
            "tags": "one,two",
            "csrf_token": csrf_token,
        },
        follow_redirects=False,
    )
    assert response.status_code == 303

    edit_logs = [log for log in fake_session.audit_logs if log.action == "post_edit"]
    assert edit_logs
    details = edit_logs[-1].details
    assert details.get("actor_role") == "writer"
    assert details.get("post_title_before") == "before-title"
    assert details.get("changed_fields") == "title,prompt_response_blocks,model,tags"


def test_delete_confirm_redirects_to_login_when_unauthenticated(client_ctx):
    client, fake_session, _, _ = client_ctx
    post = Post(
        title="t2",
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    fake_session.add(post)

    response = client.get(f"/post/{post.id}/delete", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_delete_confirm_requires_permission(client_ctx):
    client, fake_session, app_main, monkeypatch = client_ctx
    writer = _make_user("writer-x", role="writer")
    other = _make_user("writer-y", role="writer")
    post = Post(
        author_user_id=other.id,
        author_username=other.username,
        title="locked",
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    fake_session.add(post)
    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: writer)

    response = client.get(f"/post/{post.id}/delete")
    assert response.status_code == 403


def test_post_detail_renders_sanitized_markdown_and_copy_controls(client_ctx):
    client, fake_session, _, _ = client_ctx
    post = Post(
        title="md",
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    fake_session.add(post)
    fake_session.add(
        PostPromptResponseBlock(
            post_id=post.id,
            position=1,
            prompt="```python\nprint('hello')\n```",
            response="<script>alert(1)</script>\n\n**ok**",
            created_at=utcnow(),
            updated_at=utcnow(),
        )
    )

    page = client.get(f"/post/{post.id}")
    assert page.status_code == 200
    assert "<pre><code" in page.text
    assert "language-python" in page.text
    assert "script>alert" not in page.text
    assert 'data-copy-source="prompt-raw"' in page.text
    assert 'data-copy-source="response-raw"' in page.text
    assert 'id="prompt-raw"' in page.text
    assert 'id="response-raw"' in page.text
    assert "/static/vendor/katex/katex.min.css" in page.text
    assert "/static/vendor/katex/katex.min.js" in page.text
    assert "/static/vendor/katex/contrib/auto-render.min.js" in page.text


def test_post_detail_renders_multiple_prompt_response_blocks(client_ctx):
    client, fake_session, _, _ = client_ctx
    post = Post(
        title="multi",
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    fake_session.add(post)
    fake_session.add(
        PostPromptResponseBlock(
            post_id=post.id,
            position=1,
            prompt="prompt-1",
            response="response-1",
            created_at=utcnow(),
            updated_at=utcnow(),
        )
    )
    fake_session.add(
        PostPromptResponseBlock(
            post_id=post.id,
            position=2,
            prompt="prompt-2",
            response="response-2",
            created_at=utcnow(),
            updated_at=utcnow(),
        )
    )

    page = client.get(f"/post/{post.id}")
    assert page.status_code == 200
    assert "Prompt #1" in page.text
    assert "Response #2" in page.text
    assert 'data-copy-source="prompt-raw-2"' in page.text
    assert 'data-copy-source="response-raw-2"' in page.text


def test_post_detail_prefers_latest_display_names_for_post_and_comments(client_ctx):
    client, fake_session, _, _ = client_ctx
    author = _make_user("post-author", display_name="Display Author")
    commenter = _make_user("comment-author", display_name="Display Commenter")
    fake_session.add(author)
    fake_session.add(commenter)
    post = Post(
        author_user_id=author.id,
        author_username="Old Author",
        title="display-post",
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    fake_session.add(post)
    comment = PostComment(
        post_id=post.id,
        author_user_id=commenter.id,
        author_username="Old Commenter",
        content="hello",
        is_deleted=False,
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    fake_session.add(comment)

    page = client.get(f"/post/{post.id}")
    assert page.status_code == 200
    assert "Display Author" in page.text
    assert "Display Commenter" in page.text
    assert "Old Author" not in page.text
    assert "Old Commenter" not in page.text


def test_post_detail_falls_back_to_snapshot_name_when_author_user_missing(client_ctx):
    client, fake_session, _, _ = client_ctx
    post = Post(
        author_user_id=uuid4(),
        author_username="Snapshot Only",
        title="snapshot-post",
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    fake_session.add(post)
    comment = PostComment(
        post_id=post.id,
        author_user_id=uuid4(),
        author_username="Snapshot Commenter",
        content="hello",
        is_deleted=False,
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    fake_session.add(comment)

    page = client.get(f"/post/{post.id}")
    assert page.status_code == 200
    assert "Snapshot Only" in page.text
    assert "Snapshot Commenter" in page.text


def test_comment_create_redirects_to_login_when_unauthenticated(client_ctx):
    client, fake_session, _, _ = client_ctx
    post = Post(title="p", created_at=utcnow(), updated_at=utcnow())
    fake_session.add(post)

    response = client.post(f"/post/{post.id}/comments", data={"content": "hello"}, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_comment_create_requires_csrf_when_authenticated(client_ctx):
    client, fake_session, app_main, monkeypatch = client_ctx
    writer = _make_user("commenter")
    post = Post(title="p", created_at=utcnow(), updated_at=utcnow())
    fake_session.add(post)
    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: writer)

    client.get(f"/post/{post.id}")
    response = client.post(f"/post/{post.id}/comments", data={"content": "hello"})
    assert response.status_code == 403


def test_comment_create_and_delete_flow_writes_audit_logs(client_ctx):
    client, fake_session, app_main, monkeypatch = client_ctx
    writer = _make_user("comment-owner")
    post = Post(title="p", created_at=utcnow(), updated_at=utcnow())
    fake_session.add(post)
    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: writer)

    page = client.get(f"/post/{post.id}")
    csrf_token = _extract_csrf_token(page.text)
    create_response = client.post(
        f"/post/{post.id}/comments",
        data={"content": "first comment", "csrf_token": csrf_token},
        follow_redirects=False,
    )
    assert create_response.status_code == 303
    assert create_response.headers["location"] == f"/post/{post.id}#comments"

    comments = list(fake_session.comments.values())
    assert len(comments) == 1
    comment = comments[0]
    assert comment.author_user_id == writer.id
    assert comment.is_deleted is False

    delete_response = client.post(
        f"/post/{post.id}/comments/{comment.id}/delete",
        data={"csrf_token": csrf_token},
        follow_redirects=False,
    )
    assert delete_response.status_code == 303
    assert delete_response.headers["location"] == f"/post/{post.id}#comments"
    assert comment.is_deleted is True
    assert comment.content == ""

    actions = [log.action for log in fake_session.audit_logs]
    assert "comment_create" in actions
    assert "comment_delete" in actions


def test_comment_delete_requires_owner_or_admin(client_ctx):
    client, fake_session, app_main, monkeypatch = client_ctx
    owner = _make_user("owner-comment")
    other = _make_user("other-comment")
    post = Post(title="p", created_at=utcnow(), updated_at=utcnow())
    fake_session.add(post)
    comment = PostComment(
        post_id=post.id,
        author_user_id=owner.id,
        author_username=owner.username,
        content="hello",
        is_deleted=False,
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    fake_session.add(comment)

    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: other)
    page = client.get(f"/post/{post.id}")
    csrf_token = _extract_csrf_token(page.text)
    forbidden = client.post(
        f"/post/{post.id}/comments/{comment.id}/delete",
        data={"csrf_token": csrf_token},
    )
    assert forbidden.status_code == 403

    admin = _make_user("admin-comment", role="admin")
    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: admin)
    page_admin = client.get(f"/post/{post.id}")
    csrf_token_admin = _extract_csrf_token(page_admin.text)
    allowed = client.post(
        f"/post/{post.id}/comments/{comment.id}/delete",
        data={"csrf_token": csrf_token_admin},
        follow_redirects=False,
    )
    assert allowed.status_code == 303
    assert comment.is_deleted is True


def test_comment_reply_supports_one_level_and_rejects_nested_reply(client_ctx):
    client, fake_session, app_main, monkeypatch = client_ctx
    author = _make_user("comment-root")
    replier = _make_user("comment-replier")
    post = Post(title="p", created_at=utcnow(), updated_at=utcnow())
    fake_session.add(post)
    root_comment = PostComment(
        post_id=post.id,
        author_user_id=author.id,
        author_username=author.username,
        content="root",
        is_deleted=False,
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    fake_session.add(root_comment)

    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: replier)
    page = client.get(f"/post/{post.id}")
    csrf_token = _extract_csrf_token(page.text)
    reply_resp = client.post(
        f"/post/{post.id}/comments",
        data={"content": "reply", "parent_comment_id": str(root_comment.id), "csrf_token": csrf_token},
        follow_redirects=False,
    )
    assert reply_resp.status_code == 303
    assert "comment_sort" not in reply_resp.headers["location"]

    replies = [c for c in fake_session.comments.values() if c.parent_comment_id == root_comment.id]
    assert len(replies) == 1
    child = replies[0]

    nested_resp = client.post(
        f"/post/{post.id}/comments",
        data={"content": "nested", "parent_comment_id": str(child.id), "csrf_token": csrf_token},
    )
    assert nested_resp.status_code == 400


def test_comment_vote_switch_and_reclick_clears(client_ctx):
    client, fake_session, app_main, monkeypatch = client_ctx
    voter = _make_user("comment-voter")
    post = Post(title="p", created_at=utcnow(), updated_at=utcnow())
    fake_session.add(post)
    comment = PostComment(
        post_id=post.id,
        author_user_id=voter.id,
        author_username=voter.username,
        content="hello",
        is_deleted=False,
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    fake_session.add(comment)
    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: voter)

    page = client.get(f"/post/{post.id}")
    csrf_token = _extract_csrf_token(page.text)

    up = client.post(
        f"/post/{post.id}/comments/{comment.id}/vote",
        data={"vote": "up", "csrf_token": csrf_token},
        follow_redirects=False,
    )
    assert up.status_code == 303
    assert len(fake_session.comment_votes) == 1
    vote_obj = list(fake_session.comment_votes.values())[0]
    assert vote_obj.vote == 1

    down = client.post(
        f"/post/{post.id}/comments/{comment.id}/vote",
        data={"vote": "down", "csrf_token": csrf_token},
        follow_redirects=False,
    )
    assert down.status_code == 303
    assert len(fake_session.comment_votes) == 1
    vote_obj = list(fake_session.comment_votes.values())[0]
    assert vote_obj.vote == -1

    clear = client.post(
        f"/post/{post.id}/comments/{comment.id}/vote",
        data={"vote": "down", "csrf_token": csrf_token},
        follow_redirects=False,
    )
    assert clear.status_code == 303
    assert len(fake_session.comment_votes) == 0

    actions = [log.action for log in fake_session.audit_logs]
    assert "comment_vote_set" in actions
    assert "comment_vote_clear" in actions


def test_comment_sort_hot_orders_by_score(client_ctx):
    client, fake_session, app_main, monkeypatch = client_ctx
    owner = _make_user("comment-order-owner")
    voter_a = _make_user("comment-order-a")
    voter_b = _make_user("comment-order-b")
    post = Post(title="p", created_at=utcnow(), updated_at=utcnow())
    fake_session.add(post)
    c1 = PostComment(
        post_id=post.id,
        author_user_id=owner.id,
        author_username=owner.username,
        content="comment-one",
        is_deleted=False,
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    c2 = PostComment(
        post_id=post.id,
        author_user_id=owner.id,
        author_username=owner.username,
        content="comment-two",
        is_deleted=False,
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    fake_session.add(c1)
    fake_session.add(c2)
    fake_session.add(
        CommentVote(
            comment_id=c1.id,
            user_id=voter_a.id,
            vote=1,
            created_at=utcnow(),
            updated_at=utcnow(),
        )
    )
    fake_session.add(
        CommentVote(
            comment_id=c2.id,
            user_id=voter_a.id,
            vote=-1,
            created_at=utcnow(),
            updated_at=utcnow(),
        )
    )
    fake_session.add(
        CommentVote(
            comment_id=c1.id,
            user_id=voter_b.id,
            vote=1,
            created_at=utcnow(),
            updated_at=utcnow(),
        )
    )
    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: owner)

    hot_page = client.get(f"/post/{post.id}?comment_sort=hot")
    assert hot_page.status_code == 200
    assert hot_page.text.find("comment-one") < hot_page.text.find("comment-two")


def test_comment_sort_newest_orders_top_level_by_created_at_desc(client_ctx):
    client, fake_session, app_main, monkeypatch = client_ctx
    owner = _make_user("newest-order-owner")
    post = Post(title="p", created_at=utcnow(), updated_at=utcnow())
    fake_session.add(post)
    first = PostComment(
        post_id=post.id,
        author_user_id=owner.id,
        author_username=owner.username,
        content="older-comment",
        is_deleted=False,
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    second = PostComment(
        post_id=post.id,
        author_user_id=owner.id,
        author_username=owner.username,
        content="newer-comment",
        is_deleted=False,
        created_at=first.created_at + timedelta(minutes=1),
        updated_at=first.updated_at + timedelta(minutes=1),
    )
    fake_session.add(first)
    fake_session.add(second)
    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: owner)

    newest_page = client.get(f"/post/{post.id}?comment_sort=newest")
    assert newest_page.status_code == 200
    assert newest_page.text.find("newer-comment") < newest_page.text.find("older-comment")
    assert '<option value="newest" selected>' in newest_page.text


def test_comment_sort_oldest_orders_top_level_by_created_at_asc(client_ctx):
    client, fake_session, app_main, monkeypatch = client_ctx
    owner = _make_user("oldest-order-owner")
    post = Post(title="p", created_at=utcnow(), updated_at=utcnow())
    fake_session.add(post)
    first = PostComment(
        post_id=post.id,
        author_user_id=owner.id,
        author_username=owner.username,
        content="older-comment-oldest",
        is_deleted=False,
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    second = PostComment(
        post_id=post.id,
        author_user_id=owner.id,
        author_username=owner.username,
        content="newer-comment-oldest",
        is_deleted=False,
        created_at=first.created_at + timedelta(minutes=1),
        updated_at=first.updated_at + timedelta(minutes=1),
    )
    fake_session.add(first)
    fake_session.add(second)
    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: owner)

    oldest_page = client.get(f"/post/{post.id}?comment_sort=oldest")
    assert oldest_page.status_code == 200
    assert oldest_page.text.find("older-comment-oldest") < oldest_page.text.find("newer-comment-oldest")
    assert '<option value="oldest" selected>' in oldest_page.text


def test_comment_sort_invalid_query_falls_back_to_hot(client_ctx):
    client, fake_session, app_main, monkeypatch = client_ctx
    owner = _make_user("fallback-order-owner")
    voter = _make_user("fallback-order-voter")
    post = Post(title="p", created_at=utcnow(), updated_at=utcnow())
    fake_session.add(post)
    c1 = PostComment(
        post_id=post.id,
        author_user_id=owner.id,
        author_username=owner.username,
        content="fallback-comment-high-score",
        is_deleted=False,
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    c2 = PostComment(
        post_id=post.id,
        author_user_id=owner.id,
        author_username=owner.username,
        content="fallback-comment-low-score",
        is_deleted=False,
        created_at=c1.created_at + timedelta(minutes=1),
        updated_at=c1.updated_at + timedelta(minutes=1),
    )
    fake_session.add(c1)
    fake_session.add(c2)
    fake_session.add(
        CommentVote(
            comment_id=c1.id,
            user_id=voter.id,
            vote=1,
            created_at=utcnow(),
            updated_at=utcnow(),
        )
    )
    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: owner)

    fallback_page = client.get(f"/post/{post.id}?comment_sort=not-valid")
    assert fallback_page.status_code == 200
    assert fallback_page.text.find("fallback-comment-high-score") < fallback_page.text.find("fallback-comment-low-score")
    assert '<option value="hot" selected>' in fallback_page.text


def test_comment_create_applies_cooldown(client_ctx):
    client, fake_session, app_main, monkeypatch = client_ctx
    writer = _make_user("cooldown-user")
    post = Post(title="p", created_at=utcnow(), updated_at=utcnow())
    fake_session.add(post)
    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: writer)

    page = client.get(f"/post/{post.id}")
    csrf_token = _extract_csrf_token(page.text)
    first = client.post(
        f"/post/{post.id}/comments",
        data={"content": "first", "csrf_token": csrf_token},
        follow_redirects=False,
    )
    assert first.status_code == 303

    second = client.post(
        f"/post/{post.id}/comments",
        data={"content": "second", "csrf_token": csrf_token},
    )
    assert second.status_code == 429
    assert "cooldown active" in second.text
    assert any(log.action == "comment_rate_limited" for log in fake_session.audit_logs)


def test_comment_sort_parameter_is_preserved_after_comment_vote(client_ctx):
    client, fake_session, app_main, monkeypatch = client_ctx
    voter = _make_user("sort-keeper")
    post = Post(title="p", created_at=utcnow(), updated_at=utcnow())
    fake_session.add(post)
    comment = PostComment(
        post_id=post.id,
        author_user_id=voter.id,
        author_username=voter.username,
        content="hello",
        is_deleted=False,
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    fake_session.add(comment)
    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: voter)

    page = client.get(f"/post/{post.id}?comment_sort=newest")
    csrf_token = _extract_csrf_token(page.text)
    response = client.post(
        f"/post/{post.id}/comments/{comment.id}/vote",
        data={"vote": "up", "comment_sort": "newest", "csrf_token": csrf_token},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == f"/post/{post.id}?comment_sort=newest#comments"


def test_vote_requires_login_and_csrf(client_ctx):
    client, fake_session, app_main, monkeypatch = client_ctx
    post = Post(title="p", created_at=utcnow(), updated_at=utcnow())
    fake_session.add(post)

    unauth = client.post(f"/post/{post.id}/vote", data={"vote": "up"}, follow_redirects=False)
    assert unauth.status_code == 303
    assert unauth.headers["location"] == "/login"

    writer = _make_user("voter-1")
    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: writer)
    client.get(f"/post/{post.id}")
    no_csrf = client.post(f"/post/{post.id}/vote", data={"vote": "up"})
    assert no_csrf.status_code == 403


def test_vote_switch_and_reclick_clears_updates_counts_and_audit(client_ctx):
    client, fake_session, app_main, monkeypatch = client_ctx
    voter = _make_user("voter-2")
    post = Post(title="p", created_at=utcnow(), updated_at=utcnow())
    fake_session.add(post)
    monkeypatch.setattr(app_main, "get_optional_user", lambda request, session: voter)

    page = client.get(f"/post/{post.id}")
    csrf_token = _extract_csrf_token(page.text)

    up = client.post(
        f"/post/{post.id}/vote",
        data={"vote": "up", "csrf_token": csrf_token},
        follow_redirects=False,
    )
    assert up.status_code == 303
    assert len(fake_session.votes) == 1
    vote_obj = list(fake_session.votes.values())[0]
    assert vote_obj.vote == 1

    down = client.post(
        f"/post/{post.id}/vote",
        data={"vote": "down", "csrf_token": csrf_token},
        follow_redirects=False,
    )
    assert down.status_code == 303
    assert len(fake_session.votes) == 1
    vote_obj = list(fake_session.votes.values())[0]
    assert vote_obj.vote == -1

    clear = client.post(
        f"/post/{post.id}/vote",
        data={"vote": "down", "csrf_token": csrf_token},
        follow_redirects=False,
    )
    assert clear.status_code == 303
    assert len(fake_session.votes) == 0

    detail_page = client.get(f"/post/{post.id}")
    assert "Upvotes: 0" in detail_page.text
    assert "Downvotes: 0" in detail_page.text

    actions = [log.action for log in fake_session.audit_logs]
    assert "post_vote_set" in actions
    assert "post_vote_clear" in actions


def test_markdown_multiline_block_math_is_not_split_with_br(client_ctx):
    _, _, app_main, _ = client_ctx
    html = app_main.render_markdown_safe(
        "$$\n\\mathrm{Var}(X)=\\mathbb{E}[X^2]-\\mathbb{E}[X]^2\n$$"
    )
    assert "<br" not in html
    assert "$$" in html


def test_markdown_parentheses_math_delimiters_are_preserved(client_ctx):
    _, _, app_main, _ = client_ctx
    html = app_main.render_markdown_safe(r"Inline math: \(a+b\)")
    assert r"\(a+b\)" in html
    assert "ASKLOG_MATH_TOKEN_" not in html


def test_markdown_bracket_math_delimiters_are_preserved(client_ctx):
    _, _, app_main, _ = client_ctx
    html = app_main.render_markdown_safe("\\[\n\\int_0^1 x^2 dx\n\\]")
    assert r"\[" in html
    assert r"\]" in html
    assert "ASKLOG_MATH_TOKEN_" not in html


def test_markdown_preserve_math_does_not_touch_fenced_code(client_ctx):
    _, _, app_main, _ = client_ctx
    html = app_main.render_markdown_safe("```python\nprint(r'\\\\(x\\\\)')\n```")
    assert "<pre><code" in html
    assert r"\\(x\\)" in html
    assert "ASKLOG_MATH_TOKEN_" not in html


@pytest.mark.parametrize(
    "payload,forbidden_active_fragments,expected_escaped_fragments",
    [
        (
            r"Inline math: \(<img src=x onerror=alert(1)>\)",
            ["<img"],
            ["&lt;img src=x onerror=alert(1)&gt;"],
        ),
        (
            r"Block math: \[</p><script>alert(1)</script>\]",
            ["<script", "</script>"],
            ["&lt;/p&gt;&lt;script&gt;alert(1)&lt;/script&gt;"],
        ),
        (
            r"Math link: \(<a href=\"javascript:alert(1)\">x</a>\)",
            ["<a "],
            ["&lt;a href=", "javascript:alert(1)", "&lt;/a&gt;"],
        ),
    ],
)
def test_markdown_math_restoration_escapes_html_payloads(
    client_ctx,
    payload,
    forbidden_active_fragments,
    expected_escaped_fragments,
):
    _, _, app_main, _ = client_ctx
    html = app_main.render_markdown_safe(payload)

    for fragment in forbidden_active_fragments:
        assert fragment not in html
    for fragment in expected_escaped_fragments:
        assert fragment in html


def test_markdown_math_restore_does_not_replace_user_token_like_text(client_ctx):
    _, _, app_main, _ = client_ctx
    token_like = "ASKLOG_MATH_TOKEN_0_END"
    html = app_main.render_markdown_safe(f"literal token {token_like}")
    assert token_like in html
