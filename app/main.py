import os
from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI, Form, HTTPException, Request, status
from fastapi.staticfiles import StaticFiles
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import desc
from sqlmodel import Session, select

from app.db import get_session, init_db
from app.models import (
    ALLOWED_ROLES,
    ALLOWED_STATUSES,
    ROLE_OPTIONS,
    STATUS_OPTIONS,
    Post,
    User,
    Verification,
    utcnow,
)
from app.security import (
    create_session_token,
    hash_password,
    read_session_token,
    validate_password_strength,
    verify_password,
)

app = FastAPI(title="AskLog")
app.mount("/static", StaticFiles(directory="app/static"), name="static")
templates = Jinja2Templates(directory="app/templates")

VERIFY_ROLES = {"expert", "admin"}
SESSION_COOKIE_NAME = os.getenv("ASKLOG_SESSION_COOKIE_NAME", "asklog_session")


@app.on_event("startup")
def on_startup() -> None:
    init_db()


def validate_status_or_400(candidate: str) -> str:
    if candidate not in ALLOWED_STATUSES:
        raise HTTPException(status_code=400, detail=f"Invalid status: {candidate}")
    return candidate


def validate_role_or_400(candidate: str) -> str:
    if candidate not in ALLOWED_ROLES:
        raise HTTPException(status_code=400, detail=f"Invalid role: {candidate}")
    return candidate


def parse_csv_items(raw: str) -> list[str]:
    if not raw.strip():
        return []
    return [item.strip() for item in raw.split(",") if item.strip()]


def parse_checklist_keys(raw: str) -> dict[str, bool]:
    keys = parse_csv_items(raw)
    return {key: True for key in keys}


def get_optional_user(request: Request, session: Session) -> User | None:
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        return None

    user_id = read_session_token(token)
    if not user_id:
        return None

    user = session.get(User, user_id)
    if user is None or not user.is_active:
        return None
    return user


def set_login_cookie(response: RedirectResponse, user_id: UUID) -> None:
    token = create_session_token(user_id)
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        secure=False,
        samesite="lax",
        max_age=60 * 60 * 24 * 7,
        path="/",
    )


def render_template(
    request: Request,
    session: Session,
    template_name: str,
    context: dict,
    status_code: int = 200,
):
    current_user = get_optional_user(request, session)
    merged = {"request": request, "current_user": current_user, **context}
    return templates.TemplateResponse(template_name, merged, status_code=status_code)


def require_admin_user(request: Request, session: Session) -> User | RedirectResponse:
    current_user = get_optional_user(request, session)
    if current_user is None:
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="admin role is required")
    return current_user


def render_admin_users_page(
    request: Request,
    session: Session,
    current_user: User,
    status_code: int = 200,
    error: str | None = None,
):
    users = session.exec(select(User).order_by(User.created_at.desc())).all()
    return templates.TemplateResponse(
        "admin_users.html",
        {
            "request": request,
            "current_user": current_user,
            "users": users,
            "role_options": ROLE_OPTIONS,
            "error": error,
        },
        status_code=status_code,
    )


@app.get("/")
def index(request: Request, session: Session = Depends(get_session)):
    posts = session.exec(select(Post).order_by(desc(Post.created_at))).all()
    return render_template(request, session, "index.html", {"posts": posts})


@app.get("/verified")
def verified(request: Request, session: Session = Depends(get_session)):
    posts = session.exec(
        select(Post).where(Post.status == "expert_verified").order_by(desc(Post.created_at))
    ).all()
    return render_template(request, session, "verified.html", {"posts": posts})


@app.get("/about")
def about(request: Request, session: Session = Depends(get_session)):
    return render_template(request, session, "about.html", {})


@app.get("/new")
def new_post_form(request: Request, session: Session = Depends(get_session)):
    return render_template(request, session, "new.html", {})


