# ContentHub AI

Private, self-hosted, AI-powered Content Distribution and Editorial Automation System for a single administrator on aaPanel.

> **Current Milestone:** Phase 4 — Social Media Publishing, OAuth/PKCE Connections & Calendar Scheduling (complete & verified; ready for review before Phase 5).

## Start with Docker

1. Start Docker Desktop. From the repository root, prepare the local configuration.

   ```bash
   cd contenthub-ai
   cp -n .env.example .env
   chmod 600 .env
   ```

2. Edit `.env`. Add `DOCKER_DB_HOST=db` so the API connects to the bundled MySQL container. Set `DB_PASSWORD` to a new password for a fresh database. If the MySQL volume already exists, use the credentials it was initialized with. Replace the placeholders for `APP_SECRET_KEY` and `APP_ENCRYPTION_KEY` using the generation commands in [.env.example](.env.example).

3. Build and start the stack. The API waits for MySQL and applies the Alembic migrations on startup.

   ```bash
   docker compose --profile db up -d --build
   docker compose --profile db ps
   ```

4. When `api` is healthy, create your first admin account and sign in at [http://localhost:3100](http://localhost:3100).

   ```bash
   docker compose --profile db exec api python -m app.cli init-admin
   ```

If startup or admin creation fails with a database error, check the API and MySQL logs. Confirm that `DOCKER_DB_HOST=db` is set and that the credentials match the MySQL volume. After updating `.env`, rerun `docker compose --profile db up -d` to apply the changes.

```bash
docker compose --profile db logs --tail=60 api db
```

To stop the containers and keep your data, run `docker compose --profile db stop`. Never run `docker compose down -v` during normal deployments (that deletes database and LocalAI model volumes). See the [Docker guide](docs/DOCKER.md), [LocalAI Docker Setup](docs/LOCALAI_DOCKER_SETUP.md), [Web Fetch Guide](docs/WEB_FETCH.md), and [LocalAI Troubleshooting](docs/LOCALAI_TROUBLESHOOTING.md).

---

## LocalAI & Centralized Web Fetch (Docker)

ContentHub AI bundles a pinned CPU `localai` service (`localai/localai:v3.12.1`) on the internal Docker network (`http://localai:8080/v1`) with API-key auth, conservative resource limits (4 CPUs / 8 GB RAM / 4 threads / 8192 context / 1 concurrent job), localhost-only admin binding (`127.0.0.1:8081:8080`), persistent named volumes (`localai_models`, `localai_backends`, `localai_data`), and an optional NVIDIA GPU overlay (`docker-compose.localai-gpu.yml`).

- **Start LocalAI & install recommended 3B model (`qwen2.5-3b-instruct`):**
  ```bash
  cd contenthub-ai
  docker compose up -d localai
  bash deploy/docker/install-localai-model.sh
  ```
- **Web Fetch (`backend/app/services/web_fetch_service.py`):** SSRF-safe HTTPX + optional Playwright Chromium fallback extracts clean Markdown, headings, tables, JSON-LD, links, publication dates, and schedule signals from public URLs and sends them exclusively to LocalAI (zero Gemini tokens). Configure and test it inside **AI Management → AI Configuration** (Web Fetch Settings & Test Web Fetch).
- See [docs/LOCALAI_DOCKER_SETUP.md](docs/LOCALAI_DOCKER_SETUP.md), [docs/WEB_FETCH.md](docs/WEB_FETCH.md), and [docs/LOCALAI_TROUBLESHOOTING.md](docs/LOCALAI_TROUBLESHOOTING.md) for full details.

---

## Architecture Summary

1. **Frontend (`frontend/`)** — Nuxt 4, TypeScript, Tailwind CSS v4, Nuxt UI v4, Pinia, Lucide Icons (`127.0.0.1:3100`).
2. **Backend (`backend/`)** — Python 3.12, FastAPI, SQLAlchemy 2, PyMySQL, Alembic, `google-genai`, Jinja2 Sandboxed Prompts, Argon2id, Fernet, `psutil` (`127.0.0.1:8100`).
3. **Background Execution (`backend/app/cli.py`, `backend/workers/`)** — Detached scan & AI generation workers (`run-scan`, `run-due-scans`, `run-ai-job`, `run-pending-ai-jobs`) and Cron scheduler.

- **Database:** Existing aaPanel MySQL (`InnoDB`, `utf8mb4`).
- **AI & Extraction:** Native Python extraction/summarization/context digest; Google Gemini API (`google-genai`) as sole AI provider (Free-First quota protection, zero silent paid fallback). No Redis, Celery, SQLite, OpenClaw, or Docker requirement.

---

## Quick aaPanel Installation (5 Steps)

Assuming Git, Nginx, MySQL, Python 3.12, Node 22.12+, and PM2 are already installed in aaPanel:

1. **Python Module (aaPanel UI):** Go to **Website → Python Project → Version Management → 3.12.x → Module** and install `supervisor`.
2. **Database (aaPanel UI):** Go to **Databases → MySQL → Add DB** and create an empty `utf8mb4` database + user.
3. **One-Time Setup (aaPanel Terminal):**
   ```bash
   export PATH="/www/server/pyporject_evn/versions/3.12.3/bin:/www/server/nodejs/v22.12.0/bin:$PATH"
   cd /www/wwwroot/webtracker.com/contenthub-ai
   APP_DIR="$PWD" STORAGE_ROOT=/www/wwwroot/.contenthub-storage bash setup-aapanel.sh
   ```
   Follow the prompts for your URL, MySQL database, and Admin login.
4. **Nginx Proxy (aaPanel UI):** In **Website → Site → Config**, proxy `/api/` to `http://127.0.0.1:8100` and `/` to `http://127.0.0.1:3100` (using an empty public root folder like `/www/wwwroot/contenthub-public`).
5. **Cron Tasks (aaPanel UI):** In **Cron → Shell Script**, add scheduled scans (`run-due-scans` every 5 minutes) and one-click service start/update tasks. See the root [aaPanel Setup Guide](../../README.md) and [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

---

## WordPress.com Publishing

1. Register a Web OAuth application in the [WordPress.com Developer Portal](https://developer.wordpress.com/apps/). Copy the app's **Client ID** and **Client Secret**, and register the exact redirect URI shown in **Mediums → Editorial → WordPress.com**:
   `https://YOUR_CONTENTHUB_DOMAIN/api/v1/editorial/wordpress-com/callback`.
   Because credentials are stored **per medium** (just like Telegraph), you can connect multiple WordPress.com accounts/OAuth apps independently.
2. Set `APP_URL` in the protected backend `.env` (`chmod 600`) to the public HTTPS ContentHub origin used by that callback. Keep `APP_ENCRYPTION_KEY` stable and backed up outside the database; each medium's Client Secret and OAuth access token are encrypted with Fernet.
3. On aaPanel, run the non-destructive Alembic migration, rebuild the frontend if updated, and restart Supervisor/PM2:
   ```bash
   cd /www/wwwroot/YOUR_APP/contenthub-ai/backend
   source .venv/bin/activate
   alembic upgrade head
   ```
   Ensure Nginx proxies `/api/` to FastAPI (`127.0.0.1:8100`) and `/` to Nuxt (`127.0.0.1:3100`) with `X-Forwarded-Proto` preserved.
4. In **Mediums → Editorial**, add or edit a **WordPress.com** account, enter the WordPress.com website URL in **Profile link**, enter that account's **Client ID**, **Client Secret**, and **Default Timezone** (`Asia/Manila`), and copy the **OAuth Redirect URL** into the WordPress.com Developer Portal. Configure backlink/random posting limits, notes, and custom instructions, save the medium, and click **Connect**. ContentHub requests site-specific OAuth (`blog=<site_url>`) with minimal scopes (`posts`, `sites`, `media`, `taxonomy`) and never asks for WordPress account passwords. After redirecting back, use **Test Connection**, **Reconnect**, **Edit** (default categories/tags & upcoming scheduled posts), or **Disconnect** from the medium card or editor.
5. In **Editorial Planner / Blog Planner** and **Articles**, generate and save the article locally with Gemini, review/edit, and explicitly **Approve** it (unapproved articles are never published automatically). WordPress.com schedules are submitted immediately using native `status="future"` and UTC `date_gmt` converted from `Asia/Manila`. The API background sync loop (`WORDPRESS_COM_SYNC_POLL_SECONDS`, default `60`, set `0` to disable) and `article_publish` automation worker synchronize remote publication status and confirm `Published` only after remote verification. If a network timeout or 5xx makes post creation ambiguous, use **Reconcile** in Publication History instead of blindly retrying.

OAuth credentials are stored encrypted per medium in `article_publishing_profiles`, not in `.env` or global settings. Required deployment environment variables are the existing `APP_URL` and `APP_ENCRYPTION_KEY` (plus optional `WORDPRESS_COM_SYNC_POLL_SECONDS`, `PUBLISHING_MAX_ATTEMPTS`, `PUBLISHING_STALE_TIMEOUT_MINUTES`, and `PUBLISHING_REQUEST_TIMEOUT_SECONDS`). Do not rotate `APP_ENCRYPTION_KEY` without first re-encrypting stored secrets.

### WordPress.com manual QA checklist

- [ ] In **Mediums → Editorial**, create or edit a WordPress.com medium, copy the **OAuth Redirect URL**, save the per-medium **Client ID**, **Client Secret**, and **Default Timezone** (`Asia/Manila`), and confirm the Client Secret is masked on reload (and not shown in global Settings).
- [ ] Click **Connect** on a WordPress.com editorial medium and verify WordPress.com prompts for site-specific scopes (`posts`, `sites`, `media`, `taxonomy`) without asking for a WordPress password in ContentHub.
- [ ] Confirm denied authorization (`access_denied`), expired OAuth state, wrong-user callback, and replayed OAuth state are each rejected cleanly with an error toast on `/mediums`.
- [ ] Verify the Mediums card and editor show account name, site URL, site ID, granted scopes, default categories/tags, connection status, and last successful publication without exposing tokens or secrets.
- [ ] Run **Test Connection**, **Reconnect** (confirming default categories/tags are preserved), and **Disconnect** (confirming stored token is removed).
- [ ] Publish a test draft and an immediately published test article on a private WordPress.com test site; confirm remote post IDs, URLs, categories, tags, hyperlinks, and explicit warning that unsupported SEO metadata (SEO title / focus keyphrase) was not updated remotely.
- [ ] Schedule an approved test article from `Asia/Manila` in **Articles** (or pre-filled from **Blog Planner / Weekly Planner**); verify WordPress.com reports `status="future"` with the exact UTC `date_gmt`, and confirm ContentHub marks it `Published` only after remote confirmation.
- [ ] Reschedule and cancel a remotely scheduled test post; confirm remote status, local publication history, article status, and posting reservation are updated, and posting limits are enforced.
- [ ] Upload a test featured image and verify it attaches via `featured_media`, and confirm oversized or invalid file types fail with a sanitized error.
- [ ] Attempt publication with an unapproved article and confirm rejection; retry a failed job and confirm AI article content is not regenerated.
- [ ] Simulate a revoked token (401), missing permissions (403), missing site (404), rate limit (429 with `Retry-After`), timeout, and 5xx on creation; confirm transient backoff, profile error status on 401, and **Reconcile** resolves ambiguous results without creating duplicates.

Automated tests mock WordPress.com requests and must never publish real articles. Use a private test site for this manual checklist.

---

## Local Mac Development (One-Command Runner)

1. **Ensure `.env` is configured:** Copy `.env.example` to `.env` (`chmod 600 .env`) pointing to an empty or migrated local MySQL dev database.
2. **Start both Backend (`:8100`) and Frontend (`:3100`) together:**
   ```bash
   cd "/Users/lanie/Sites/aapanel env v2/www/contenthub-ai"
   ./dev.sh
   ```
   - Automatically checks MySQL, runs `alembic upgrade head` on an empty DB, prompts to create your admin login if none exists, and starts both servers (`Ctrl+C` stops both).
   - Open **`http://127.0.0.1:3100`** in your browser.
3. **Run Preflight or Full Automated Tests:**
   ```bash
   ./dev.sh --check   # Check ports, .env, and MySQL schema status
   ./dev.sh --test    # Run ruff, pytest, nuxt typecheck, and vitest
   ```

---

## Documentation

1. [AGENTS.md](AGENTS.md) — Engineering rules & approved stack
2. [docs/MEDIUM_RULES.md](docs/MEDIUM_RULES.md) — **Mandatory reference for all AI prompts**: complete Medium, Medium Blogs, Website Blog writing, Editorial Planner, Social, and Prompt Logging rules
3. [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — System components & workflows
3. [docs/DATABASE.md](docs/DATABASE.md) — MySQL schema & Mermaid ERDs
4. [docs/API.md](docs/API.md) — Phase 1, Phase 2 & Phase 2.1 REST endpoints
5. [docs/SECURITY.md](docs/SECURITY.md) — Auth, CSRF, encryption & SSRF controls
6. [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) — Step-by-step aaPanel deployment
7. [docs/ROADMAP.md](docs/ROADMAP.md) — 7-phase roadmap
8. [docs/PROGRESS.md](docs/PROGRESS.md) — Progress & test results

8. [docs/PLATFORM_SETUP_GUIDES.md](docs/PLATFORM_SETUP_GUIDES.md) — Official API setup, OAuth scopes, permissions, tiers, media rules & manual workflows for all Phase 4 platforms

## Phase 4 Highlights
- **Official API Publishers & Manual Workflow:** Facebook Pages (`v27.0`), Instagram Graph (`v27.0`), Google Business Profile (`v1`/`v4`), Threads, LinkedIn (`/rest/posts`), Pinterest (`v5`), X (`v2` with explicit pay-per-use opt-in), and zero-cost Manual Publishing (`Copy Content` + `Download Media` + `Mark as Published`).
- **OAuth 2.0 / PKCE & Security:** Single-use hashed `OAuthStateSession`, Fernet secret storage, `TrustedPublisherHttpClient` HTTPS host allowlist, Pillow image normalization preserving originals, and 24-hour tokenized `/api/v1/public-media/{token}` delivery.
- **Durable Publishing & Scheduling:** 11-point preflight verification, MySQL `SELECT ... FOR UPDATE` job claiming, timeout -> `VerificationRequired` reconciliation, aaPanel Cron (`python -m app.cli run-due-publishes`), FullCalendar Standard monthly/weekly/daily UI (`/publishing-calendar`), Connected Accounts (`/connected-accounts`), and permanent `publication_records` history + CSV export.


## Phase 6 Automation Engine

Open **Automation** to configure independent website rules, preview a dry run,
inspect job history, or pause the engine. The Dashboard daily activity section
uses saved application records. Individual rules start disabled, and deferred
integrations show their dependency status. Add a plain-language note to each
rule to remember what it does or explain it to someone new; notes are saved with
that website's automation schedule.

- [Automation operation and data flow](docs/AUTOMATION_ENGINE.md)
- [aaPanel Cron and Supervisor setup](docs/AAPANEL_SCHEDULER_SETUP.md)
- [Phase 6 verification](docs/PHASE_6_VERIFICATION.md)
- [Deferred administrator QA](docs/DEFERRED_ISSUES.md)
