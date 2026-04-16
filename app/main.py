import os
import re
import ipaddress
from html import escape
from datetime import datetime, timedelta, timezone
from typing import Annotated
from urllib.parse import urlencode
from uuid import UUID, uuid4

import bleach
from fastapi import Depends, FastAPI, Form, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markdown import markdown
from sqlalchemy import String, cast, desc, func, or_
from sqlmodel import Session, select

from app.db import get_session, init_db
from app.models import (
    ALLOWED_ROLES,
    DISPLAY_NAME_MAX_LENGTH,
    ROLE_OPTIONS,
    AuditLog,
    CommentCooldown,
    CommentVote,
    Post,
    PostPromptResponseBlock,
    PostComment,
    PostVote,
    USERNAME_MAX_LENGTH,
    User,
    utcnow,
)
from app.rate_limit import LoginRateLimiter
from app.security import (
    create_csrf_token,
    create_session_token,
    csrf_tokens_match,
    hash_password,
    read_session_token,
    read_signed_csrf_token,
    sign_csrf_token,
    validate_password_strength,
    verify_password,
)

app = FastAPI(title="AskLog")
app.mount("/static", StaticFiles(directory="app/static"), name="static")
templates = Jinja2Templates(directory="app/templates")

SESSION_COOKIE_NAME = os.getenv("ASKLOG_SESSION_COOKIE_NAME", "asklog_session")
CSRF_COOKIE_NAME = os.getenv("ASKLOG_CSRF_COOKIE_NAME", "asklog_csrf")


SESSION_MAX_AGE_SECONDS = 60 * 60 * 24 * 7
MARKDOWN_ALLOWED_TAGS = [
    "a",
    "p",
    "br",
    "strong",
    "em",
    "ul",
    "ol",
    "li",
    "blockquote",
    "pre",
    "code",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "table",
    "thead",
    "tbody",
    "tr",
    "th",
    "td",
]
MARKDOWN_ALLOWED_ATTRIBUTES = {
    "a": ["href", "title", "target", "rel"],
    "code": ["class"],
    "th": ["colspan", "rowspan"],
    "td": ["colspan", "rowspan"],
}
MARKDOWN_ALLOWED_PROTOCOLS = ["http", "https", "mailto"]
MATH_INLINE_PATTERN = re.compile(r"\\\((.+?)\\\)", re.DOTALL)
MATH_BLOCK_PATTERN = re.compile(r"\\\[(.+?)\\\]", re.DOTALL)
FENCED_CODE_BLOCK_PATTERN = re.compile(r"(```[\s\S]*?```)")
CJK_QUERY_PATTERN = re.compile(r"[\u3400-\u4DBF\u4E00-\u9FFF\uF900-\uFAFF\u3040-\u30FF\uAC00-\uD7AF]")


def parse_bool_env(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def parse_int_env(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    if value <= 0:
        return default
    return value


def parse_cidr_env(name: str) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    raw = os.getenv(name, "")
    items = [item.strip() for item in raw.split(",") if item.strip()]
    networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for item in items:
        try:
            networks.append(ipaddress.ip_network(item, strict=False))
        except ValueError:
            continue
    return networks


COOKIE_SECURE = parse_bool_env("ASKLOG_COOKIE_SECURE", default=False)
TRUST_VERCEL_HEADERS = parse_bool_env("ASKLOG_TRUST_VERCEL_HEADERS", default=True)
LOGIN_RATE_LIMIT_MAX_ATTEMPTS = parse_int_env("ASKLOG_LOGIN_RATE_LIMIT_MAX_ATTEMPTS", default=10)
LOGIN_RATE_LIMIT_WINDOW_SECONDS = parse_int_env("ASKLOG_LOGIN_RATE_LIMIT_WINDOW_SECONDS", default=600)
TRUSTED_PROXY_CIDRS = parse_cidr_env("ASKLOG_TRUSTED_PROXY_CIDRS")
LOGIN_RATE_LIMITER = LoginRateLimiter(
    max_attempts=LOGIN_RATE_LIMIT_MAX_ATTEMPTS,
    window_seconds=LOGIN_RATE_LIMIT_WINDOW_SECONDS,
)
THEME_COOKIE_NAME = "asklog_theme"
AUDIT_PAGE_SIZE = 20
COMMENT_MAX_LENGTH = 2000
COMMENT_COOLDOWN_SECONDS = 30
COMMENT_SORT_OPTIONS = {"hot", "newest", "oldest"}
POST_SORT_OPTIONS = {"latest", "hot", "comments"}
POST_CONTENT_BLOCK_MAX = 10
RUNTIME_ENV = (os.getenv("ASKLOG_RUNTIME_ENV", "local") or "local").strip().lower()
GOOGLE_TAG_ID_PATTERN = re.compile(r"^G-[A-Z0-9]+$")
GOOGLE_TAG_ID = (os.getenv("ASKLOG_GOOGLE_TAG_ID", "") or "").strip().upper()
PUBLIC_BASE_URL = (os.getenv("ASKLOG_PUBLIC_BASE_URL", "") or "").strip()


@app.on_event("startup")
def on_startup() -> None:
    init_db()


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    if is_google_tag_enabled():
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self'; script-src 'self' https://www.googletagmanager.com; "
            "connect-src 'self' https://www.google-analytics.com https://region1.google-analytics.com "
            "https://www.googletagmanager.com; img-src 'self' data: https://www.google-analytics.com "
            "https://region1.google-analytics.com https://www.googletagmanager.com; form-action 'self'; "
            "frame-ancestors 'none'"
        )
    else:
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data:; "
            "form-action 'self'; frame-ancestors 'none'"
        )

    forwarded_proto = ""
    if is_vercel_request(request) or is_trusted_proxy_peer(request):
        forwarded_proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    is_https = request.url.scheme == "https" or forwarded_proto == "https"
    if COOKIE_SECURE or is_https:
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains; preload"

    return response


def validate_role_or_400(candidate: str) -> str:
    if candidate not in ALLOWED_ROLES:
        raise HTTPException(status_code=400, detail=f"Invalid role: {candidate}")
    return candidate


def parse_csv_items(raw: str) -> list[str]:
    if not raw.strip():
        return []
    return [item.strip() for item in raw.split(",") if item.strip()]


def normalized_google_tag_id() -> str:
    if not GOOGLE_TAG_ID_PATTERN.match(GOOGLE_TAG_ID):
        return ""
    return GOOGLE_TAG_ID


def normalized_public_base_url(request: Request) -> str:
    if PUBLIC_BASE_URL:
        candidate = PUBLIC_BASE_URL.rstrip("/")
        if candidate.startswith(("http://", "https://")):
            return candidate
    return str(request.base_url).rstrip("/")


def is_google_tag_enabled() -> bool:
    return RUNTIME_ENV == "production" and bool(normalized_google_tag_id())


def contains_cjk(text: str) -> bool:
    return bool(CJK_QUERY_PATTERN.search(text or ""))


def build_form_blocks_for_render(prompts: list[str] | None, responses: list[str] | None) -> list[dict[str, str]]:
    prompt_values = list(prompts or [])
    response_values = list(responses or [])
    row_count = max(len(prompt_values), len(response_values), 1)
    rows: list[dict[str, str]] = []
    for idx in range(row_count):
        rows.append(
            {
                "prompt": prompt_values[idx] if idx < len(prompt_values) else "",
                "response": response_values[idx] if idx < len(response_values) else "",
            }
        )
    return rows


def parse_prompt_response_blocks(prompt_values: list[str] | None, response_values: list[str] | None) -> tuple[list[dict[str, str]], str | None]:
    prompts = [value for value in (prompt_values or [])]
    responses = [value for value in (response_values or [])]
    if len(prompts) != len(responses):
        return [], "prompt and response pairs are malformed"
    if len(prompts) == 0:
        return [], "at least one prompt/response pair is required"
    if len(prompts) > POST_CONTENT_BLOCK_MAX:
        return [], f"too many prompt/response pairs (max {POST_CONTENT_BLOCK_MAX})"

    blocks: list[dict[str, str]] = []
    for idx, (prompt_raw, response_raw) in enumerate(zip(prompts, responses), start=1):
        clean_prompt = prompt_raw.strip()
        clean_response = response_raw.strip()
        if not clean_prompt or not clean_response:
            return [], f"prompt/response pair #{idx} must include both prompt and response"
        blocks.append({"prompt": clean_prompt, "response": clean_response})
    return blocks, None


def preserve_math_delimiters(text: str) -> tuple[str, dict[str, tuple[str, str, str]]]:
    token_map: dict[str, tuple[str, str, str]] = {}
    token_index = 0
    token_suffix = uuid4().hex

    def _replace_in_segment(segment: str) -> str:
        nonlocal token_index

        def _store_with(left_delimiter: str, right_delimiter: str, match: re.Match[str]) -> str:
            nonlocal token_index
            token = f"ASKLOG_MATH_TOKEN_{token_suffix}_{token_index}_END"
            token_index += 1
            token_map[token] = (left_delimiter, match.group(1), right_delimiter)
            return token

        segment = MATH_BLOCK_PATTERN.sub(lambda match: _store_with(r"\[", r"\]", match), segment)
        segment = MATH_INLINE_PATTERN.sub(lambda match: _store_with(r"\(", r"\)", match), segment)
        return segment

    parts = FENCED_CODE_BLOCK_PATTERN.split(text)
    for idx, part in enumerate(parts):
        if idx % 2 == 0:
            parts[idx] = _replace_in_segment(part)
    return "".join(parts), token_map


