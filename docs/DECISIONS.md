# AskLog Decisions (ADR-lite)

## D001 - Disable public registration
- Date: 2026-02-25
- Status: Accepted
- Decision:
  - No public signup route. Accounts are created only by admins in `/admin/users`.
- Why:
  - Reduce abuse surface and simplify moderation/control in MVP stage.
- Tradeoffs:
  - Higher manual admin workload for onboarding.
- Impacted areas:
  - `app/main.py` admin user routes
  - `README.md` auth/roles section

## D002 - Move post content to prompt/response blocks
- Date: 2026-02-25
- Status: Accepted
- Decision:
  - Store post content in `post_prompt_response_blocks` with ordered `position`, instead of relying on legacy single `prompt/response` columns.
- Why:
  - Support multi-pair prompt/response posts.
- Tradeoffs:
  - More complex create/edit sync logic and migrations.
- Impacted areas:
  - `app/models.py`, `app/db.py`, `app/main.py`, `new.html`, `post_edit.html`, `post.html`

## D003 - Use signed cookie session + CSRF token validation
- Date: 2026-02-25
- Status: Accepted
- Decision:
  - Session and CSRF tokens are signed with `itsdangerous` using `ASKLOG_SESSION_SECRET`.
- Why:
  - Keep auth simple without external session store in MVP.
- Tradeoffs:
  - Requires robust secret management and cookie security settings.
- Impacted areas:
  - `app/security.py`, `app/main.py`

## D004 - Trust forwarded headers only from trusted proxy peers
- Date: 2026-02-25
- Status: Accepted
- Decision:
  - Only use `X-Forwarded-For`/`X-Forwarded-Proto` when request peer IP is in `ASKLOG_TRUSTED_PROXY_CIDRS` (with Vercel-specific handling).
- Why:
  - Prevent spoofed forwarded headers from affecting IP/audit/rate limit/HTTPS inference.
- Tradeoffs:
  - Requires correct CIDR maintenance per environment.
- Impacted areas:
  - `app/main.py`, `.env.example`, tests for trust behavior

## D005 - Use PostgreSQL FTS for search and relevance ranking
- Date: 2026-02-25
- Status: Accepted
- Decision:
  - Search uses `websearch_to_tsquery` and ranked `ts_rank` on title/tags + prompt/response block content.
- Why:
  - Better relevance and scalable search than naive `ILIKE`.
- Tradeoffs:
  - PostgreSQL-specific SQL and index/migration complexity.
- Impacted areas:
  - `app/main.py` index query, `app/db.py` GIN index creation, search tests

## D006 - Startup migrations are non-destructive
- Date: 2026-02-25
- Status: Accepted
- Decision:
  - Startup runs non-destructive migration + backfill only. Legacy destructive cleanup is manual and explicit.
- Why:
  - Avoid accidental data loss during routine app startups.
- Tradeoffs:
  - Legacy columns may remain until planned manual cleanup.
- Impacted areas:
  - `app/db.py`, `tests/test_db_init.py`

## D007 - Enforce environment separation with DB host guard
- Date: 2026-02-26
- Status: Accepted
- Decision:
  - Introduce `ASKLOG_RUNTIME_ENV` (`local|staging|production`) and `ASKLOG_PRODUCTION_DB_HOSTS`.
  - Startup fails in non-production runtime if resolved DB host matches protected production hosts.
- Why:
  - Prevent accidental local/staging runs against production Neon host.
- Tradeoffs:
  - Requires maintaining protected host list; guard is not active when list is empty.
- Impacted areas:
  - `app/db.py`, `compose.yml`, `.env.example`, `README.md`, `tests/test_db_init.py`

## D008 - Support self-service password change and admin reset with existing user schema
- Date: 2026-02-26
- Status: Accepted
- Decision:
  - Add user self-service password change at `GET/POST /account/password` with required current password verification.
  - Add admin reset endpoint `POST /admin/users/{user_id}/password` and inline reset form in `/admin/users`.
  - Reuse `users.password_hash` and existing security helpers; no schema change.
  - On successful self-service password change, clear current session and CSRF cookies and force re-login.
- Why:
  - Improve account security/usability without introducing migration complexity or new auth storage.
- Tradeoffs:
  - Admin reset does not invalidate target user's other sessions due to signed-cookie session model.
  - `/admin/users` now mixes role/access/password operations in one page, increasing page complexity.
- Impacted areas:
  - `app/main.py`
  - `app/templates/account_password.html`
  - `app/templates/admin_users.html`
  - `app/templates/layout.html`
  - `tests/test_security_flows.py`

