
#!/usr/bin/env bash
set -Eeuo pipefail

# Change this to your actual Git clone location
PROJECT_DIR="/www/wwwroot/website-management"
APP_DIR="$PROJECT_DIR/contenthub-ai"
BRANCH="main"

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

echo "[1/5] Checking GitHub updates..."

git fetch origin "$BRANCH"

# Reject local changes instead of overwriting them
if [[ -n "$(git status --porcelain)" ]]; then
  echo "Local changes detected. Deployment stopped."
  exit 1
fi

LOCAL=$(git rev-parse HEAD)
REMOTE=$(git rev-parse "origin/$BRANCH")

if [[ "$LOCAL" == "$REMOTE" ]]; then
  echo "Already up to date."
  exit 0
fi

echo "[2/5] Pulling latest code..."
git merge --ff-only "origin/$BRANCH"

export APP_GIT_COMMIT="$(git rev-parse HEAD)"
export APP_GIT_BRANCH="$(git rev-parse --abbrev-ref HEAD)"
export APP_GIT_COMMIT_MESSAGE="$(git log -1 --pretty=%s)"
export APP_GIT_COMMIT_DATE="$(git log -1 --pretty=%cI)"
export APP_BUILD_TIME="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

cd "$APP_DIR"

echo "[3/5] Building backend and frontend..."
docker compose build api web

echo "[4/5] Updating containers..."
docker compose up -d --no-deps api worker scheduler web

echo "[5/5] Checking status..."
docker compose ps

echo "=================================="
echo " Deployment completed!"
echo " Commit: $(git rev-parse --short HEAD)"
echo "=================================="