def restore_math_delimiters(text: str, token_map: dict[str, tuple[str, str, str]]) -> str:
    restored = text
    for token, (left_delimiter, inner_content, right_delimiter) in token_map.items():
        safe_math = f"{left_delimiter}{escape(inner_content, quote=True)}{right_delimiter}"
        restored = restored.replace(token, safe_math)
    return restored


def render_markdown_safe(text: str) -> str:
    prepared, token_map = preserve_math_delimiters(text or "")
    rendered = markdown(prepared, extensions=["fenced_code", "tables"])
    cleaned = bleach.clean(
        rendered,
        tags=MARKDOWN_ALLOWED_TAGS,
        attributes=MARKDOWN_ALLOWED_ATTRIBUTES,
        protocols=MARKDOWN_ALLOWED_PROTOCOLS,
        strip=True,
    )
    return restore_math_delimiters(cleaned, token_map)


def is_trusted_proxy_peer(request: Request) -> bool:
    if request.client is None or not request.client.host:
        return False
    try:
        peer_ip = ipaddress.ip_address(request.client.host)
    except ValueError:
        return False
    return any(peer_ip in network for network in TRUSTED_PROXY_CIDRS)


def is_vercel_request(request: Request) -> bool:
    if not TRUST_VERCEL_HEADERS:
        return False
    if os.getenv("VERCEL", "").strip() == "1":
        return True
    return bool(request.headers.get("x-vercel-id"))


def get_client_ip(request: Request) -> str:
    peer_host = request.client.host if request.client and request.client.host else "unknown"

    if is_vercel_request(request):
        vercel_ip = request.headers.get("x-real-ip", "").strip()
        try:
            ipaddress.ip_address(vercel_ip)
            return vercel_ip
        except ValueError:
            pass

    if not is_trusted_proxy_peer(request):
        return peer_host

    forwarded_for = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
    if not forwarded_for:
        return peer_host
    try:
        ipaddress.ip_address(forwarded_for)
    except ValueError:
        return peer_host
    return forwarded_for


def login_rate_limit_key(request: Request, username: str) -> str:
    ip = get_client_ip(request)
    return f"{ip}:{username.strip().lower()}"


def get_optional_user(request: Request, session: Session) -> User | None:
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        return None

    user_id = read_session_token(token, max_age_seconds=SESSION_MAX_AGE_SECONDS)
    if not user_id:
        return None

    user = session.get(User, user_id)
    if user is None or not user.is_active:
        return None
    return user


def get_user_display_name(user: User | None) -> str | None:
    if user is None:
        return None
    display_name = (user.display_name or "").strip()
    if display_name:
        return display_name
    username = (user.username or "").strip()
    if username:
        return username
    return None


def resolve_effective_display_name(*, linked_user: User | None, snapshot_name: str | None) -> str:
    linked_name = get_user_display_name(linked_user)
    if linked_name:
        return linked_name
    snapshot = (snapshot_name or "").strip()
    if snapshot:
        return snapshot
    return "unknown"


def normalize_display_name_form(raw_value: str | None) -> tuple[str | None, str | None]:
    clean_value = (raw_value or "").strip()
    if not clean_value:
        return None, None
    if len(clean_value) > DISPLAY_NAME_MAX_LENGTH:
        return None, f"display name must be {DISPLAY_NAME_MAX_LENGTH} characters or fewer"
    return clean_value, None


def normalize_username_form(raw_value: str | None) -> tuple[str | None, str | None]:
    clean_value = (raw_value or "").strip()
    if not clean_value:
        return None, "username is required"
    if len(clean_value) > USERNAME_MAX_LENGTH:
        return None, f"username must be {USERNAME_MAX_LENGTH} characters or fewer"
    return clean_value, None


def set_login_cookie(response: RedirectResponse, user_id: UUID) -> None:
    token = create_session_token(user_id)
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        secure=COOKIE_SECURE,
        samesite="lax",
        max_age=SESSION_MAX_AGE_SECONDS,
        path="/",
    )


def get_or_create_csrf_tokens(request: Request) -> tuple[str, str, bool]:
    signed_token = request.cookies.get(CSRF_COOKIE_NAME)
    if signed_token:
        plain_token = read_signed_csrf_token(signed_token, max_age_seconds=SESSION_MAX_AGE_SECONDS)
        if plain_token:
            return plain_token, signed_token, False

    plain_token = create_csrf_token()
    new_signed_token = sign_csrf_token(plain_token)
    return plain_token, new_signed_token, True


def set_csrf_cookie(response: Response, signed_token: str) -> None:
    response.set_cookie(
        key=CSRF_COOKIE_NAME,
        value=signed_token,
        httponly=False,
        secure=COOKIE_SECURE,
        samesite="lax",
        max_age=SESSION_MAX_AGE_SECONDS,
        path="/",
    )


def require_csrf_or_403(request: Request, form_token: str) -> None:
    signed_cookie = request.cookies.get(CSRF_COOKIE_NAME)
    if not signed_cookie:
        raise HTTPException(status_code=403, detail="CSRF token is missing")
    cookie_token = read_signed_csrf_token(signed_cookie, max_age_seconds=SESSION_MAX_AGE_SECONDS)
    if not cookie_token:
        raise HTTPException(status_code=403, detail="CSRF token is invalid")
    if not form_token or not csrf_tokens_match(form_token, cookie_token):
        raise HTTPException(status_code=403, detail="CSRF token mismatch")


def add_audit_log(
    session: Session,
    request: Request,
    action: str,
    result: str,
    *,
    actor_user: User | None = None,
    actor_username: str | None = None,
    target_type: str | None = None,
    target_id: str | None = None,
    details: dict[str, object] | None = None,
) -> None:
    metadata = {str(k): str(v) for k, v in (details or {}).items()}
    session.add(
        AuditLog(
            actor_user_id=actor_user.id if actor_user else None,
            actor_username=actor_username or (actor_user.username if actor_user else None),
            action=action,
            target_type=target_type,
            target_id=target_id,
            ip=get_client_ip(request),
            user_agent=request.headers.get("user-agent"),
            result=result,
            details=metadata,
            created_at=utcnow(),
        )
    )


def render_template(
    request: Request,
    session: Session,
    template_name: str,
    context: dict,
    status_code: int = 200,
):
    current_user = get_optional_user(request, session)
    csrf_token, signed_csrf_token, should_set_csrf_cookie = get_or_create_csrf_tokens(request)
    theme_preference = request.cookies.get(THEME_COOKIE_NAME)
    if theme_preference not in {"light", "dark"}:
        theme_preference = None
    merged = {
        "request": request,
        "current_user": current_user,
        "current_user_display_name": get_user_display_name(current_user),
        "csrf_token": csrf_token,
        "theme_preference": theme_preference,
        "google_tag_id": normalized_google_tag_id(),
        "google_tag_enabled": is_google_tag_enabled(),
        **context,
    }
    response = templates.TemplateResponse(template_name, merged, status_code=status_code)
    if should_set_csrf_cookie:
        set_csrf_cookie(response, signed_csrf_token)
    return response


def require_admin_user(request: Request, session: Session) -> User | RedirectResponse:
    current_user = get_optional_user(request, session)
    if current_user is None:
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="admin role is required")
    return current_user


def can_delete_post(user: User | None, post: Post) -> bool:
    if user is None:
        return False
    if user.role == "admin":
        return True
    return user.role == "writer" and post.author_user_id == user.id


def can_edit_post(user: User | None, post: Post) -> bool:
    if user is None:
        return False
    if user.role == "admin":
        return True
    return user.role == "writer" and post.author_user_id == user.id


def can_delete_comment(user: User | None, comment: PostComment) -> bool:
    if user is None:
        return False
    if user.role == "admin":
        return True
    return user.role == "writer" and comment.author_user_id == user.id


def normalize_comment_sort(sort_value: str | None) -> str:
    clean = (sort_value or "").strip().lower()
    if clean in COMMENT_SORT_OPTIONS:
        return clean
    return "hot"


def normalize_post_sort(sort_value: str | None) -> str:
    clean = (sort_value or "").strip().lower()
    if clean in POST_SORT_OPTIONS:
        return clean
    return "latest"


def build_post_detail_redirect_url(post_id: UUID, anchor: str, comment_sort: str) -> str:
    base = f"/post/{post_id}"
    clean_sort = normalize_comment_sort(comment_sort)
    if clean_sort != "hot":
        base = f"{base}?{urlencode({'comment_sort': clean_sort})}"
    return f"{base}{anchor}"


def is_json_request(request: Request) -> bool:
    accept = (request.headers.get("accept") or "").lower()
    requested_with = (request.headers.get("x-requested-with") or "").lower()
    return "application/json" in accept or requested_with in {"fetch", "xmlhttprequest"}


def get_post_comments(session: Session, post_id: UUID) -> list[PostComment]:
    comments = session.exec(
        select(PostComment)
        .where(PostComment.post_id == post_id)
        .order_by(PostComment.created_at.asc())
    ).all()
    # Keep an in-process guard so test doubles that do not evaluate WHERE still behave correctly.
    return [comment for comment in comments if comment.post_id == post_id]


def get_users_by_ids(session: Session, user_ids: set[UUID]) -> dict[UUID, User]:
    if not user_ids:
        return {}
    users = session.exec(select(User).where(User.id.in_(user_ids))).all()
    users_by_id = {user.id: user for user in users if user.id in user_ids}
    missing_ids = [user_id for user_id in user_ids if user_id not in users_by_id]
    for user_id in missing_ids:
        user = session.get(User, user_id)
        if user is not None:
            users_by_id[user.id] = user
    return users_by_id


def get_post_prompt_response_blocks(session: Session, post_id: UUID) -> list[PostPromptResponseBlock]:
    blocks = session.exec(
        select(PostPromptResponseBlock)
        .where(PostPromptResponseBlock.post_id == post_id)
        .order_by(PostPromptResponseBlock.position.asc())
    ).all()
    return [block for block in blocks if block.post_id == post_id]


