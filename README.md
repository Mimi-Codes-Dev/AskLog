# AskLog

Local prototype for storing human-posted AI prompts/responses.

## Documentation Map
- `docs/PROJECT_SNAPSHOT.md`
  - Single-source architecture snapshot (modules, routes, schema, security, deployment, risks).
- `docs/DECISIONS.md`
  - ADR-lite decision log (what was chosen, why, tradeoffs, impacts).
- `docs/HANDOFF.md`
  - Append-only handoff history (what changed, validation, open items, next tasks).
- `AGENTS.md`
  - AI agent startup and update rules for this repository.

## New Chat Bootstrap
When starting a new chat, use this one-liner:

```text
Please bootstrap with AGENTS.md and summarize current architecture before proposing changes.
```

The expected read order is:
1. `README.md`
2. `docs/PROJECT_SNAPSHOT.md`
3. `docs/HANDOFF.md`
4. `docs/DECISIONS.md`

## Run (Docker Compose)
1. Start services:
   ```bash
   docker compose up -d --build
   ```
2. Open:
   - App: http://127.0.0.1:8000
   - PostgreSQL: `localhost:5432` (`asklog/asklog`)
3. Optional: seed local test data
   ```bash
   python scripts/seed_local_data.py
   ```

## Podman compatibility
This stack is compatible with Podman Compose.

- If your system supports `podman compose`:
  ```bash
  podman compose up -d --build
  ```
- If your system uses `podman-compose`:
  ```bash
  podman-compose up -d --build
  ```

## Deploy to Vercel (Neon)
This repo supports Vercel deployment using:
- `api/index.py` (ASGI entrypoint for Vercel)
- `vercel.json` (routing + function include files)

### 1) Create Neon Postgres
- Create a Neon project/database.
- Copy the pooled Postgres connection string.
- Ensure it includes TLS (`sslmode=require`).

### 2) Create Vercel project
- Import this GitHub repository into Vercel.
- Framework preset: `Other` (Python runtime from `vercel.json`).

### 3) Configure environment variables in Vercel
- `DATABASE_URL_UNPOOLED` (or `POSTGRES_URL_NON_POOLING`) = Neon direct connection string (preferred)
- `DATABASE_URL` = Neon connection string fallback
- `ASKLOG_RUNTIME_ENV` = `staging` (preview) or `production` (prod)
- `ASKLOG_PUBLIC_BASE_URL` = canonical public origin used for `robots.txt` and `sitemap.xml`; in production set this to your final primary public domain, not a preview URL (for example `https://asklog.example.com`)
- `ASKLOG_PRODUCTION_DB_HOSTS` = production DB host allowlist used by startup guard
- `ASKLOG_SESSION_SECRET` = long random secret (>=32 chars)
- `ASKLOG_SESSION_COOKIE_NAME` = `asklog_session`
- `ASKLOG_COOKIE_SECURE` = `true` (production HTTPS)
- `ASKLOG_TRUST_VERCEL_HEADERS` = `true` (Vercel)
- `ASKLOG_TRUSTED_PROXY_CIDRS` = your real proxy/load-balancer CIDRs
- `ASKLOG_CSRF_COOKIE_NAME` = `asklog_csrf` (optional override)
- `ASKLOG_GOOGLE_TAG_ID` = your GA4 measurement id (for example `G-XXXXXXXXXX`; only used in production runtime)
- `ASKLOG_LOGIN_RATE_LIMIT_MAX_ATTEMPTS` = `10` (optional)
- `ASKLOG_LOGIN_RATE_LIMIT_WINDOW_SECONDS` = `600` (optional)
- `ASKLOG_BOOTSTRAP_ADMIN_USERNAME` = your admin username
- `ASKLOG_BOOTSTRAP_ADMIN_PASSWORD` = strong admin password (>=12 chars, upper/lower/digit/symbol)

### 4) Deploy
- Trigger deployment from Vercel UI (or push to connected branch).
- Open your Vercel URL and verify:
  - `/`
  - `/about`
  - `/static/css/style.css`

### 5) Custom domain
- In Vercel Project Settings -> Domains, add your domain.
- Follow Vercel DNS instructions (A/CNAME).
- TLS is handled automatically by Vercel.

### Notes for serverless runtime
- Cold starts may increase first-request latency.
- Keep long-running/background jobs outside request handlers.

