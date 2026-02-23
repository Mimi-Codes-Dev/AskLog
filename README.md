# AskLog

Local prototype for storing human-posted AI prompts/responses with verification records.

## Run (Docker Compose)
1. Start services:
   ```bash
   docker compose up -d --build
   ```
2. Open:
   - App: http://127.0.0.1:8000
   - PostgreSQL: `localhost:5432` (`asklog/asklog`)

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
- `DATABASE_URL` = Neon connection string
- `ASKLOG_SESSION_SECRET` = long random secret (>=32 chars)
- `ASKLOG_SESSION_COOKIE_NAME` = `asklog_session`
- `ASKLOG_COOKIE_SECURE` = `true` (production HTTPS)
- `ASKLOG_CSRF_COOKIE_NAME` = `asklog_csrf` (optional override)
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
- Prefer reusable classes (`card`, `form`, `field`, `btn`, `status-badge`) over per-page inline CSS.
- Keep visual tokens in `:root` (colors/spacing/radius/fonts) for easier theme updates.

## Environment variables
Set these explicitly in your local `.env` and in deployment secrets.

- `DATABASE_URL` (app connection string)
- `ASKLOG_SESSION_SECRET` (required, >=32 chars)
- `ASKLOG_SESSION_COOKIE_NAME` (default `asklog_session`)
- `ASKLOG_COOKIE_SECURE` (default `false`; set `true` in production)
- `ASKLOG_CSRF_COOKIE_NAME` (default `asklog_csrf`)
- `ASKLOG_LOGIN_RATE_LIMIT_MAX_ATTEMPTS` (default `10`)
- `ASKLOG_LOGIN_RATE_LIMIT_WINDOW_SECONDS` (default `600`)
- `ASKLOG_BOOTSTRAP_ADMIN_USERNAME` (required)
- `ASKLOG_BOOTSTRAP_ADMIN_PASSWORD` (required, >=12 chars + upper/lower/digit/symbol)

Startup fails if required security env vars are missing.

## MVP routes
- `GET /` all posts (newest first)
- `GET /about` onboarding and platform overview page
- `GET /verified` only `expert_verified`
- `GET /new` create form (requires login)
- `POST /new` create post (`status=unverified`, requires login, records author)
- `GET /post/{id}` post detail + verifications + verification form
- `POST /post/{id}/verify` add verification + update post status (requires logged-in `expert` or `admin` + valid CSRF token)
- `GET /login` / `POST /login`
- `POST /logout` (requires valid CSRF token)
- `POST /admin/users/create` (admin only + valid CSRF token)
- `GET /admin/users` / `POST /admin/users/{id}/role` / enable-disable routes (admin only + valid CSRF token)

## Authentication and roles
- Bootstrap admin account is created on startup if it does not exist (from env vars above).
- Public registration is disabled.
- Accounts are created by admin only at `/admin/users`.
- Writing posts requires login. New posts store author user id + username snapshot.
- Only `expert` or `admin` can submit verification.
- `viewer` can browse and create posts, but cannot verify.
- Login is rate-limited by `IP + username` (default: 10 attempts per 10 minutes per app instance).
- All sensitive POST forms use CSRF protection.

## Quick verify API example (with session cookie + CSRF token)
```bash
curl -c cookie.txt -X POST "http://127.0.0.1:8000/login" \
  -F "username=<admin-username>" \
  -F "password=<admin-password>"

curl -b cookie.txt -c cookie.txt "http://127.0.0.1:8000/post/<POST_ID>" -o post.html
CSRF_TOKEN=$(grep -o 'name="csrf_token" value="[^"]*"' post.html | head -n1 | sed 's/.*value="//;s/"$//')

curl -b cookie.txt -X POST "http://127.0.0.1:8000/post/<POST_ID>/verify" \
  -F "csrf_token=${CSRF_TOKEN}" \
  -F "new_status=expert_verified" \
  -F "checklist_keys=concept_ok,runnable" \
  -F "note=Looks good"
```

## Production security checklist
- Store secrets only in platform secret/env settings (not in git).
- Rotate `ASKLOG_SESSION_SECRET` and admin password before going live.
- Keep `ASKLOG_SESSION_SECRET` at least 32 characters.
- Set `ASKLOG_COOKIE_SECURE=true` in production.
- Use a strong admin password (at least 12 chars with upper/lower/digit/symbol).
- Verify responses include CSP, HSTS, X-Frame-Options, X-Content-Type-Options, and Referrer-Policy.