def set_post_prompt_response_blocks(
    session: Session,
    post: Post,
    blocks: list[dict[str, str]],
    *,
    now: datetime,
) -> None:
    existing_blocks = get_post_prompt_response_blocks(session, post.id)
    for block in existing_blocks:
        session.delete(block)

    for idx, block in enumerate(blocks, start=1):
        session.add(
            PostPromptResponseBlock(
                post_id=post.id,
                position=idx,
                prompt=block["prompt"],
                response=block["response"],
                created_at=now,
                updated_at=now,
            )
        )


def sync_post_prompt_response_blocks_in_place(
    session: Session,
    post: Post,
    blocks: list[dict[str, str]],
    *,
    now: datetime,
) -> None:
    existing_blocks = get_post_prompt_response_blocks(session, post.id)
    existing_by_position = {block.position: block for block in existing_blocks}

    for idx, block in enumerate(blocks, start=1):
        existing = existing_by_position.get(idx)
        if existing is None:
            session.add(
                PostPromptResponseBlock(
                    post_id=post.id,
                    position=idx,
                    prompt=block["prompt"],
                    response=block["response"],
                    created_at=now,
                    updated_at=now,
                )
            )
            continue
        if existing.prompt != block["prompt"] or existing.response != block["response"]:
            existing.prompt = block["prompt"]
            existing.response = block["response"]
            existing.updated_at = now
            session.add(existing)

    new_count = len(blocks)
    for existing in existing_blocks:
        if existing.position > new_count:
            session.delete(existing)


def get_post_votes(session: Session, post_id: UUID) -> list[PostVote]:
    votes = session.exec(
        select(PostVote)
        .where(PostVote.post_id == post_id)
        .order_by(PostVote.created_at.asc())
    ).all()
    return [vote for vote in votes if vote.post_id == post_id]


def get_comment_votes(session: Session, comment_ids: set[UUID]) -> list[CommentVote]:
    if not comment_ids:
        return []
    votes = session.exec(
        select(CommentVote)
        .where(CommentVote.comment_id.in_(comment_ids))
        .order_by(CommentVote.created_at.asc())
    ).all()
    return [vote for vote in votes if vote.comment_id in comment_ids]


def get_comment_cooldown(
    session: Session,
    *,
    user_id: UUID,
    post_id: UUID,
) -> CommentCooldown | None:
    cooldowns = session.exec(
        select(CommentCooldown)
        .where(CommentCooldown.user_id == user_id, CommentCooldown.post_id == post_id)
        .order_by(CommentCooldown.last_commented_at.desc())
    ).all()
    for cooldown in cooldowns:
        if cooldown.user_id == user_id and cooldown.post_id == post_id:
            return cooldown
    return None


def render_post_detail_page(
    request: Request,
    session: Session,
    post: Post,
    current_user: User | None,
    *,
    status_code: int = 200,
    comment_error: str | None = None,
    comment_sort: str = "hot",
):
    comments = get_post_comments(session, post.id)
    blocks = get_post_prompt_response_blocks(session, post.id)
    if not blocks:
        raise HTTPException(status_code=500, detail="Post content blocks are missing")
    clean_comment_sort = normalize_comment_sort(comment_sort)
    linked_user_ids = {post.author_user_id} if post.author_user_id else set()
    linked_user_ids.update(comment.author_user_id for comment in comments if comment.author_user_id is not None)
    users_by_id = get_users_by_ids(session, linked_user_ids)
    post_author_display_name = resolve_effective_display_name(
        linked_user=users_by_id.get(post.author_user_id) if post.author_user_id else None,
        snapshot_name=post.author_username,
    )

    comment_ids = {comment.id for comment in comments}
    comment_votes = get_comment_votes(session, comment_ids)
    comment_vote_map: dict[UUID, dict[str, int]] = {
        cid: {"up": 0, "down": 0} for cid in comment_ids
    }
    comment_my_vote: dict[UUID, int] = {cid: 0 for cid in comment_ids}
    for vote in comment_votes:
        if vote.vote == 1:
            comment_vote_map[vote.comment_id]["up"] += 1
        elif vote.vote == -1:
            comment_vote_map[vote.comment_id]["down"] += 1
        if current_user is not None and vote.user_id == current_user.id:
            comment_my_vote[vote.comment_id] = vote.vote

    comments_by_parent: dict[UUID, list[PostComment]] = {}
    top_level_comments: list[PostComment] = []
    for comment in comments:
        if comment.parent_comment_id is None:
            top_level_comments.append(comment)
        else:
            comments_by_parent.setdefault(comment.parent_comment_id, []).append(comment)

    def _top_comment_key(item: PostComment):
        score = comment_vote_map[item.id]["up"] - comment_vote_map[item.id]["down"]
        if clean_comment_sort == "newest":
            return item.created_at
        if clean_comment_sort == "oldest":
            return item.created_at
        return (score, item.created_at)

    reverse = clean_comment_sort in {"hot", "newest"}
    top_level_comments = sorted(top_level_comments, key=_top_comment_key, reverse=reverse)
    for parent_id, children in comments_by_parent.items():
        comments_by_parent[parent_id] = sorted(children, key=lambda item: item.created_at, reverse=False)

    comments_view = []
    for comment in top_level_comments:
        if comment.is_deleted:
            content_html = "<p>[deleted]</p>"
        else:
            content_html = render_markdown_safe(comment.content)
        replies = []
        for child in comments_by_parent.get(comment.id, []):
            if child.is_deleted:
                child_html = "<p>[deleted]</p>"
            else:
                child_html = render_markdown_safe(child.content)
            child_vote = comment_vote_map[child.id]
            replies.append(
                {
                    "comment": child,
                    "author_display_name": resolve_effective_display_name(
                        linked_user=users_by_id.get(child.author_user_id) if child.author_user_id else None,
                        snapshot_name=child.author_username,
                    ),
                    "content_html": child_html,
                    "can_delete": (not child.is_deleted) and can_delete_comment(current_user, child),
                    "vote_up_count": child_vote["up"],
                    "vote_down_count": child_vote["down"],
                    "vote_score": child_vote["up"] - child_vote["down"],
                    "my_vote": comment_my_vote[child.id],
                }
            )

        vote_counts = comment_vote_map[comment.id]
        comments_view.append(
            {
                "comment": comment,
                "author_display_name": resolve_effective_display_name(
                    linked_user=users_by_id.get(comment.author_user_id) if comment.author_user_id else None,
                    snapshot_name=comment.author_username,
                ),
                "content_html": content_html,
                "can_delete": (not comment.is_deleted) and can_delete_comment(current_user, comment),
                "vote_up_count": vote_counts["up"],
                "vote_down_count": vote_counts["down"],
                "vote_score": vote_counts["up"] - vote_counts["down"],
                "my_vote": comment_my_vote[comment.id],
                "replies": replies,
            }
        )

    votes = get_post_votes(session, post.id)
    upvote_count = sum(1 for vote in votes if vote.vote == 1)
    downvote_count = sum(1 for vote in votes if vote.vote == -1)
    my_vote = 0
    if current_user is not None:
        for vote in votes:
            if vote.user_id == current_user.id:
                my_vote = vote.vote

    created_at_utc = post.created_at.astimezone(timezone.utc)
    updated_at_utc = post.updated_at.astimezone(timezone.utc)
    show_updated_at = abs((post.updated_at - post.created_at).total_seconds()) >= 60

    return render_template(
        request,
        session,
        "post.html",
        {
            "post": post,
            "post_author_display_name": post_author_display_name,
            "created_at_display": created_at_utc.strftime("%Y-%m-%d %H:%M UTC"),
            "updated_at_display": updated_at_utc.strftime("%Y-%m-%d %H:%M UTC"),
            "show_updated_at": show_updated_at,
            "content_blocks": [
                {
                    "position": block.position,
                    "prompt_html": render_markdown_safe(block.prompt),
                    "response_html": render_markdown_safe(block.response),
                    "prompt_raw": block.prompt,
                    "response_raw": block.response,
                }
                for block in blocks
            ],
            "can_delete": can_delete_post(current_user, post),
            "can_edit": can_edit_post(current_user, post),
            "comments": comments_view,
            "comment_error": comment_error,
            "comment_max_length": COMMENT_MAX_LENGTH,
            "comment_sort": clean_comment_sort,
            "upvote_count": upvote_count,
            "downvote_count": downvote_count,
            "my_vote": my_vote,
        },
        status_code=status_code,
    )


def parse_admin_date_or_400(raw: str, field_name: str) -> datetime | None:
    value = raw.strip()
    if not value:
        return None
    try:
        parsed = datetime.strptime(value, "%Y-%m-%d")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid {field_name}: expected YYYY-MM-DD") from exc
    return parsed.replace(tzinfo=timezone.utc)


def render_admin_users_page(
    request: Request,
    session: Session,
    current_user: User,
    status_code: int = 200,
    user_error: str | None = None,
):
    users = session.exec(select(User).order_by(User.created_at.desc())).all()
    users_view = [
        {
            "user": user,
            "display_name": get_user_display_name(user) or "unknown",
        }
        for user in users
    ]
    return render_template(
        request,
        session,
        "admin_users.html",
        {
            "users": users_view,
            "role_options": ROLE_OPTIONS,
            "user_error": user_error,
        },
        status_code=status_code,
    )


