# syntax=docker/dockerfile:1
# ContentHub AI — backend image (FastAPI API + automation worker + scheduler).
# Build context: repository root (contenthub-ai/). See docker-compose.yml.
FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    TZ=Asia/Manila

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        fonts-dejavu-core \
        libatomic1 \
        tzdata \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --system --create-home --uid 10001 contenthub \
    && mkdir -p /app/backend /data/storage \
    && chown -R contenthub:contenthub /app /data

WORKDIR /app/backend

# NOTE: requirements.txt pins google-genai==3.6.1, which requires pydantic>=2.12.5 and
# conflicts with the pinned pydantic==2.11.3 (pip ResolutionImpossible). Until the pins are
# reconciled upstream, the image installs a google-genai version that resolves against the
# other pins. Set GOOGLE_GENAI_SPEC="" to use requirements.txt exactly as written.
ARG GOOGLE_GENAI_SPEC="google-genai==2.8.0"
COPY backend/requirements.txt ./requirements.txt
RUN if [ -n "$GOOGLE_GENAI_SPEC" ]; then \
      sed -i "s|^google-genai==.*|${GOOGLE_GENAI_SPEC}|" requirements.txt; \
    fi \
    && pip install -r requirements.txt

ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
RUN pip install playwright==1.66.0 \
    && python -m playwright install --with-deps --only-shell chromium \
    && rm -rf /var/lib/apt/lists/*

COPY --chown=contenthub:contenthub backend/ /app/backend/
COPY --chown=contenthub:contenthub deploy/docker/backend-entrypoint.sh /usr/local/bin/backend-entrypoint
COPY --chown=contenthub:contenthub deploy/docker/scheduler.sh /usr/local/bin/scheduler
RUN chmod +x /usr/local/bin/backend-entrypoint /usr/local/bin/scheduler

ARG APP_GIT_COMMIT=""
ARG APP_GIT_BRANCH=""
ARG APP_GIT_COMMIT_MESSAGE=""
ARG APP_GIT_COMMIT_DATE=""
ARG APP_BUILD_TIME=""
ENV APP_GIT_COMMIT=$APP_GIT_COMMIT \
    APP_GIT_BRANCH=$APP_GIT_BRANCH \
    APP_GIT_COMMIT_MESSAGE=$APP_GIT_COMMIT_MESSAGE \
    APP_GIT_COMMIT_DATE=$APP_GIT_COMMIT_DATE \
    APP_BUILD_TIME=$APP_BUILD_TIME

USER contenthub
ENV STORAGE_ROOT=/data/storage
VOLUME ["/data/storage"]
EXPOSE 8100

ENTRYPOINT ["backend-entrypoint"]
CMD ["api"]