@app.post("/new")
def create_post(
    request: Request,
    title: Annotated[str, Form(...)],
    prompt: Annotated[str, Form(...)],
    response: Annotated[str, Form(...)],
    model: Annotated[str | None, Form()] = None,
    model_version: Annotated[str | None, Form()] = None,
    tags: Annotated[str, Form()] = "",
    session: Session = Depends(get_session),
):
    if not title.strip() or not prompt.strip() or not response.strip():
        return render_template(
            request,
            session,
            "new.html",
            {"error": "title, prompt, response are required"},
            status_code=400,
        )

    new_post = Post(
        title=title.strip(),
        prompt=prompt.strip(),
        response=response.strip(),
        model=(model.strip() or None) if model is not None else None,
        model_version=(model_version.strip() or None) if model_version is not None else None,
        tags=parse_csv_items(tags),
        status="unverified",
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    session.add(new_post)
    session.commit()
    session.refresh(new_post)
    return RedirectResponse(url=f"/post/{new_post.id}", status_code=status.HTTP_303_SEE_OTHER)


@app.get("/post/{post_id}")
def post_detail(post_id: UUID, request: Request, session: Session = Depends(get_session)):
    post = session.get(Post, post_id)
    if post is None:
        raise HTTPException(status_code=404, detail="Post not found")

    current_user = get_optional_user(request, session)
    can_verify = bool(current_user and current_user.role in VERIFY_ROLES)

    verifications = session.exec(
        select(Verification).where(Verification.post_id == post_id).order_by(desc(Verification.created_at))
    ).all()

    return templates.TemplateResponse(
        "post.html",
        {
            "request": request,
            "current_user": current_user,
            "post": post,
            "verifications": verifications,
            "allowed_statuses": STATUS_OPTIONS,
            "can_verify": can_verify,
        },
    )


@app.post("/post/{post_id}/verify")
def create_verification(
    post_id: UUID,
    request: Request,
    new_status: Annotated[str, Form(...)],
    checklist_keys: Annotated[str, Form()] = "",
    note: Annotated[str | None, Form()] = None,
    session: Session = Depends(get_session),
):
    current_user = get_optional_user(request, session)
    if current_user is None:
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)
    if current_user.role not in VERIFY_ROLES:
        raise HTTPException(status_code=403, detail="expert or admin role is required")

    status_value = validate_status_or_400(new_status)
    post = session.get(Post, post_id)
    if post is None:
        raise HTTPException(status_code=404, detail="Post not found")

    verification = Verification(
        post_id=post.id,
        reviewer_user_id=current_user.id,
        reviewer_name=current_user.username,
        checklist=parse_checklist_keys(checklist_keys),
        note=(note.strip() or None) if note is not None else None,
        new_status=status_value,
        created_at=utcnow(),
    )

    post.status = status_value
    post.updated_at = utcnow()
    session.add(verification)
    session.add(post)
    session.commit()
    return RedirectResponse(url=f"/post/{post_id}", status_code=status.HTTP_303_SEE_OTHER)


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
    session: Session = Depends(get_session),
):
    user = session.exec(select(User).where(User.username == username.strip())).first()
    if user is None or not user.is_active or not verify_password(password, user.password_hash):
        return render_template(
            request,
            session,
            "login.html",
            {"error": "Invalid credentials"},
            status_code=401,
        )

    response = RedirectResponse(url="/", status_code=status.HTTP_303_SEE_OTHER)
    set_login_cookie(response, user.id)
    return response


@app.post("/logout")
def logout():
    response = RedirectResponse(url="/", status_code=status.HTTP_303_SEE_OTHER)
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    return response


@app.get("/admin/users")
def admin_users(request: Request, session: Session = Depends(get_session)):
    current_user = require_admin_user(request, session)
    if isinstance(current_user, RedirectResponse):
        return current_user
    return render_admin_users_page(request, session, current_user)


@app.post("/admin/users/create")
def admin_create_user(
    request: Request,
    username: Annotated[str, Form(...)],
    password: Annotated[str, Form(...)],
    role: Annotated[str, Form(...)],
    session: Session = Depends(get_session),
):
    current_user = require_admin_user(request, session)
    if isinstance(current_user, RedirectResponse):
        return current_user

    clean_username = username.strip()
    if not clean_username or not password:
        return render_admin_users_page(
            request,
            session,
            current_user,
            status_code=400,
            error="username and password are required",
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
            error=message,
        )

    existing = session.exec(select(User).where(User.username == clean_username)).first()
    if existing:
        return render_admin_users_page(
            request,
            session,
            current_user,
            status_code=400,
            error="username already exists",
        )

    user = User(
        username=clean_username,
        password_hash=hash_password(password),
        role=clean_role,
        is_active=True,
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    session.add(user)
    session.commit()
    return RedirectResponse(url="/admin/users", status_code=status.HTTP_303_SEE_OTHER)


@app.post("/admin/users/{user_id}/role")
def admin_update_user_role(
    user_id: UUID,
    request: Request,
    role: Annotated[str, Form(...)],
    session: Session = Depends(get_session),
):
    current_user = require_admin_user(request, session)
    if isinstance(current_user, RedirectResponse):
        return current_user

    target = session.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="User not found")

    target.role = validate_role_or_400(role)
    target.updated_at = utcnow()
    session.add(target)
    session.commit()
    return RedirectResponse(url="/admin/users", status_code=status.HTTP_303_SEE_OTHER)


@app.post("/admin/users/{user_id}/disable")
def admin_disable_user(user_id: UUID, request: Request, session: Session = Depends(get_session)):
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
    session.add(target)
    session.commit()
    return RedirectResponse(url="/admin/users", status_code=status.HTTP_303_SEE_OTHER)


@app.post("/admin/users/{user_id}/enable")
def admin_enable_user(user_id: UUID, request: Request, session: Session = Depends(get_session)):
    current_user = require_admin_user(request, session)
    if isinstance(current_user, RedirectResponse):
        return current_user

    target = session.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="User not found")

    target.is_active = True
    target.updated_at = utcnow()
    session.add(target)
    session.commit()
    return RedirectResponse(url="/admin/users", status_code=status.HTTP_303_SEE_OTHER)
