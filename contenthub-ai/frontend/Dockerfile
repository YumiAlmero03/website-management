# syntax=docker/dockerfile:1
# ContentHub AI — Nuxt 4 admin UI image (multi-stage, Nitro node-server output).
FROM node:22-slim AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --include=dev
COPY . .
RUN npm run build

FROM node:22-slim AS runtime
ENV NODE_ENV=production \
    NITRO_HOST=0.0.0.0 \
    NITRO_PORT=3100 \
    NUXT_API_PROXY_TARGET=http://api:8100 \
    TZ=Asia/Manila
WORKDIR /app
COPY --from=build --chown=node:node /app/.output ./.output
ARG APP_GIT_COMMIT=""
ARG APP_GIT_BRANCH=""
ARG APP_GIT_COMMIT_MESSAGE=""
ARG APP_GIT_COMMIT_DATE=""
ARG APP_BUILD_TIME=""
ENV NUXT_PUBLIC_APP_GIT_COMMIT=$APP_GIT_COMMIT \
    NUXT_PUBLIC_APP_GIT_BRANCH=$APP_GIT_BRANCH \
    NUXT_PUBLIC_APP_GIT_COMMIT_MESSAGE=$APP_GIT_COMMIT_MESSAGE \
    NUXT_PUBLIC_APP_GIT_COMMIT_DATE=$APP_GIT_COMMIT_DATE \
    NUXT_PUBLIC_APP_BUILD_TIME=$APP_BUILD_TIME
USER node
EXPOSE 3100
CMD ["node", ".output/server/index.mjs"]
