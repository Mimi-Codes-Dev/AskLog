# AskLog Project Snapshot

Last updated: 2026-03-05

## 1) Product Goal
- AskLog is a FastAPI web app for storing and browsing human-written AI prompt/response posts.
- The app does not generate AI output. It archives and manages user-submitted content.

## 2) System Architecture
- Runtime stack:
  - Backend: FastAPI + SQLModel + SQLAlchemy
  - Database: PostgreSQL
  - Templates: Jinja2 SSR
  - Frontend behavior: vanilla JS
- Entrypoints:
  - Local/container: `app.main:app`
  - Vercel serverless: `api/index.py` -> imports `app.main:app`
- Main flow:
  - HTTP request -> route handler in `app/main.py`
  - business logic + permission checks
  - DB access through `Session` from `app/db.py`
  - render Jinja template or redirect

## 3) Module Map
- `app/main.py`: routes, authorization checks, CSRF/session validation, search/sort logic, audit logging.
- `app/db.py`: engine init, startup migrations, legacy data backfill, bootstrap admin creation.
- `app/models.py`: SQLModel tables and DB constraints.
- `app/security.py`: password hash/verify, password policy, signed session token, signed CSRF token.
- `app/rate_limit.py`: in-memory login rate limiter (`IP + username` key).
- `app/templates/*.html`: SSR pages for index/post/login/admin flows.
- `app/static/js/*.js`: theme toggle, localized time, post page interactions, prompt/response block editor.
  - includes `google_tag.js` bootstrap for GA4 when production analytics is enabled.
- `app/static/css/style.css`: design tokens and page/component styles (light/dark theme).
- `app/static/manifest.webmanifest`: web app metadata for browser/site install surfaces.
- `scripts/seed_local_data.py`: creates deterministic local writer + sample post for smoke testing.

## 4) Public HTTP Surface
- Public routes:
  - `GET /`
  - `GET /about`
  - `GET /robots.txt`
  - `GET /sitemap.xml`
  - `GET /post/{post_id}`
  - `GET /login`
- Authenticated writer/admin routes:
  - `GET/POST /new`
  - `GET/POST /account`
  - `GET/POST /account/password`
  - `GET/POST /post/{post_id}/edit`
  - `GET/POST /post/{post_id}/delete`
  - `POST /post/{post_id}/vote`
  - `POST /post/{post_id}/comments`
  - `POST /post/{post_id}/comments/{comment_id}/delete`
  - `POST /post/{post_id}/comments/{comment_id}/vote`
  - `POST /logout`
- Admin-only routes:
  - `GET /admin`
  - `GET /admin/users`
  - `GET /admin/audit`
  - `POST /admin/users/create`
  - `POST /admin/users/{user_id}/role`
  - `POST /admin/users/{user_id}/password`
  - `POST /admin/users/{user_id}/disable`
  - `POST /admin/users/{user_id}/enable`

## 5) Data Model Snapshot
- `users`: account identity with immutable `username` (login id, max 64), mutable `display_name` (UI name, max 64), bcrypt password hash, role (`writer|admin`), active flag.
- `posts`: post metadata (title/model/model_version/tags), author snapshot (`author_user_id`, `author_username`).
- `post_prompt_response_blocks`: ordered prompt/response segments per post (`position >= 1`, unique `(post_id, position)`).
- `post_comments`: comments and one-level replies via `parent_comment_id`.
- `post_votes`: per-user per-post vote (`-1|1`) with unique `(post_id, user_id)`.
- `comment_votes`: per-user per-comment vote (`-1|1`) with unique `(comment_id, user_id)`.
- `comment_cooldowns`: per-user per-post last comment timestamp (enforces cooldown).
- `audit_logs`: security/admin/post action trail with actor/target/result/ip/user_agent/details.

## 6) Security Controls
- Session/auth:
  - signed session cookie (`ASKLOG_SESSION_SECRET` required, >= 32 chars)
  - inactive users are treated as unauthenticated
- CSRF:
  - signed CSRF cookie + form token match for all state-changing POST endpoints
- Password policy:
  - self-service account page at `/account` updates mutable `display_name`
  - min length + upper/lower/digit/symbol + common-password denylist
  - self-service password change requires current password and logs user out after success
  - admin can reset user passwords from `/admin/users` without schema changes