## UI style structure
- Styles are maintained in `app/static/css/style.css`.
- Base template `app/templates/layout.html` loads `/static/css/style.css`.
- Prefer reusable classes (`card`, `form`, `field`, `btn`) over per-page inline CSS.
- Keep visual tokens in `:root` (colors/spacing/radius/fonts) for easier theme updates.

## Environment variables
Set these explicitly in your local `.env` and in deployment secrets.

- `DATABASE_URL_UNPOOLED` / `POSTGRES_URL_NON_POOLING` (preferred direct/unpooled URL on Vercel/Neon)
- `DATABASE_URL` (fallback app connection string)
- `ASKLOG_RUNTIME_ENV` (default `local`; use `staging` for preview, `production` for prod)
- `ASKLOG_PUBLIC_BASE_URL` (optional locally; set this in production to the final primary public domain used for `robots.txt` / `sitemap.xml`)
- `ASKLOG_PRODUCTION_DB_HOSTS` (comma-separated protected DB hosts; non-production runtime refuses matching hosts)
- `ASKLOG_SESSION_SECRET` (required, >=32 chars)
- `ASKLOG_SESSION_COOKIE_NAME` (default `asklog_session`)
- `ASKLOG_COOKIE_SECURE` (default `false`; set `true` in production)
- `ASKLOG_TRUST_VERCEL_HEADERS` (default `true`; trust Vercel platform headers such as `x-real-ip` / `x-forwarded-proto`)
- `ASKLOG_CSRF_COOKIE_NAME` (default `asklog_csrf`)
- `ASKLOG_GOOGLE_TAG_ID` (optional; must match `G-...`; injected only when `ASKLOG_RUNTIME_ENV=production`)
- `ASKLOG_TRUSTED_PROXY_CIDRS` (default `127.0.0.1/32,::1/128`; trust `X-Forwarded-*` only when request peer IP is in these CIDRs)
- `ASKLOG_LOGIN_RATE_LIMIT_MAX_ATTEMPTS` (default `10`)
- `ASKLOG_LOGIN_RATE_LIMIT_WINDOW_SECONDS` (default `600`)
- `ASKLOG_BOOTSTRAP_ADMIN_USERNAME` (required)
- `ASKLOG_BOOTSTRAP_ADMIN_PASSWORD` (required, >=12 chars + upper/lower/digit/symbol)

Startup fails if required security env vars are missing.

## Environment layering (recommended)
- `local`:
  - Docker Compose + local Postgres.
  - `ASKLOG_RUNTIME_ENV=local`
  - `ASKLOG_COOKIE_SECURE=false`
  - `ASKLOG_TRUST_VERCEL_HEADERS=false`
- `staging`:
  - Vercel Preview + Neon branch/database (not production branch).
  - `ASKLOG_RUNTIME_ENV=staging`
  - `ASKLOG_COOKIE_SECURE=true`
  - `ASKLOG_TRUST_VERCEL_HEADERS=true`
- `production`:
  - Vercel Production + Neon production branch/database.
  - `ASKLOG_RUNTIME_ENV=production`
  - `ASKLOG_COOKIE_SECURE=true`
  - `ASKLOG_TRUST_VERCEL_HEADERS=true`
  - Optional analytics: set `ASKLOG_GOOGLE_TAG_ID=G-XXXXXXXXXX`

## MVP routes
- `GET /` all posts (newest first)
- `GET /about` onboarding and platform overview page
- `GET /robots.txt` crawler directives for public/private route discovery
- `GET /sitemap.xml` sitemap of public canonical pages (`/`, `/about`, `/post/{id}`)
- `GET /new` create form (requires login)
- `POST /new` create post (requires login + valid CSRF token, records author)
- `GET /account` account settings (requires login)
- `POST /account` update display name (requires login + valid CSRF token)
- `GET /post/{id}` post detail
- `POST /post/{id}/comments` create comment (requires login + valid CSRF token)
- `POST /post/{id}/comments/{comment_id}/delete` delete comment (requires login + valid CSRF token + owner/admin)
- `POST /post/{id}/comments/{comment_id}/vote` set/clear comment upvote-downvote (requires login + valid CSRF token)
- `POST /post/{id}/vote` set/clear upvote-downvote (requires login + valid CSRF token)
- `GET /post/{id}/edit` edit form (requires login + edit permission)
- `POST /post/{id}/edit` update post (requires login + valid CSRF token + edit permission)
- `GET /post/{id}/delete` delete confirmation page (requires login + delete permission)
- `POST /post/{id}/delete` delete post (requires login + valid CSRF token; writer own posts only, admin any post)
- `GET /login` / `POST /login` (`POST` requires valid CSRF token)
- `POST /logout` (requires valid CSRF token)
- `GET /admin` admin dashboard entry page (admin only)
- `GET /admin/users` user management page (admin only)
- `GET /admin/audit` audit logs page with filters/pagination (admin only)
- `POST /admin/users/create` (admin only + valid CSRF token)
- `POST /admin/users/{id}/role` / enable-disable routes (admin only + valid CSRF token)

