
#!/usr/bin/env bash
set -Eeuo pipefail

# Change this to your actual Git clone location
PROJECT_DIR="/www/wwwroot/website-management"
APP_DIR="$PROJECT_DIR/contenthub-ai"
BRANCH="main"
FORCE_DEPLOY=false

if [[ "${1:-}" == "--force" ]]; then
  FORCE_DEPLOY=true
fi

echo "=================================="
echo " ContentHub AI - Docker Deployment"
echo "=================================="

cd "$PROJECT_DIR"

# Prevent concurrent deployments
exec 9>/tmp/contenthub-ai-deploy.lock
flock -n 9 || {
  echo "Another deployment is running."
  exit 1
}

echo "[1/6] Checking GitHub updates..."

git fetch origin "$BRANCH"

# Reject local changes instead of overwriting them
if [[ -n "$(git status --porcelain)" ]]; then
  echo "Local changes detected. Deployment stopped."
  exit 1
fi

LOCAL=$(git rev-parse HEAD)
REMOTE=$(git rev-parse "origin/$BRANCH")

if [[ "$LOCAL" == "$REMOTE" && "$FORCE_DEPLOY" != "true" ]]; then
  echo "Already up to date. Pass --force to rebuild and restart anyway."
  exit 0
fi

if [[ "$LOCAL" != "$REMOTE" ]]; then
  echo "[2/6] Pulling latest code..."
  git merge --ff-only "origin/$BRANCH"
else
  echo "[2/6] Force deploy requested; using current commit..."
fi

export APP_GIT_COMMIT="$(git rev-parse HEAD)"
export APP_GIT_BRANCH="$(git rev-parse --abbrev-ref HEAD)"
export APP_GIT_COMMIT_MESSAGE="$(git log -1 --pretty=%s)"
export APP_GIT_COMMIT_DATE="$(git log -1 --pretty=%cI)"
export APP_BUILD_TIME="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

cd "$APP_DIR"

echo "[3/6] Ensuring LocalAI container is running (volumes preserved)..."
if grep -Eq '^LOCALAI_ENABLED=(true|1|yes)' .env 2>/dev/null; then
  docker compose up -d localai
else
  echo "LOCALAI_ENABLED is not true in .env; skipping bundled localai start."
fi

echo "[4/6] Building backend and frontend..."
docker compose build api web

echo "[5/6] Applying Alembic migrations and updating application containers (never using down -v)..."
docker compose run --rm --no-deps api alembic upgrade head
docker compose up -d --no-deps api worker scheduler web

echo "[6/6] Checking status..."
docker compose ps

echo "=================================="
echo " Deployment completed!"
echo " Commit: $(git rev-parse --short HEAD)"
echo "=================================="