## D009 - Keep FTS relevance and add CJK fallback matching for index search
- Date: 2026-02-27
- Status: Accepted
- Decision:
  - Keep PostgreSQL FTS (`websearch_to_tsquery` + `ts_rank`) as the primary relevance mechanism for non-CJK queries.
  - Add CJK query detection and fallback `ILIKE` matching against post title/tags and prompt/response blocks.
  - For CJK queries, bypass FTS ranking and order by `posts.created_at DESC`.
- Why:
  - `simple` FTS tokenization has poor Chinese/Japanese/Korean recall in this app's current setup.
  - A hybrid strategy improves CJK discoverability without discarding existing FTS relevance behavior.
- Tradeoffs:
  - Fallback `ILIKE` may cost more on large datasets without trigram indexes.
  - Search behavior becomes conditional by query text class (CJK vs non-CJK), including ordering strategy.
- Impacted areas:
  - `app/main.py`
  - `tests/test_security_flows.py`
  - `docs/PROJECT_SNAPSHOT.md`

## D010 - GA4 uses env-driven measurement ID with production-only enablement
- Date: 2026-02-27
- Status: Accepted
- Decision:
  - Add `ASKLOG_GOOGLE_TAG_ID` as the only analytics input (measurement ID format `G-...`).
  - Enable Google tag injection only when `ASKLOG_RUNTIME_ENV=production` and ID is valid.
  - Keep CSP strict by default; allow GA domains only when analytics is enabled.
  - Avoid inline analytics JavaScript; use local static bootstrap (`/static/js/google_tag.js`) to keep `script-src` free of `unsafe-inline`.
- Why:
  - Avoid raw snippet HTML injection risk and reduce config mistakes.
  - Prevent non-production traffic from polluting analytics.
  - Preserve current defense-in-depth CSP posture.
- Tradeoffs:
  - Staging cannot validate GA events unless runtime is set to production.
  - GA provider-specific domains are now explicitly managed in CSP policy logic.
- Impacted areas:
  - `app/main.py`
  - `app/templates/layout.html`
  - `app/static/js/google_tag.js`
  - `.env.example`
  - `README.md`
  - `tests/test_security_flows.py`

## D011 - Implement sitemap and robots natively in FastAPI
- Date: 2026-03-02
- Status: Accepted
- Decision:
  - Add first-party `GET /robots.txt` and `GET /sitemap.xml` routes in `app/main.py`.
  - `robots.txt` allows crawling of public content and disallows `/admin`, `/login`, `/new`, and `/account`.
  - `sitemap.xml` includes canonical absolute URLs for `/`, `/about`, and `/post/{post_id}` only.
  - Production should set `ASKLOG_PUBLIC_BASE_URL` to the final primary public domain; request-origin fallback is primarily for local/preview use.
  - Static sitemap entries (`/`, `/about`) omit `lastmod`; only post detail URLs emit `lastmod` from persisted post timestamps.
- Why:
  - The site has a small, well-defined public route surface and does not justify a third-party sitemap dependency.
  - First-party routes keep behavior explicit and easy to test in the existing FastAPI app.
- Tradeoffs:
  - URL generation behavior remains app-specific rather than standardized through a library abstraction.
  - Request-origin fallback can reflect preview hosts unless `ASKLOG_PUBLIC_BASE_URL` is configured in deployment.
  - Static pages lose an explicit freshness signal, but this avoids noisy per-request timestamp churn.
- Impacted areas:
  - `app/main.py`
  - `tests/test_security_flows.py`
  - `.env.example`
  - `README.md`
  - `docs/PROJECT_SNAPSHOT.md`

## D012 - Split immutable login username from mutable display name
- Date: 2026-03-05
- Status: Accepted
- Decision:
  - Keep `users.username` as the immutable login identifier.
  - Add nullable `users.display_name` as mutable presentation data.
  - Constrain both `username` and `display_name` to 64 characters for new validated writes.
  - Add `GET/POST /account` for self-service display-name updates.
  - Content surfaces resolve author labels in this order: linked `display_name`, linked `username`, stored snapshot `author_username`, then `unknown`.
  - Keep `author_username` snapshot columns for compatibility and fallback.
- Why:
  - Allow users to change the visible name without destabilizing login, permissions, audit trails, or foreign-key relationships.
  - Preserve readable author labels even if linked user records later become unavailable.
- Tradeoffs:
  - Rendering now depends on both live user rows and stored fallback snapshots.
  - Admin user management gains another account attribute to display and optionally seed at creation time.
  - `display_name = NULL` must be preserved as a stable state, so fallback behavior lives in render logic rather than startup data mutation.
- Impacted areas:
  - `app/models.py`
  - `app/db.py`
  - `app/main.py`
  - `app/templates/account.html`
  - `app/templates/layout.html`
  - `app/templates/index.html`
  - `app/templates/post.html`
  - `app/templates/admin_users.html`
  - `tests/test_db_init.py`
  - `tests/test_security_flows.py`
  - `docs/PROJECT_SNAPSHOT.md`
