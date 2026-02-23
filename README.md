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

## UI style structure
- Styles are maintained in `app/static/css/style.css`.
- Base template `app/templates/layout.html` loads `/static/css/style.css`.
- Prefer reusable classes (`card`, `form`, `field`, `btn`, `status-badge`) over per-page inline CSS.
- Keep visual tokens in `:root` (colors/spacing/radius/fonts) for easier theme updates.

## Environment variables
Defaults are set in `compose.yml` for local development.

- `DATABASE_URL` (app connection string)
- `ASKLOG_SESSION_SECRET` (cookie signing secret)
- `ASKLOG_SESSION_COOKIE_NAME` (default `asklog_session`)
- `ASKLOG_BOOTSTRAP_ADMIN_USERNAME` (default `admin`)
- `ASKLOG_BOOTSTRAP_ADMIN_PASSWORD` (default `admin123`)

You can copy `.env.example` to `.env` and override values if needed.

## MVP routes
- `GET /` all posts (newest first)
- `GET /about` onboarding and platform overview page
- `GET /verified` only `expert_verified`
- `GET /new` create form
- `POST /new` create post (`status=unverified`)
- `GET /post/{id}` post detail + verifications + verification form
- `POST /post/{id}/verify` add verification + update post status (requires logged-in `expert` or `admin`)
- `GET /login` / `POST /login`
- `POST /logout`
- `GET /register` / `POST /register` (new users are `viewer`)
- `GET /admin/users` / `POST /admin/users/{id}/role` / enable-disable routes (admin only)

## Authentication and roles
- Bootstrap admin account is created on startup if it does not exist (from env vars above).
- Public registration is enabled; all new accounts are `viewer`.
- Only `expert` or `admin` can submit verification.
- `viewer` can browse and create posts, but cannot verify.

## Quick verify API example (with session cookie)
```bash
curl -c cookie.txt -X POST "http://127.0.0.1:8000/login" \
  -F "username=admin" \
  -F "password=admin123"

curl -b cookie.txt -X POST "http://127.0.0.1:8000/post/<POST_ID>/verify" \
  -F "new_status=expert_verified" \
  -F "checklist_keys=concept_ok,runnable" \
  -F "note=Looks good"
```