## Authentication and roles
- Bootstrap admin account is created on startup if it does not exist (from env vars above).
- Startup migrations are non-destructive for post content columns; any legacy column cleanup should be run as a one-time manual migration step.
- Public registration is disabled.
- Accounts are created by admin only in `/admin/users`.
- `username` is the immutable login identifier (max 64 chars); `display_name` is the mutable UI-facing name (max 64 chars, nullable, no startup auto-fill).
- Writing posts requires login. New posts/comments store author user id plus a display-name snapshot fallback.
- Writers can delete only their own posts.
- Writers can edit only their own posts.
- Logged-in users can comment and vote (upvote/downvote) on posts.
- Comments support one-level replies (parent + single reply depth).
- Logged-in users can vote (upvote/downvote/clear) on comments.
- Comment list supports `comment_sort=hot|newest|oldest` (default `hot`).
- Comment posting is rate-limited by per-user per-post cooldown (default: 30 seconds).
- Votes are per-user per-post and can be switched or cleared.
- `writer` can browse and create posts after login.
- `admin` can browse/create posts, manage users, and edit/delete any post.
- Login is rate-limited by `IP + username` (default: 10 attempts per 10 minutes per app instance).
- All state-changing POST forms use CSRF protection (`/login`, `/new`, `/post/{id}/comments`, `/post/{id}/comments/{comment_id}/delete`, `/post/{id}/comments/{comment_id}/vote`, `/post/{id}/vote`, `/post/{id}/edit`, `/post/{id}/delete`, `/logout`, `/admin/*`).
- Admin audit page includes filters (`action`, `result`, `actor username`, date range) and pagination.

## Post display
- Prompt/response content blocks are rendered as sanitized Markdown.
- Fenced code blocks (```...```) are displayed as code sections.
- Each post detail page provides `Copy Prompt` and `Copy Response` buttons to copy the full original text.
- Each code block shows a language badge (for example `python`) and a dedicated copy button.
- Math formulas are rendered with KaTeX on post detail pages.
  - Inline math: `$...$` or `\(...\)`
  - Block math: `$$...$$` or `\[...\]`
  - Formulas inside code blocks are not rendered as math.
  - Markdown line breaks follow standard behavior (single newline is not converted to `<br>` automatically).
- KaTeX assets are loaded from local static files under `app/static/vendor/katex/`.

## Production security checklist
- Store secrets only in platform secret/env settings (not in git).
- Rotate `ASKLOG_SESSION_SECRET` and admin password before going live.
- Keep `ASKLOG_SESSION_SECRET` at least 32 characters.
- Set `ASKLOG_COOKIE_SECURE=true` in production.
- Keep `ASKLOG_TRUST_VERCEL_HEADERS=true` on Vercel deployments.
- Configure `ASKLOG_TRUSTED_PROXY_CIDRS` to only include your real reverse proxies/load balancers.
- Use a strong admin password (at least 12 chars with upper/lower/digit/symbol).
- Verify responses include CSP, HSTS, X-Frame-Options, X-Content-Type-Options, and Referrer-Policy.

## Security TODO
- [ ] P1: Trust `X-Forwarded-For` / `X-Forwarded-Proto` only from trusted proxy sources.
  - Goal: prevent spoofed IP/proto from affecting audit logs, rate limiting, and HTTPS inference.
  - Acceptance: ignore forwarded headers unless request is from an explicitly trusted proxy.
- [ ] P2: Move login rate limiting to shared storage (Redis). (Do later)
  - Goal: avoid per-process reset and keep rate limits consistent across multi-instance deployments.
  - Acceptance: same username/IP key is limited consistently across all app instances.
