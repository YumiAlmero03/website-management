# ContentHub AI — aaPanel Deployment Guide

> **Safety Notice:** Never modify unrelated production websites, existing Docker services on the server, or global aaPanel configurations. ContentHub AI runs natively with aaPanel Nginx, PM2, Supervisor, Cron, and existing MySQL.

## Server Paths & Ports

| Item | Value |
|---|---|
| App Directory | `/www/wwwroot/webtracker.com/contenthub-ai` (or `/www/wwwroot/contenthub-ai`) |
| Persistent Storage | `/www/wwwroot/.contenthub-storage` (or `/www/contenthub-storage`, outside app folder) |
| Frontend (PM2) | `127.0.0.1:3100` |
| Backend API (Supervisor) | `127.0.0.1:8100` |
| MySQL | Existing aaPanel MySQL (`127.0.0.1:3306`, dedicated DB & non-root user) |

---

## Step-by-Step aaPanel Installation

### 1. Enable `supervisor` in Python Manager *(aaPanel UI)*
1. Go to **aaPanel → Website → Python Project → Version Management**.
2. Click **Module** next to **Python 3.12.x**, type `supervisor`, and click **Install**.

### 2. Create a Dedicated MySQL Database *(aaPanel UI)*
1. Go to **aaPanel → Databases → MySQL → Add DB**.
2. Create an empty `utf8mb4` database (e.g., `contenthub_ai_local`) with a dedicated local user and strong password.

### 3. Run Initial Setup *(One-Time Terminal Step)*
1. Open **aaPanel → Terminal** and run:
```bash
export PATH="/www/server/pyporject_evn/versions/3.12.3/bin:/www/server/nodejs/v22.12.0/bin:$PATH"
cd /www/wwwroot/webtracker.com/contenthub-ai
APP_DIR="$PWD" STORAGE_ROOT=/www/wwwroot/.contenthub-storage bash setup-aapanel.sh
```
2. Follow the prompts to enter your site URL, database credentials, and initial Administrator account.

### 4. Add Nginx Reverse Proxy *(aaPanel UI)*
1. Go to **aaPanel → Website → PHP Project** and create/open your site (`Pure Static`, empty public root folder such as `/www/wwwroot/contenthub-public`).
2. Open **Config** and add inside `server { ... }`:
   - `location /api/` → `proxy_pass http://127.0.0.1:8100;`
   - `location /` → `proxy_pass http://127.0.0.1:3100;`
3. Save and open `/login` in your browser.

### 5. Add Scheduled Scanning in Cron *(aaPanel UI)*
1. Go to **aaPanel → Cron**, choose **Shell Script**, set **N Minutes = 5**, and add:
```bash
cd /www/wwwroot/webtracker.com/contenthub-ai/backend
runuser -u www -- /www/wwwroot/webtracker.com/contenthub-ai/backend/.venv/bin/python -m app.cli run-due-scans >> /www/wwwroot/.contenthub-storage/logs/cron-scanner.log 2>&1
```
*(Uses a MySQL `GET_LOCK` advisory lock and `psutil` Resource Guardian so overlapping or high-load runs exit safely.)*

When a monitored site serves JavaScript-only pages, install `playwright==1.66.0`
in the backend virtual environment. Use that environment's
`python -m playwright install --only-shell chromium` as the service account
after installing the required Chromium system libraries. Set
`SCANNER_ENABLE_PLAYWRIGHT=true` and restart the backend and worker. Full Scan
uses the browser when the initial HTML has scripts and an empty visible body.
Chromium's sandbox requires support for unprivileged user namespaces.

### 6. Optional: Add Scheduled Pending AI Job Recovery in Cron *(aaPanel UI)*
1. For deferred/queued Phase 3 Gemini draft jobs (quota recovery or Resource Guardian deferrals), add another **5-minute** Cron job:
```bash
cd /www/wwwroot/webtracker.com/contenthub-ai/backend
runuser -u www -- /www/wwwroot/webtracker.com/contenthub-ai/backend/.venv/bin/python -m app.cli run-pending-ai-jobs --limit 10 >> /www/wwwroot/.contenthub-storage/logs/cron-ai-jobs.log 2>&1
```
2. When upgrading to Phase 3 on an existing installation, activate `backend/.venv`, install updated dependencies (`pip install -r backend/requirements.txt`), run `.venv/bin/alembic upgrade head`, rebuild `frontend` (`npm run build`), and restart Supervisor/PM2.

---

## Backup & Rollback Summary

1. **View Logs (UI):** Open **aaPanel → Files** → `/www/wwwroot/.contenthub-storage/logs/`.
2. **Database Backup (UI):** Use **aaPanel → Databases → Backup** (or **Cron → Backup Database**) before applying new database migrations.
3. **Rollback:** Revert to the previous Git commit, run `setup-aapanel.sh --resume` from **aaPanel → Cron**, and restore the database backup in **aaPanel → Databases** only if a schema migration must be reverted.


