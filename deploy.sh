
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

cd "$APP_DIR"

echo "[3/5] Building backend..."
docker compose build api

echo "[4/5] Updating containers..."
docker compose up -d --no-deps api worker scheduler

echo "[5/5] Checking status..."
docker compose ps

echo "=================================="
echo " Deployment completed!"
echo " Commit: $(git rev-parse --short HEAD)"
echo "=================================="