def render_account_page(
    request: Request,
    session: Session,
    current_user: User,
    *,
    status_code: int = 200,
    profile_error: str | None = None,
    profile_success: str | None = None,
    form_display_name: str | None = None,
):
    if form_display_name is None:
        form_display_name = current_user.display_name or ""
    return render_template(
        request,
        session,
        "account.html",
        {
            "profile_error": profile_error,
            "profile_success": profile_success,
            "form_display_name": form_display_name,
            "display_name_max_length": DISPLAY_NAME_MAX_LENGTH,
        },
        status_code=status_code,
    )


def render_account_password_page(
    request: Request,
    session: Session,
    current_user: User,
    *,
    status_code: int = 200,
    password_error: str | None = None,
):
    return render_template(
        request,
        session,
        "account_password.html",
        {
            "password_error": password_error,
        },
        status_code=status_code,
    )


def validate_new_password_form(
    *,
    new_password: str,
    confirm_new_password: str,
    existing_password_hash: str | None = None,
) -> str | None:
    if not new_password or not confirm_new_password:
        return "new password and confirmation are required"
    if new_password != confirm_new_password:
        return "new password and confirmation do not match"
    if existing_password_hash and verify_password(new_password, existing_password_hash):
        return "new password must be different from current password"
    try:
        validate_password_strength(new_password)
    except ValueError as exc:
        return str(exc)
    return None


def render_admin_audit_page(
    request: Request,
    session: Session,
    current_user: User,
    *,
    audit_action: str = "",
    audit_result: str = "",
    audit_actor: str = "",
    audit_from: str = "",
    audit_to: str = "",
    audit_page: int = 1,
):
    if audit_page < 1:
        raise HTTPException(status_code=400, detail="Invalid audit_page")

    clean_audit_action = audit_action.strip()
    clean_audit_result = audit_result.strip()
    clean_audit_actor = audit_actor.strip()
    clean_audit_from = audit_from.strip()
    clean_audit_to = audit_to.strip()

    audit_from_dt = parse_admin_date_or_400(clean_audit_from, "audit_from") if clean_audit_from else None
    audit_to_dt = parse_admin_date_or_400(clean_audit_to, "audit_to") if clean_audit_to else None
    audit_to_exclusive = (audit_to_dt + timedelta(days=1)) if audit_to_dt else None

    all_audits = session.exec(select(AuditLog).order_by(desc(AuditLog.created_at))).all()

    filtered_audits: list[AuditLog] = []
    actor_lower = clean_audit_actor.lower()
    for log in all_audits:
        if clean_audit_action and log.action != clean_audit_action:
            continue
        if clean_audit_result and log.result != clean_audit_result:
            continue
        if actor_lower and actor_lower not in (log.actor_username or "").lower():
            continue

        created_at_utc = log.created_at.astimezone(timezone.utc)
        if audit_from_dt and created_at_utc < audit_from_dt:
            continue
        if audit_to_exclusive and created_at_utc >= audit_to_exclusive:
            continue
        filtered_audits.append(log)

    audit_total = len(filtered_audits)
    audit_offset = (audit_page - 1) * AUDIT_PAGE_SIZE
    if audit_total and audit_offset >= audit_total:
        raise HTTPException(status_code=404, detail="audit page out of range")

    audit_logs = filtered_audits[audit_offset : audit_offset + AUDIT_PAGE_SIZE]
    audit_total_pages = (audit_total + AUDIT_PAGE_SIZE - 1) // AUDIT_PAGE_SIZE if audit_total else 0

    audit_params: dict[str, str | int] = {}
    if clean_audit_action:
        audit_params["audit_action"] = clean_audit_action
    if clean_audit_result:
        audit_params["audit_result"] = clean_audit_result
    if clean_audit_actor:
        audit_params["audit_actor"] = clean_audit_actor
    if clean_audit_from:
        audit_params["audit_from"] = clean_audit_from
    if clean_audit_to:
        audit_params["audit_to"] = clean_audit_to

    audit_prev_url = None
    if audit_page > 1:
        params = {**audit_params, "audit_page": audit_page - 1}
        audit_prev_url = f"/admin/audit?{urlencode(params)}"
    audit_next_url = None
    if audit_page < audit_total_pages:
        params = {**audit_params, "audit_page": audit_page + 1}
        audit_next_url = f"/admin/audit?{urlencode(params)}"

    audit_actions = sorted({log.action for log in all_audits if log.action})
    audit_results = sorted({log.result for log in all_audits if log.result})

    return render_template(
        request,
        session,
        "admin_audit.html",
        {
            "audit_logs": audit_logs,
            "audit_total": audit_total,
            "audit_page": audit_page,
            "audit_total_pages": audit_total_pages,
            "audit_prev_url": audit_prev_url,
            "audit_next_url": audit_next_url,
            "audit_action": clean_audit_action,
            "audit_result": clean_audit_result,
            "audit_actor": clean_audit_actor,
            "audit_from": clean_audit_from,
            "audit_to": clean_audit_to,
            "audit_actions": audit_actions,
            "audit_results": audit_results,
        },
    )