---

## Phase 4 Operations — Publishing Worker, aaPanel Cron & Public Media

### 1. Environment Variables (`backend/.env`)

```dotenv
PUBLIC_MEDIA_BASE_URL=https://api.your-contenthub-domain.com
OAUTH_ALLOWED_REDIRECT_HOSTS=admin.your-contenthub-domain.com
META_GRAPH_API_VERSION=v27.0
LINKEDIN_API_VERSION=202610
PUBLISHING_REQUEST_TIMEOUT_SECONDS=30
PUBLISHING_STALE_TIMEOUT_MINUTES=15
PUBLISHING_MAX_ATTEMPTS=3
```

### 2. Database Migration & Safe Upgrade

Always back up MySQL with `mysqldump` prior to running schema migrations in production:

```bash
cd backend
source .venv/bin/activate
alembic upgrade head
alembic current  # verify 20261128_0008 (head)
python -m app.cli check-db
```

### 3. aaPanel Cron Scheduler (Due Scheduled Publishes & Retries)

Configure an aaPanel Shell Script cron job every 1 minute to process due scheduled posts and deferred retry jobs safely under a non-blocking MySQL advisory lock (`contenthub_publishing_jobs_lock`):

```bash
cd /www/wwwroot/contenthub-ai/backend && runuser -u www -- "$PWD/.venv/bin/python" -m app.cli run-due-publishes --limit 10 >> /www/wwwlogs/contenthub-publishing-cron.log 2>&1
```

Manual single-job execution (used internally by detached Publish Now dispatchers or operator diagnostics):

```bash
cd /www/wwwroot/contenthub-ai/backend && .venv/bin/python -m app.cli run-publish-job --job-id <JOB_ID>
```

### 4. Daily Google Indexing at 11:00 AM (`Asia/Manila`)

The scheduled job checks up to 200 URLs per app-local day across verified sites,
prioritizing uninspected URLs within each site. Any backlog carries forward to
subsequent daily runs. This uses Google's URL Inspection API to check index
status. For bulk discovery of regular pages, submit the site's sitemap in
Search Console.

In addition to the built-in FastAPI daily 11:00 AM scheduler (`INDEXING_DAILY_SCHEDULE_ENABLED=true`, `INDEXING_DAILY_RUN_HOUR=11`, `INDEXING_DAILY_RUN_MINUTE=0`), configure a daily 11:00 AM (`0 11 * * *`) cron job so scheduled indexing runs even if the web process is restarted:

```bash
0 11 * * * cd /www/wwwroot/contenthub-ai/backend && runuser -u www -- "$PWD/.venv/bin/python" -m app.cli run-daily-indexing >> /www/wwwlogs/contenthub-indexing-cron.log 2>&1
```

### 5. Monitor scheduled tasks

Open **System → Cron & Scheduler** in ContentHub. The built-in indexing scheduler
reports its latest check. Each scheduled CLI command records its start, outcome,
and a short diagnostic in the shared persistent storage under
`logs/cron-runs`. The page updates every 30 seconds. History starts with the first
run after deployment. “No runs recorded” can also mean the task has no schedule.

Use the same application account and `STORAGE_ROOT` for FastAPI and the aaPanel
jobs. Adjust `www` in the commands above if your application runs as another user.
Overdue checks use the documented schedule intervals. For a command that never
starts, check aaPanel's task log for shell, path, or permission errors.

## Phase 6 managed scheduler

Use [aaPanel Scheduler Setup](AAPANEL_SCHEDULER_SETUP.md) for the Phase 6
migration, private Supervisor worker, and cron dispatcher. The earlier
scan, publishing, and daily indexing schedule examples are skipped in managed
mode. Keep the pending AI recovery task for manually requested work.

## Docker LocalAI & Web Fetch on aaPanel

- Integrated `localai` service (`localai/localai:v3.12.1`) runs on the internal Docker Compose network at `http://localai:8080/v1` with localhost-only host port `127.0.0.1:8081:8080` and persistent volumes (`localai_models`, `localai_backends`, `localai_data`).
- Use `bash deploy/docker/install-localai-model.sh` to install and verify `qwen2.5-3b-instruct` (Q4_K_M) without overwriting existing MySQL or model volumes.
- Use `/www/wwwroot/website-management/deploy.sh` (or `deploy.sh --force` after `.env` changes) for non-destructive deployments; **never** run `docker compose down -v` during normal deployments.
- Full guides: [LocalAI Docker Setup](LOCALAI_DOCKER_SETUP.md), [Web Fetch](WEB_FETCH.md), and [LocalAI Troubleshooting](LOCALAI_TROUBLESHOOTING.md).
