# Docker (optional)

An optional Docker stack for local runs or self-hosting. It does **not** replace the
aaPanel deployment (see `DEPLOYMENT.md`) and must never touch existing Docker services
on the production server.

## Services

| Service     | Purpose                                                        | Port |
|-------------|----------------------------------------------------------------|------|
| `api`       | FastAPI (applies `alembic upgrade head` on start)              | 8100 |
| `worker`    | `python -m workers.automation work` (Phase 6 queue worker)     | –    |
| `scheduler` | Replaces aaPanel cron: `dispatch` every `AUTOMATION_DISPATCH_INTERVAL_MINUTES`, daily `prune` | – |
| `web`       | Nuxt 4 UI, proxies `/api/*` to `api:8100`                      | 3100 |
| `db`        | Optional MySQL 8.4 (profile `db`, local use only)              | –    |

## Quick start

```bash
cp .env.example .env              # replace every CHANGE_ME (APP_SECRET_KEY, APP_ENCRYPTION_KEY, DB_PASSWORD)

# A) bundled MySQL (add DOCKER_DB_HOST=db to .env)
docker compose --profile db up -d --build

# B) existing MySQL on the Docker host (default DOCKER_DB_HOST=host.docker.internal)
docker compose up -d --build

docker compose run --rm api python -m app.cli init-admin   # first admin user
```

Open http://localhost:3100. Health: http://localhost:8100/api/v1/health.

`.env` is injected at runtime and never baked into images. `DB_HOST`, `DB_PORT`,
`STORAGE_ROOT` are overridden for containers; uploads/logs live in the `storage` volume.

## Notes

- `RUN_MIGRATIONS=false` disables the automatic migration on `api` start.
- `requirements.txt` pins `google-genai==3.6.1`, which needs `pydantic>=2.12.5` and conflicts
  with `pydantic==2.11.3`. The backend image therefore installs `google-genai==2.8.0`
  (build arg `GOOGLE_GENAI_SPEC`; set it empty to use the file as written).
- The backend image includes headless Chromium. The scanner renders pages that
  return an empty JavaScript shell when `SCANNER_ENABLE_PLAYWRIGHT=true`.
  Set that flag and rebuild the backend when upgrading an existing stack that
  disabled the browser.
- The backend runs Chromium with its sandbox enabled using the
  [Playwright 1.66.0 seccomp profile](https://github.com/microsoft/playwright/blob/v1.66.0/utils/docker/seccomp_profile.json)
  bundled in `deploy/docker/playwright-seccomp.json`.
- Stop: `docker compose down` (add `-v` to also delete DB/storage volumes — destructive).