@app.get("/")
def index(
    request: Request,
    q: str | None = None,
    sort: str | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
    session: Session = Depends(get_session),
):
    page_size = 10
    search_query = (q or "").strip()
    clean_sort = normalize_post_sort(sort)
    search_vector = func.to_tsvector(
        "simple",
        func.concat(
            func.coalesce(Post.title, ""),
            " ",
            func.coalesce(cast(Post.tags, String), ""),
        ),
    )

    if search_query:
        search_pattern = f"%{search_query}%"
        fallback_block_match_subquery = (
            select(PostPromptResponseBlock.post_id)
            .where(
                or_(
                    PostPromptResponseBlock.prompt.ilike(search_pattern),
                    PostPromptResponseBlock.response.ilike(search_pattern),
                )
            )
            .distinct()
        )
        fallback_search_filter = or_(
            Post.title.ilike(search_pattern),
            cast(Post.tags, String).ilike(search_pattern),
            Post.id.in_(fallback_block_match_subquery),
        )
        if contains_cjk(search_query):
            search_filter = fallback_search_filter
            total_posts = session.exec(select(func.count()).select_from(Post).where(search_filter)).one()
            posts_query = (
                select(Post)
                .where(search_filter)
                .order_by(desc(Post.created_at))
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        else:
            ts_query = func.websearch_to_tsquery("simple", search_query)
            rank_expr = func.ts_rank(search_vector, ts_query)
            block_search_vector = func.to_tsvector(
                "simple",
                func.concat(
                    func.coalesce(PostPromptResponseBlock.prompt, ""),
                    " ",
                    func.coalesce(PostPromptResponseBlock.response, ""),
                ),
            )
            block_rank_expr = (
                select(
                    func.coalesce(
                        func.sum(
                            func.ts_rank(
                                block_search_vector,
                                ts_query,
                            )
                        ),
                        0.0,
                    )
                )
                .where(PostPromptResponseBlock.post_id == Post.id)
                .scalar_subquery()
            )
            combined_rank_expr = (rank_expr * 2.0) + block_rank_expr
            block_match_subquery = (
                select(PostPromptResponseBlock.post_id)
                .where(block_search_vector.op("@@")(ts_query))
                .distinct()
            )
            fts_search_filter = or_(
                search_vector.op("@@")(ts_query),
                Post.id.in_(block_match_subquery),
            )
            search_filter = or_(fts_search_filter, fallback_search_filter)
            total_posts = session.exec(select(func.count()).select_from(Post).where(search_filter)).one()
            posts_query = (
                select(Post)
                .where(search_filter)
                .order_by(desc(combined_rank_expr), desc(Post.created_at))
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
    else:
        total_posts = session.exec(select(func.count()).select_from(Post)).one()
        hot_score_expr = (
            select(func.coalesce(func.sum(PostVote.vote), 0))
            .where(PostVote.post_id == Post.id)
            .scalar_subquery()
        )
        comment_count_expr = (
            select(func.count())
            .where(PostComment.post_id == Post.id, PostComment.is_deleted.is_(False))
            .scalar_subquery()
        )
        if clean_sort == "hot":
            posts_query = (
                select(Post)
                .order_by(desc(hot_score_expr), desc(Post.created_at))
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        elif clean_sort == "comments":
            posts_query = (
                select(Post)
                .order_by(desc(comment_count_expr), desc(Post.created_at))
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        else:
            posts_query = select(Post).order_by(desc(Post.created_at)).offset((page - 1) * page_size).limit(page_size)

    offset = (page - 1) * page_size

    if total_posts and offset >= total_posts:
        raise HTTPException(status_code=404, detail="page out of range")

    posts = session.exec(posts_query).all()
    post_ids = {post.id for post in posts}
    author_ids = {post.author_user_id for post in posts if post.author_user_id is not None}
    users_by_id = get_users_by_ids(session, author_ids)
    all_post_votes = session.exec(
        select(PostVote)
        .where(PostVote.post_id.in_(post_ids))
        .order_by(PostVote.created_at.asc())
    ).all()
    post_vote_summary: dict[UUID, dict[str, int]] = {
        post_id: {"up": 0, "down": 0} for post_id in post_ids
    }
    for vote in all_post_votes:
        if vote.post_id not in post_ids:
            continue
        if vote.vote == 1:
            post_vote_summary[vote.post_id]["up"] += 1
        elif vote.vote == -1:
            post_vote_summary[vote.post_id]["down"] += 1

    post_cards = [
        {
            "post": post,
            "author_display_name": resolve_effective_display_name(
                linked_user=users_by_id.get(post.author_user_id) if post.author_user_id else None,
                snapshot_name=post.author_username,
            ),
            "vote_up_count": post_vote_summary[post.id]["up"],
            "vote_down_count": post_vote_summary[post.id]["down"],
            "vote_score": post_vote_summary[post.id]["up"] - post_vote_summary[post.id]["down"],
        }
        for post in posts
    ]

    total_pages = (total_posts + page_size - 1) // page_size if total_posts else 0
    prev_params = {"page": page - 1}
    next_params = {"page": page + 1}
    if search_query:
        prev_params["q"] = search_query
        next_params["q"] = search_query
    else:
        prev_params["sort"] = clean_sort
        next_params["sort"] = clean_sort
    prev_url = f"/?{urlencode(prev_params)}" if page > 1 else None
    next_url = f"/?{urlencode(next_params)}" if page < total_pages else None

    return render_template(
        request,
        session,
        "index.html",
        {
            "posts": posts,
            "post_cards": post_cards,
            "q": search_query,
            "sort": clean_sort,
            "sort_options": [
                ("latest", "Latest"),
                ("hot", "Hot"),
                ("comments", "Most Commented"),
            ],
            "is_search": bool(search_query),
            "total_posts": total_posts,
            "page": page,
            "total_pages": total_pages,
            "has_prev": page > 1,
            "has_next": page < total_pages,
            "prev_page": page - 1,
            "next_page": page + 1,
            "prev_url": prev_url,
            "next_url": next_url,
        },
    )


@app.get("/about")
def about(request: Request, session: Session = Depends(get_session)):
    return render_template(request, session, "about.html", {})


@app.get("/robots.txt")
def robots_txt(request: Request):
    base_url = normalized_public_base_url(request)
    lines = [
        "User-agent: *",
        "Allow: /",
        "Disallow: /admin",
        "Disallow: /login",
        "Disallow: /new",
        "Disallow: /account",
        f"Sitemap: {base_url}/sitemap.xml",
    ]
    return Response("\n".join(lines) + "\n", media_type="text/plain")


def format_sitemap_lastmod(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    else:
        value = value.astimezone(timezone.utc)
    return value.isoformat().replace("+00:00", "Z")


@app.get("/sitemap.xml")
def sitemap_xml(request: Request, session: Session = Depends(get_session)):
    base_url = normalized_public_base_url(request)
    posts = session.exec(select(Post)).all()
    posts = sorted(posts, key=lambda post: (post.updated_at, post.created_at, str(post.id)), reverse=True)

    url_entries = [
        {"loc": f"{base_url}/", "lastmod": None},
        {"loc": f"{base_url}/about", "lastmod": None},
    ]
    url_entries.extend(
        {"loc": f"{base_url}/post/{post.id}", "lastmod": post.updated_at or post.created_at}
        for post in posts
    )

    xml_lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">',
    ]
    for entry in url_entries:
        xml_lines.extend(
            [
                "  <url>",
                f"    <loc>{escape(entry['loc'])}</loc>",
            ]
        )
        if entry["lastmod"] is not None:
            xml_lines.append(f"    <lastmod>{format_sitemap_lastmod(entry['lastmod'])}</lastmod>")
        xml_lines.append("  </url>")
    xml_lines.append("</urlset>")
    return Response("\n".join(xml_lines) + "\n", media_type="application/xml")


@app.get("/new")
def new_post_form(request: Request, session: Session = Depends(get_session)):
    current_user = get_optional_user(request, session)
    if current_user is None:
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)
    return render_template(
        request,
        session,
        "new.html",
        {
            "creator_display_name": get_user_display_name(current_user),
            "form_title": "",
            "form_model": "",
            "form_model_version": "",
            "form_tags": "",
            "form_blocks": [{"prompt": "", "response": ""}],
            "post_block_max": POST_CONTENT_BLOCK_MAX,
        },
    )


@app.post("/new")
def create_post(
    request: Request,
    title: Annotated[str, Form(...)],
    prompt: Annotated[list[str] | None, Form()] = None,
    response: Annotated[list[str] | None, Form()] = None,
    csrf_token: Annotated[str | None, Form()] = None,
    model: Annotated[str | None, Form()] = None,
    model_version: Annotated[str | None, Form()] = None,
    tags: Annotated[str, Form()] = "",
    session: Session = Depends(get_session),
):
    require_csrf_or_403(request, csrf_token)
    current_user = get_optional_user(request, session)
    if current_user is None:
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)
    blocks, block_error = parse_prompt_response_blocks(prompt, response)
    clean_title = title.strip()
    clean_model = (model.strip() or None) if model is not None else None
    clean_model_version = (model_version.strip() or None) if model_version is not None else None
    clean_tags = parse_csv_items(tags)

    if not clean_title or block_error:
        return render_template(
            request,
            session,
            "new.html",
            {
                "error": block_error or "title is required",
                "creator_display_name": get_user_display_name(current_user),
                "form_title": clean_title,
                "form_model": clean_model or "",
                "form_model_version": clean_model_version or "",
                "form_tags": ", ".join(clean_tags),
                "form_blocks": build_form_blocks_for_render(prompt, response),
                "post_block_max": POST_CONTENT_BLOCK_MAX,
            },
            status_code=400,
        )

    now = utcnow()
    new_post = Post(
        author_user_id=current_user.id,
        author_username=get_user_display_name(current_user),
        title=clean_title,
        model=clean_model,
        model_version=clean_model_version,
        tags=clean_tags,
        created_at=now,
        updated_at=now,
    )
    session.add(new_post)
    set_post_prompt_response_blocks(session, new_post, blocks, now=now)
    add_audit_log(
        session,
        request,
        action="post_create",
        result="success",
        actor_user=current_user,
        target_type="post",
        target_id=str(new_post.id),
        details={
            "actor_role": current_user.role,
            "post_title": new_post.title,
            "block_count": len(blocks),
        },
    )
    session.commit()
    return RedirectResponse(url=f"/post/{new_post.id}", status_code=status.HTTP_303_SEE_OTHER)


@app.get("/post/{post_id}")
def post_detail(
    post_id: UUID,
    request: Request,
    comment_sort: str = "hot",
    session: Session = Depends(get_session),
):
    post = session.get(Post, post_id)
    if post is None:
        raise HTTPException(status_code=404, detail="Post not found")
    current_user = get_optional_user(request, session)
    return render_post_detail_page(
        request,
        session,
        post,
        current_user,
        comment_sort=comment_sort,
    )


@app.post("/post/{post_id}/comments")
def create_post_comment(
    post_id: UUID,
    request: Request,
    content: Annotated[str, Form(...)],
    parent_comment_id: Annotated[str | None, Form()] = None,
    comment_sort: Annotated[str, Form()] = "hot",
    csrf_token: Annotated[str | None, Form()] = None,
    session: Session = Depends(get_session),
):
    current_user = get_optional_user(request, session)
    if current_user is None:
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)
    require_csrf_or_403(request, csrf_token)

    post = session.get(Post, post_id)
    if post is None:
        raise HTTPException(status_code=404, detail="Post not found")
    clean_comment_sort = normalize_comment_sort(comment_sort)

    clean_content = content.strip()
    if not clean_content:
        return render_post_detail_page(
            request,
            session,
            post,
            current_user,
            status_code=400,
            comment_error="comment content is required",
            comment_sort=clean_comment_sort,
        )
    if len(clean_content) > COMMENT_MAX_LENGTH:
        return render_post_detail_page(
            request,
            session,
            post,
            current_user,
            status_code=400,
            comment_error=f"comment is too long (max {COMMENT_MAX_LENGTH} characters)",
            comment_sort=clean_comment_sort,
        )

    parent_comment: PostComment | None = None
    clean_parent_id = (parent_comment_id or "").strip()
    if clean_parent_id:
        try:
            parent_uuid = UUID(clean_parent_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid parent comment id") from exc
        parent_comment = session.get(PostComment, parent_uuid)
        if parent_comment is None or parent_comment.post_id != post.id:
            raise HTTPException(status_code=404, detail="Parent comment not found")
        if parent_comment.parent_comment_id is not None:
            raise HTTPException(status_code=400, detail="Only one reply level is allowed")
        if parent_comment.is_deleted:
            raise HTTPException(status_code=400, detail="Cannot reply to deleted comment")

    now = utcnow()
    cooldown = get_comment_cooldown(session, user_id=current_user.id, post_id=post.id)
    if cooldown is not None:
        elapsed = (now - cooldown.last_commented_at).total_seconds()
        if elapsed < COMMENT_COOLDOWN_SECONDS:
            remaining_seconds = int(COMMENT_COOLDOWN_SECONDS - elapsed)
            add_audit_log(
                session,
                request,
                action="comment_rate_limited",
                result="denied",
                actor_user=current_user,
                target_type="post",
                target_id=str(post.id),
                details={
                    "actor_role": current_user.role,
                    "remaining_seconds": remaining_seconds,
                },
            )
            session.commit()
            return render_post_detail_page(
                request,
                session,
                post,
                current_user,
                status_code=429,
                comment_error=f"comment cooldown active, try again in {remaining_seconds}s",
                comment_sort=clean_comment_sort,
            )

    comment = PostComment(
        post_id=post.id,
        parent_comment_id=parent_comment.id if parent_comment else None,
        author_user_id=current_user.id,
        author_username=get_user_display_name(current_user),
        content=clean_content,
        is_deleted=False,
        created_at=now,
        updated_at=now,
    )
    session.add(comment)
    if cooldown is None:
        cooldown = CommentCooldown(
            user_id=current_user.id,
            post_id=post.id,
            last_commented_at=now,
        )
    else:
        cooldown.last_commented_at = now
    session.add(cooldown)
    add_audit_log(
        session,
        request,
        action="comment_reply_create" if parent_comment else "comment_create",
        result="success",
        actor_user=current_user,
        target_type="post_comment",
        target_id=str(comment.id),
        details={
            "actor_role": current_user.role,
            "post_id": str(post.id),
            "parent_comment_id": str(parent_comment.id) if parent_comment else "",
        },
    )
    session.commit()
    return RedirectResponse(
        url=build_post_detail_redirect_url(post.id, "#comments", clean_comment_sort),
        status_code=status.HTTP_303_SEE_OTHER,
    )


@app.post("/post/{post_id}/comments/{comment_id}/delete")
def delete_post_comment(
    post_id: UUID,
    comment_id: UUID,
    request: Request,
    comment_sort: Annotated[str, Form()] = "hot",
    csrf_token: Annotated[str | None, Form()] = None,
    session: Session = Depends(get_session),
):
    current_user = get_optional_user(request, session)
    if current_user is None:
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)
    require_csrf_or_403(request, csrf_token)

    post = session.get(Post, post_id)
    if post is None:
        raise HTTPException(status_code=404, detail="Post not found")
    clean_comment_sort = normalize_comment_sort(comment_sort)

    comment = session.get(PostComment, comment_id)
    if comment is None or comment.post_id != post.id:
        raise HTTPException(status_code=404, detail="Comment not found")
    if not can_delete_comment(current_user, comment):
        raise HTTPException(status_code=403, detail="not allowed to delete this comment")
    if comment.is_deleted:
        return RedirectResponse(
            url=build_post_detail_redirect_url(post.id, "#comments", clean_comment_sort),
            status_code=status.HTTP_303_SEE_OTHER,
        )

    comment.is_deleted = True
    comment.content = ""
    comment.updated_at = utcnow()
    session.add(comment)
    add_audit_log(
        session,
        request,
        action="comment_delete",
        result="success",
        actor_user=current_user,
        target_type="post_comment",
        target_id=str(comment.id),
        details={
            "actor_role": current_user.role,
            "post_id": str(post.id),
            "comment_author_user_id": str(comment.author_user_id) if comment.author_user_id else "",
        },
    )
    session.commit()
    return RedirectResponse(
        url=build_post_detail_redirect_url(post.id, "#comments", clean_comment_sort),
        status_code=status.HTTP_303_SEE_OTHER,
    )


@app.post("/post/{post_id}/comments/{comment_id}/vote")
def vote_comment(
    post_id: UUID,
    comment_id: UUID,
    request: Request,
    vote: Annotated[str, Form(...)],
    comment_sort: Annotated[str, Form()] = "hot",
    csrf_token: Annotated[str | None, Form()] = None,
    session: Session = Depends(get_session),
):
    wants_json = is_json_request(request)
    current_user = get_optional_user(request, session)
    if current_user is None:
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)
    require_csrf_or_403(request, csrf_token)

    post = session.get(Post, post_id)
    if post is None:
        raise HTTPException(status_code=404, detail="Post not found")
    clean_comment_sort = normalize_comment_sort(comment_sort)

    comment = session.get(PostComment, comment_id)
    if comment is None or comment.post_id != post.id:
        raise HTTPException(status_code=404, detail="Comment not found")

    clean_vote = vote.strip().lower()
    if clean_vote not in {"up", "down", "clear"}:
        raise HTTPException(status_code=400, detail="Invalid vote action")

    all_votes = session.exec(
        select(CommentVote)
        .where(CommentVote.comment_id == comment.id)
        .order_by(CommentVote.created_at.asc())
    ).all()
    existing_vote = next(
        (item for item in all_votes if item.comment_id == comment.id and item.user_id == current_user.id),
        None,
    )
    before_vote = existing_vote.vote if existing_vote else 0

    requested_vote = 0 if clean_vote == "clear" else (1 if clean_vote == "up" else -1)
    should_clear = requested_vote == 0 or before_vote == requested_vote

    if should_clear:
        if existing_vote is not None:
            session.delete(existing_vote)
        add_audit_log(
            session,
            request,
            action="comment_vote_clear",
            result="success",
            actor_user=current_user,
            target_type="post_comment",
            target_id=str(comment.id),
            details={
                "actor_role": current_user.role,
                "post_id": str(post.id),
                "vote_before": before_vote,
                "vote_after": 0,
            },
        )
        session.commit()
        if wants_json:
            votes = get_comment_votes(session, {comment.id})
            upvote_count = sum(1 for item in votes if item.vote == 1)
            downvote_count = sum(1 for item in votes if item.vote == -1)
            return JSONResponse(
                {
                    "ok": True,
                    "scope": "comment",
                    "post_id": str(post.id),
                    "comment_id": str(comment.id),
                    "my_vote": 0,
                    "upvote_count": upvote_count,
                    "downvote_count": downvote_count,
                    "score": upvote_count - downvote_count,
                }
            )
        return RedirectResponse(
            url=build_post_detail_redirect_url(post.id, "#comments", clean_comment_sort),
            status_code=status.HTTP_303_SEE_OTHER,
        )

    after_vote = requested_vote
    if existing_vote is None:
        existing_vote = CommentVote(
            comment_id=comment.id,
            user_id=current_user.id,
            vote=after_vote,
            created_at=utcnow(),
            updated_at=utcnow(),
        )
    else:
        existing_vote.vote = after_vote
        existing_vote.updated_at = utcnow()
    session.add(existing_vote)
    add_audit_log(
        session,
        request,
        action="comment_vote_set",
        result="success",
        actor_user=current_user,
        target_type="post_comment",
        target_id=str(comment.id),
        details={
            "actor_role": current_user.role,
            "post_id": str(post.id),
            "vote_before": before_vote,
            "vote_after": after_vote,
        },
    )
    session.commit()
    if wants_json:
        votes = get_comment_votes(session, {comment.id})
        upvote_count = sum(1 for item in votes if item.vote == 1)
        downvote_count = sum(1 for item in votes if item.vote == -1)
        return JSONResponse(
            {
                "ok": True,
                "scope": "comment",
                "post_id": str(post.id),
                "comment_id": str(comment.id),
                "my_vote": after_vote,
                "upvote_count": upvote_count,
                "downvote_count": downvote_count,
                "score": upvote_count - downvote_count,
            }
        )
    return RedirectResponse(
        url=build_post_detail_redirect_url(post.id, "#comments", clean_comment_sort),
        status_code=status.HTTP_303_SEE_OTHER,
    )