- Rate limit:
  - login throttle by `IP + username` in memory
- Proxy/header trust:
  - only trust `X-Forwarded-*` if peer IP matches `ASKLOG_TRUSTED_PROXY_CIDRS`
  - Vercel requests can use `x-real-ip`/`x-forwarded-proto`
- Response security headers:
  - CSP, HSTS (when HTTPS/secure), X-Frame-Options, X-Content-Type-Options, Referrer-Policy
  - CSP remains strict by default; GA-specific domains are allowed only when `ASKLOG_RUNTIME_ENV=production` and `ASKLOG_GOOGLE_TAG_ID` is valid (`G-...`).

## 7) Search, Sort, and Rendering Behavior
- Index search (`q`):
  - Non-CJK queries use PostgreSQL full-text search on post title/tags plus prompt/response blocks.
  - CJK queries (Chinese/Japanese/Korean characters) use `ILIKE` fallback against title/tags and prompt/response blocks.
  - Non-CJK query results are ranked by weighted FTS score (post + block rank), then recency.
  - CJK query results are ordered by recency (`posts.created_at DESC`) and do not use FTS rank expressions.
- Index sort (no `q`):
  - `latest` (default), `hot` (vote score), `comments` (non-deleted comment count).
- Post detail:
  - markdown sanitized by bleach allowlist.
  - KaTeX math rendering in `.rendered-markdown`.
  - code block language badge + copy button via client JS.
- Display names:
  - UI prefers the linked user's latest `display_name`, then linked `username`, then stored `author_username` snapshot.
  - `display_name = NULL` is preserved; startup does not backfill it from `username`.
  - New post/comment snapshots store the current effective display name for fallback if the linked user later becomes unavailable.
- Search discovery:
  - `robots.txt` allows public content crawling while disallowing account/admin/new-post areas.
  - `sitemap.xml` emits canonical absolute URLs for `/`, `/about`, and each public post detail page.
  - Production should set `ASKLOG_PUBLIC_BASE_URL` to the final primary public domain; fallback to request origin is mainly for local/preview use.
  - Static sitemap entries (`/`, `/about`) intentionally omit `lastmod`; post detail entries emit `lastmod` from persisted post timestamps.
- Site icons:
  - base layout publishes favicon, Apple touch icon, manifest, and 192/512 PNG icon metadata from `app/static/img/icon/`.
  - `manifest.webmanifest` advertises `AskLog` with `standalone` display and the current light-theme brand/background colors.
- Comments:
  - top-level sort supports `hot|newest|oldest`.
  - only one reply level is allowed.

## 8) Deployment and Runtime
- Local/dev:
  - `compose.yml` starts `db` + `web`.
  - app served by `uvicorn app.main:app --reload`.
- Vercel:
  - `vercel.json` routes all requests to `api/index.py`.
  - `includeFiles` ensures `app/**` is bundled.
- Runtime environments:
  - `ASKLOG_RUNTIME_ENV=local|staging|production` controls deployment context.
  - non-production runtime can block startup when DB host matches protected host list (`ASKLOG_PRODUCTION_DB_HOSTS`).
- Database URL resolution order:
  - `DATABASE_URL_UNPOOLED` -> `POSTGRES_URL_NON_POOLING` -> `DATABASE_URL` -> local default.

## 9) Known Risks / Constraints
- `LoginRateLimiter` is process-local memory; behavior diverges across multi-instance deployments.
- `app/main.py` is large (all routes + many helpers), increasing change coupling risk.
- Legacy destructive cleanup (`apply_destructive_post_content_cleanup`) exists but is intentionally not called by startup.
- Current comment tree depth is intentionally limited to one reply level.
- DB host guard only applies when `ASKLOG_PRODUCTION_DB_HOSTS` is configured; keep this list maintained per environment.

## 10) Current Testing Baseline
- `tests/test_db_init.py`:
  - verifies startup init path avoids destructive cleanup and covers display-name migration SQL.
- `tests/test_security_flows.py`:
  - CSRF coverage, auth/admin/account flows, route protections, display-name rendering fallback, proxy trust behavior, SQL query-shape checks for search/sort.