@app.post("/post/{post_id}/vote")
def vote_post(
    post_id: UUID,
    request: Request,
    vote: Annotated[str, Form(...)],
    comment_sort: Annotated[str, Form()] = "hot",
    csrf_token: Annotated[str | None, Form()] = None,
    session: Session = Depends(get_session),
):
    wants_json = is_json_request(request)
    current_user = get_optional_user(request, session)
    if current_user is None:
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)
    require_csrf_or_403(request, csrf_token)

    post = session.get(Post, post_id)
    if post is None:
        raise HTTPException(status_code=404, detail="Post not found")
    clean_comment_sort = normalize_comment_sort(comment_sort)

    clean_vote = vote.strip().lower()
    if clean_vote not in {"up", "down", "clear"}:
        raise HTTPException(status_code=400, detail="Invalid vote action")

    votes = get_post_votes(session, post.id)
    existing_vote = next((item for item in votes if item.user_id == current_user.id), None)
    before_vote = existing_vote.vote if existing_vote else 0

    requested_vote = 0 if clean_vote == "clear" else (1 if clean_vote == "up" else -1)
    should_clear = requested_vote == 0 or before_vote == requested_vote

    if should_clear:
        if existing_vote is not None:
            session.delete(existing_vote)
        add_audit_log(
            session,
            request,
            action="post_vote_clear",
            result="success",
            actor_user=current_user,
            target_type="post",
            target_id=str(post.id),
            details={
                "actor_role": current_user.role,
                "post_id": str(post.id),
                "vote_before": before_vote,
                "vote_after": 0,
            },
        )
        session.commit()
        if wants_json:
            updated_votes = get_post_votes(session, post.id)
            upvote_count = sum(1 for item in updated_votes if item.vote == 1)
            downvote_count = sum(1 for item in updated_votes if item.vote == -1)
            return JSONResponse(
                {
                    "ok": True,
                    "scope": "post",
                    "post_id": str(post.id),
                    "my_vote": 0,
                    "upvote_count": upvote_count,
                    "downvote_count": downvote_count,
                    "score": upvote_count - downvote_count,
                }
            )
        return RedirectResponse(
            url=build_post_detail_redirect_url(post.id, "#votes", clean_comment_sort),
            status_code=status.HTTP_303_SEE_OTHER,
        )

    after_vote = requested_vote
    if existing_vote is None:
        existing_vote = PostVote(
            post_id=post.id,
            user_id=current_user.id,
            vote=after_vote,
            created_at=utcnow(),
            updated_at=utcnow(),
        )
    else:
        existing_vote.vote = after_vote
        existing_vote.updated_at = utcnow()
    session.add(existing_vote)
    add_audit_log(
        session,
        request,
        action="post_vote_set",
        result="success",
        actor_user=current_user,
        target_type="post",
        target_id=str(post.id),
        details={
            "actor_role": current_user.role,
            "post_id": str(post.id),
            "vote_before": before_vote,
            "vote_after": after_vote,
        },
    )
    session.commit()
    if wants_json:
        updated_votes = get_post_votes(session, post.id)
        upvote_count = sum(1 for item in updated_votes if item.vote == 1)
        downvote_count = sum(1 for item in updated_votes if item.vote == -1)
        return JSONResponse(
            {
                "ok": True,
                "scope": "post",
                "post_id": str(post.id),
                "my_vote": after_vote,
                "upvote_count": upvote_count,
                "downvote_count": downvote_count,
                "score": upvote_count - downvote_count,
            }
        )
    return RedirectResponse(
        url=build_post_detail_redirect_url(post.id, "#votes", clean_comment_sort),
        status_code=status.HTTP_303_SEE_OTHER,
    )


@app.get("/post/{post_id}/edit")
def edit_post_form(post_id: UUID, request: Request, session: Session = Depends(get_session)):
    current_user = get_optional_user(request, session)
    if current_user is None:
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)

    post = session.get(Post, post_id)
    if post is None:
        raise HTTPException(status_code=404, detail="Post not found")
    if not can_edit_post(current_user, post):
        raise HTTPException(status_code=403, detail="not allowed to edit this post")
    blocks = get_post_prompt_response_blocks(session, post.id)
    if not blocks:
        raise HTTPException(status_code=500, detail="Post content blocks are missing")
    form_blocks = [{"prompt": block.prompt, "response": block.response} for block in blocks]

    return render_template(
        request,
        session,
        "post_edit.html",
        {
            "post": post,
            "editor_display_name": get_user_display_name(current_user),
            "form_title": post.title,
            "form_blocks": form_blocks,
            "form_model": post.model or "",
            "form_model_version": post.model_version or "",
            "form_tags": ", ".join(post.tags) if post.tags else "",
            "post_block_max": POST_CONTENT_BLOCK_MAX,
        },
    )


@app.post("/post/{post_id}/edit")
def edit_post(
    post_id: UUID,
    request: Request,
    title: Annotated[str, Form(...)],
    prompt: Annotated[list[str] | None, Form()] = None,
    response: Annotated[list[str] | None, Form()] = None,
    csrf_token: Annotated[str | None, Form()] = None,
    model: Annotated[str | None, Form()] = None,
    model_version: Annotated[str | None, Form()] = None,
    tags: Annotated[str, Form()] = "",
    session: Session = Depends(get_session),
):
    require_csrf_or_403(request, csrf_token)
    current_user = get_optional_user(request, session)
    if current_user is None:
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)

    post = session.get(Post, post_id)
    if post is None:
        raise HTTPException(status_code=404, detail="Post not found")
    if not can_edit_post(current_user, post):
        raise HTTPException(status_code=403, detail="not allowed to edit this post")

    clean_title = title.strip()
    blocks, block_error = parse_prompt_response_blocks(prompt, response)
    clean_model = (model.strip() or None) if model is not None else None
    clean_model_version = (model_version.strip() or None) if model_version is not None else None
    clean_tags = parse_csv_items(tags)

    if not clean_title or block_error:
        return render_template(
            request,
            session,
            "post_edit.html",
            {
                "post": post,
                "error": block_error or "title is required",
                "editor_display_name": get_user_display_name(current_user),
                "form_title": clean_title,
                "form_blocks": build_form_blocks_for_render(prompt, response),
                "form_model": clean_model or "",
                "form_model_version": clean_model_version or "",
                "form_tags": ", ".join(clean_tags),
                "post_block_max": POST_CONTENT_BLOCK_MAX,
            },
            status_code=400,
        )

    current_blocks = get_post_prompt_response_blocks(session, post.id)
    previous_blocks_signature = "||".join(
        f"{block.position}:{block.prompt}=>{block.response}" for block in current_blocks
    )
    next_blocks_signature = "||".join(
        f"{idx}:{block['prompt']}=>{block['response']}" for idx, block in enumerate(blocks, start=1)
    )
    previous_values = {
        "title": post.title,
        "model": post.model,
        "model_version": post.model_version,
        "tags": post.tags,
    }
    changed_fields = []
    if previous_values["title"] != clean_title:
        changed_fields.append("title")
    if previous_blocks_signature != next_blocks_signature:
        changed_fields.append("prompt_response_blocks")
    if previous_values["model"] != clean_model:
        changed_fields.append("model")
    if previous_values["model_version"] != clean_model_version:
        changed_fields.append("model_version")
    if previous_values["tags"] != clean_tags:
        changed_fields.append("tags")
    if not changed_fields:
        return render_template(
            request,
            session,
            "post_edit.html",
            {
                "post": post,
                "error": "no changes detected",
                "editor_display_name": get_user_display_name(current_user),
                "form_title": clean_title,
                "form_blocks": blocks,
                "form_model": clean_model or "",
                "form_model_version": clean_model_version or "",
                "form_tags": ", ".join(clean_tags),
                "post_block_max": POST_CONTENT_BLOCK_MAX,
            },
            status_code=400,
        )

    now = utcnow()
    post.title = clean_title
    post.model = clean_model
    post.model_version = clean_model_version
    post.tags = clean_tags
    post.updated_at = now
    sync_post_prompt_response_blocks_in_place(session, post, blocks, now=now)
    session.add(post)

    add_audit_log(
        session,
        request,
        action="post_edit",
        result="success",
        actor_user=current_user,
        target_type="post",
        target_id=str(post.id),
        details={
            "actor_role": current_user.role,
            "post_title_before": previous_values["title"],
            "changed_fields": ",".join(changed_fields),
        },
    )
    session.commit()
    return RedirectResponse(url=f"/post/{post.id}", status_code=status.HTTP_303_SEE_OTHER)


@app.get("/post/{post_id}/delete")
def delete_post_confirm(post_id: UUID, request: Request, session: Session = Depends(get_session)):
    current_user = get_optional_user(request, session)
    if current_user is None:
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)

    post = session.get(Post, post_id)
    if post is None:
        raise HTTPException(status_code=404, detail="Post not found")
    if not can_delete_post(current_user, post):
        raise HTTPException(status_code=403, detail="not allowed to delete this post")

    return render_template(
        request,
        session,
        "post_delete_confirm.html",
        {
            "post": post,
            "post_author_display_name": resolve_effective_display_name(
                linked_user=session.get(User, post.author_user_id) if post.author_user_id else None,
                snapshot_name=post.author_username,
            ),
        },
    )


@app.post("/post/{post_id}/delete")
def delete_post(
    post_id: UUID,
    request: Request,
    csrf_token: Annotated[str | None, Form()] = None,
    session: Session = Depends(get_session),
):
    current_user = get_optional_user(request, session)
    if current_user is None:
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)
    require_csrf_or_403(request, csrf_token)

    post = session.get(Post, post_id)
    if post is None:
        raise HTTPException(status_code=404, detail="Post not found")
    if not can_delete_post(current_user, post):
        raise HTTPException(status_code=403, detail="not allowed to delete this post")

    add_audit_log(
        session,
        request,
        action="post_delete",
        result="success",
        actor_user=current_user,
        target_type="post",
        target_id=str(post.id),
        details={
            "post_title": post.title,
            "post_author_user_id": str(post.author_user_id) if post.author_user_id else "",
            "post_author_username": post.author_username or "",
            "actor_role": current_user.role,
        },
    )
    session.delete(post)
    session.commit()
    return RedirectResponse(url="/", status_code=status.HTTP_303_SEE_OTHER)


@app.get("/login")
def login_form(request: Request, session: Session = Depends(get_session)):
    if get_optional_user(request, session):
        return RedirectResponse(url="/", status_code=status.HTTP_303_SEE_OTHER)
    return render_template(request, session, "login.html", {})


@app.post("/login")
def login(
    request: Request,
    username: Annotated[str, Form(...)],
    password: Annotated[str, Form(...)],
    csrf_token: Annotated[str | None, Form()] = None,
    session: Session = Depends(get_session),
):
    require_csrf_or_403(request, csrf_token)
    clean_username = username.strip()
    rate_limit_key = login_rate_limit_key(request, clean_username)

    if LOGIN_RATE_LIMITER.is_limited(rate_limit_key):
        add_audit_log(
            session,
            request,
            action="login_fail",
            result="rate_limited",
            actor_username=clean_username,
            target_type="user",
            target_id=clean_username or None,
        )
        session.commit()
        return render_template(
            request,
            session,
            "login.html",
            {"error": "Too many login attempts. Please try again later."},
            status_code=429,
        )

    user = session.exec(select(User).where(User.username == clean_username)).first()
    if user is None or not user.is_active or not verify_password(password, user.password_hash):
        LOGIN_RATE_LIMITER.add_failure(rate_limit_key)
        add_audit_log(
            session,
            request,
            action="login_fail",
            result="invalid_credentials",
            actor_username=clean_username,
            target_type="user",
            target_id=clean_username or None,
        )
        session.commit()
        return render_template(
            request,
            session,
            "login.html",
            {"error": "Invalid credentials"},
            status_code=401,
        )

    LOGIN_RATE_LIMITER.clear(rate_limit_key)
    add_audit_log(
        session,
        request,
        action="login_success",
        result="success",
        actor_user=user,
        target_type="user",
        target_id=str(user.id),
    )
    session.commit()

    response = RedirectResponse(url="/", status_code=status.HTTP_303_SEE_OTHER)
    set_login_cookie(response, user.id)
    return response


@app.post("/logout")
def logout(request: Request, csrf_token: Annotated[str | None, Form()] = None):
    require_csrf_or_403(request, csrf_token)
    response = RedirectResponse(url="/", status_code=status.HTTP_303_SEE_OTHER)
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    response.delete_cookie(key=CSRF_COOKIE_NAME, path="/")
    return response


@app.get("/account/password")
def account_password_form(request: Request, session: Session = Depends(get_session)):
    current_user = get_optional_user(request, session)
    if current_user is None:
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)
    return render_account_password_page(request, session, current_user)


@app.get("/account")
def account_form(
    request: Request,
    updated: int = 0,
    session: Session = Depends(get_session),
):
    current_user = get_optional_user(request, session)
    if current_user is None:
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)
    return render_account_page(
        request,
        session,
        current_user,
        profile_success="display name updated" if updated else None,
    )


@app.post("/account")
def account_update(
    request: Request,
    display_name: Annotated[str | None, Form()] = None,
    csrf_token: Annotated[str | None, Form()] = None,
    session: Session = Depends(get_session),
):
    require_csrf_or_403(request, csrf_token)
    current_user = get_optional_user(request, session)
    if current_user is None:
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)

    clean_display_name, display_name_error = normalize_display_name_form(display_name)
    if display_name_error:
        return render_account_page(
            request,
            session,
            current_user,
            status_code=400,
            profile_error=display_name_error,
            form_display_name=(display_name or "").strip(),
        )

    if current_user.display_name == clean_display_name:
        return render_account_page(
            request,
            session,
            current_user,
            status_code=400,
            profile_error="no changes detected",
            form_display_name=(display_name or "").strip(),
        )

    current_user.display_name = clean_display_name
    current_user.updated_at = utcnow()
    session.add(current_user)
    add_audit_log(
        session,
        request,
        action="account_display_name_update",
        result="success",
        actor_user=current_user,
        target_type="user",
        target_id=str(current_user.id),
        details={"new_display_name": clean_display_name or ""},
    )
    session.commit()
    return RedirectResponse(url="/account?updated=1", status_code=status.HTTP_303_SEE_OTHER)


@app.post("/account/password")
def account_password_update(
    request: Request,
    current_password: Annotated[str, Form(...)],
    new_password: Annotated[str, Form(...)],
    confirm_new_password: Annotated[str, Form(...)],
    csrf_token: Annotated[str | None, Form()] = None,
    session: Session = Depends(get_session),
):
    require_csrf_or_403(request, csrf_token)
    current_user = get_optional_user(request, session)
    if current_user is None:
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)

    if not verify_password(current_password, current_user.password_hash):
        return render_account_password_page(
            request,
            session,
            current_user,
            status_code=400,
            password_error="current password is incorrect",
        )

    validation_error = validate_new_password_form(
        new_password=new_password,
        confirm_new_password=confirm_new_password,
        existing_password_hash=current_user.password_hash,
    )
    if validation_error:
        return render_account_password_page(
            request,
            session,
            current_user,
            status_code=400,
            password_error=validation_error,
        )

    current_user.password_hash = hash_password(new_password)
    current_user.updated_at = utcnow()
    session.add(current_user)
    add_audit_log(
        session,
        request,
        action="password_change_self",
        result="success",
        actor_user=current_user,
        target_type="user",
        target_id=str(current_user.id),
        details={
            "actor_role": current_user.role,
            "target_username": current_user.username,
        },
    )
    session.commit()

    response = RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    response.delete_cookie(key=CSRF_COOKIE_NAME, path="/")
    return response


@app.get("/admin")
def admin_dashboard(
    request: Request,
    session: Session = Depends(get_session),
):
    current_user = require_admin_user(request, session)
    if isinstance(current_user, RedirectResponse):
        return current_user
    return render_template(request, session, "admin_dashboard.html", {})


@app.get("/admin/users")
def admin_users(request: Request, session: Session = Depends(get_session)):
    current_user = require_admin_user(request, session)
    if isinstance(current_user, RedirectResponse):
        return current_user
    return render_admin_users_page(request, session, current_user)


@app.get("/admin/audit")
def admin_audit_logs(
    request: Request,
    audit_action: str = "",
    audit_result: str = "",
    audit_actor: str = "",
    audit_from: str = "",
    audit_to: str = "",
    audit_page: Annotated[int, Query(ge=1)] = 1,
    session: Session = Depends(get_session),
):
    current_user = require_admin_user(request, session)
    if isinstance(current_user, RedirectResponse):
        return current_user
    return render_admin_audit_page(
        request,
        session,
        current_user,
        audit_action=audit_action,
        audit_result=audit_result,
        audit_actor=audit_actor,
        audit_from=audit_from,
        audit_to=audit_to,
        audit_page=audit_page,
    )


@app.post("/admin/users/create")
def admin_create_user(
    request: Request,
    username: Annotated[str, Form(...)],
    password: Annotated[str, Form(...)],
    role: Annotated[str, Form(...)],
    display_name: Annotated[str | None, Form()] = None,
    csrf_token: Annotated[str | None, Form()] = None,
    session: Session = Depends(get_session),
):
    require_csrf_or_403(request, csrf_token)
    current_user = require_admin_user(request, session)
    if isinstance(current_user, RedirectResponse):
        return current_user

    clean_username, username_error = normalize_username_form(username)
    if username_error:
        return render_admin_users_page(
            request,
            session,
            current_user,
            status_code=400,
            user_error=username_error,
        )
    clean_display_name, display_name_error = normalize_display_name_form(display_name)
    if not password:
        return render_admin_users_page(
            request,
            session,
            current_user,
            status_code=400,
            user_error="password is required",
        )
    if display_name_error:
        return render_admin_users_page(
            request,
            session,
            current_user,
            status_code=400,
            user_error=display_name_error,
        )

    try:
        clean_role = validate_role_or_400(role)
        validate_password_strength(password)
    except (HTTPException, ValueError) as exc:
        message = exc.detail if isinstance(exc, HTTPException) else str(exc)
        return render_admin_users_page(
            request,
            session,
            current_user,
            status_code=400,
            user_error=message,
        )

    existing = session.exec(select(User).where(User.username == clean_username)).first()
    if existing:
        return render_admin_users_page(
            request,
            session,
            current_user,
            status_code=400,
            user_error="username already exists",
        )

    user = User(
        username=clean_username,
        display_name=clean_display_name,
        password_hash=hash_password(password),
        role=clean_role,
        is_active=True,
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    add_audit_log(
        session,
        request,
        action="admin_create_user",
        result="success",
        actor_user=current_user,
        target_type="user",
        target_id=str(user.id),
        details={"new_role": clean_role, "username": clean_username, "display_name": clean_display_name or ""},
    )
    session.add(user)
    session.commit()
    return RedirectResponse(url="/admin/users", status_code=status.HTTP_303_SEE_OTHER)


@app.post("/admin/users/{user_id}/role")
def admin_update_user_role(
    user_id: UUID,
    request: Request,
    role: Annotated[str, Form(...)],
    csrf_token: Annotated[str | None, Form()] = None,
    session: Session = Depends(get_session),
):
    require_csrf_or_403(request, csrf_token)
    current_user = require_admin_user(request, session)
    if isinstance(current_user, RedirectResponse):
        return current_user

    target = session.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="User not found")

    old_role = target.role
    target.role = validate_role_or_400(role)
    target.updated_at = utcnow()
    add_audit_log(
        session,
        request,
        action="admin_role_change",
        result="success",
        actor_user=current_user,
        target_type="user",
        target_id=str(target.id),
        details={"old_role": old_role, "new_role": target.role, "username": target.username},
    )
    session.add(target)
    session.commit()
    return RedirectResponse(url="/admin/users", status_code=status.HTTP_303_SEE_OTHER)


@app.post("/admin/users/{user_id}/password")
def admin_reset_user_password(
    user_id: UUID,
    request: Request,
    new_password: Annotated[str, Form(...)],
    confirm_new_password: Annotated[str, Form(...)],
    csrf_token: Annotated[str | None, Form()] = None,
    session: Session = Depends(get_session),
):
    require_csrf_or_403(request, csrf_token)
    current_user = require_admin_user(request, session)
    if isinstance(current_user, RedirectResponse):
        return current_user

    target = session.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="User not found")

    validation_error = validate_new_password_form(
        new_password=new_password,
        confirm_new_password=confirm_new_password,
        existing_password_hash=target.password_hash,
    )
    if validation_error:
        return render_admin_users_page(
            request,
            session,
            current_user,
            status_code=400,
            user_error=f"password reset failed for {target.username}: {validation_error}",
        )

    target.password_hash = hash_password(new_password)
    target.updated_at = utcnow()
    session.add(target)
    add_audit_log(
        session,
        request,
        action="admin_password_reset",
        result="success",
        actor_user=current_user,
        target_type="user",
        target_id=str(target.id),
        details={
            "actor_role": current_user.role,
            "target_username": target.username,
        },
    )
    session.commit()
    return RedirectResponse(url="/admin/users", status_code=status.HTTP_303_SEE_OTHER)


@app.post("/admin/users/{user_id}/disable")
def admin_disable_user(
    user_id: UUID,
    request: Request,
    csrf_token: Annotated[str | None, Form()] = None,
    session: Session = Depends(get_session),
):
    require_csrf_or_403(request, csrf_token)
    current_user = require_admin_user(request, session)
    if isinstance(current_user, RedirectResponse):
        return current_user

    target = session.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="User not found")
    if target.id == current_user.id:
        raise HTTPException(status_code=400, detail="Cannot disable self")

    target.is_active = False
    target.updated_at = utcnow()
    add_audit_log(
        session,
        request,
        action="admin_disable_user",
        result="success",
        actor_user=current_user,
        target_type="user",
        target_id=str(target.id),
        details={"username": target.username},
    )
    session.add(target)
    session.commit()
    return RedirectResponse(url="/admin/users", status_code=status.HTTP_303_SEE_OTHER)


@app.post("/admin/users/{user_id}/enable")
def admin_enable_user(
    user_id: UUID,
    request: Request,
    csrf_token: Annotated[str | None, Form()] = None,
    session: Session = Depends(get_session),
):
    require_csrf_or_403(request, csrf_token)
    current_user = require_admin_user(request, session)
    if isinstance(current_user, RedirectResponse):
        return current_user

    target = session.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="User not found")

    target.is_active = True
    target.updated_at = utcnow()
    add_audit_log(
        session,
        request,
        action="admin_enable_user",
        result="success",
        actor_user=current_user,
        target_type="user",
        target_id=str(target.id),
        details={"username": target.username},
    )
    session.add(target)
    session.commit()
    return RedirectResponse(url="/admin/users", status_code=status.HTTP_303_SEE_OTHER)
