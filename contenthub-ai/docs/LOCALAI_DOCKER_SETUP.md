# LocalAI Docker Setup Guide (ContentHub AI)

This guide explains how LocalAI is integrated into the ContentHub AI Docker Compose stack and how to install models, configure authentication, tune conservative aaPanel resource limits, and maintain persistent volumes safely.

---

## 1. Prerequisites

- Docker Engine + Docker Compose v2 (`docker compose version`)
- Existing ContentHub AI repository and protected `.env` (`chmod 600 contenthub-ai/.env`)
- At least **10 GB free disk space** for the LocalAI container image, backends, and a quantized 2B–4B GGUF model (~2–3 GB on disk)
- Recommended spare host resources on a shared aaPanel server: at least **4 CPU cores** and **8 GB RAM** available for the `localai` container (configurable via `.env`)

---

## 2. Docker Compose Architecture

The `localai` service is defined directly in `contenthub-ai/docker-compose.yml`:

- **Pinned CPU image**: `localai/localai:v3.12.1` (non-AIO image; does **not** automatically download large multi-model bundles)
- **Optional NVIDIA GPU overlay**: `contenthub-ai/docker-compose.localai-gpu.yml` (`localai/localai:v3.12.1-gpu-nvidia-cuda-12`)
- **Docker network**: Shares the existing ContentHub AI Compose network so `api`, `worker`, and `scheduler` reach LocalAI over Docker DNS at:
  ```text
  http://localai:8080/v1
  ```
  Never use `http://127.0.0.1:8080/v1` or `http://127.0.0.1:8081/v1` from inside the `api`, `worker`, or `scheduler` containers—inside a container, `127.0.0.1` refers to that container itself, not `localai`.
- **Public exposure**: LocalAI is **never exposed publicly**. By default, port `8080` is bound strictly to `127.0.0.1:${LOCALAI_PUBLISH_PORT:-8081}:8080` for local host administration and verification only.
- **Health check**: Polls `http://127.0.0.1:8080/readyz` inside the container every 30s.
- **Non-blocking fault isolation**: `api`, `worker`, `scheduler`, and `web` do **not** declare a blocking `depends_on` on `localai`. If LocalAI is stopped or offline, unrelated ContentHub AI features (dashboard, publishing, Google indexing, Gemini article generation) continue working normally.

### Persistent Storage Volumes

Models, downloaded backends, configuration files, and runtime data persist across container restarts and image rebuilds via named Docker volumes:

| Docker Volume | Container Mount | Contents |
| --- | --- | --- |
| `localai_models` | `/models` | Installed GGUF model files and `.yaml` model configs |
| `localai_backends` | `/backends` | Downloaded inference backends (e.g., `llama-cpp`) |
| `localai_config` | `/configuration` | LocalAI runtime configuration files |
| `localai_data` | `/data` | LocalAI application metadata and state |

> **Important:** Never run `docker compose down -v` during normal deployments or restarts. The `-v` flag deletes named volumes, including MySQL data and downloaded LocalAI models.

---

## 3. Environment Configuration & Precedence

Configure the following variables in `contenthub-ai/.env` (see `contenthub-ai/.env.example`):

```env
LOCALAI_ENABLED=true
LOCALAI_BASE_URL=http://localai:8080/v1
LOCALAI_API_KEY=<generate-strong-random-key>
LOCALAI_MODEL=qwen2.5-3b-instruct
LOCALAI_THREADS=4
LOCALAI_CONTEXT_SIZE=8192
LOCALAI_TIMEOUT_SECONDS=300
LOCALAI_MAX_CONCURRENCY=1
LOCALAI_MAX_OUTPUT_TOKENS=1536
LOCALAI_CPU_LIMIT=4.0
LOCALAI_MEMORY_LIMIT=8g
LOCALAI_PUBLISH_PORT=8081
```

Generate a strong LocalAI API key without committing secrets to Git:

```bash
python3 -c 'import secrets; print(secrets.token_urlsafe(32))'
```

### Configuration Precedence (Database vs `.env`)

1. **Active LocalAI provider in AI Management (MySQL `ai_providers`)** takes precedence over `.env` `LOCALAI_BASE_URL`, `LOCALAI_API_KEY`, `LOCALAI_MODEL`, `LOCALAI_TIMEOUT_SECONDS`, and `LOCALAI_MAX_OUTPUT_TOKENS`. Check the effective idle timeout under **AI Management**. On CPU hosts use 300 seconds for each saved LocalAI provider. Earlier `LOCALAI_TIMEOUT` and `LOCALAI_MAX_CONCURRENT_JOBS` names still work when the corresponding new names are absent.
2. **`.env` `LOCALAI_*` variables** act as the runtime fallback for `api`, `worker`, and `scheduler` when no active DB LocalAI provider is configured, and directly control the `localai` container's own `API_KEY`, `THREADS`, `CONTEXT_SIZE`, CPU limit, and memory limit.
3. **External LocalAI host (optional)**: To connect to an externally hosted LocalAI instance instead of the bundled container, set `LOCALAI_BASE_URL` (or the AI Management provider Base URL) to that server's `/v1` endpoint and leave the bundled `localai` service stopped.

---

### Where the model runs

The CPU image uses the processor and RAM of the Docker host. Docker Desktop on an Apple Silicon Mac uses the Mac's CPU through a Linux VM. This configuration does not use the Apple GPU or Neural Engine. On aaPanel the same container uses the server's CPU and RAM. Keep the model endpoint local to that host.

For an all-Compose installation use `http://localai:8080/v1` on either host. If aaPanel runs the API and worker directly under Supervisor, use `http://127.0.0.1:8081/v1` with the actual `LOCALAI_PUBLISH_PORT` in place of 8081. The native installer supplies this URL and a random key for new environments. Existing installations should check the saved URL and key as well as `.env`.

## 4. Recommended Model Setup (CPU-Safe 3B Quantized)

Start with **`qwen2.5-3b-instruct`** (`Q4_K_M`, ~2.1 GB): lightweight enough for shared aaPanel CPU servers while reliably producing structured JSON for keyword extraction, webpage analysis, and Content Sources record extraction.

Start LocalAI and run the idempotent installer script:

```bash
cd /www/wwwroot/website-management/contenthub-ai
docker compose up -d localai
bash deploy/docker/install-localai-model.sh
```

The installer waits for readiness and checks the registered models. It preserves existing model weights and YAML. For new installations it supports `LOCALAI_MODEL=qwen2.5-3b-instruct` and `LOCALAI_MODEL=qwen3-4b`, verifies the downloaded model checksum, and creates a CPU configuration in the persistent models volume. It checks a live JSON completion with the configured API key. Internet access is required for initial downloads.

### Optional NVIDIA GPU Mode

Only on hosts with NVIDIA drivers and NVIDIA Container Toolkit installed:

```bash
docker compose -f docker-compose.yml -f docker-compose.localai-gpu.yml up -d localai
```

---

## 5. Conservative Resource Limits & Benchmarking

Default limits protect co-hosted websites and databases on aaPanel:

- **CPU limit**: `4.0` cores (`LOCALAI_CPU_LIMIT`)
- **Memory limit**: `8g` (`LOCALAI_MEMORY_LIMIT`)
- **Model threads**: `4` (`LOCALAI_THREADS`)
- **Context window**: `8192` tokens (`LOCALAI_CONTEXT_SIZE`)
- **Concurrent inference jobs**: `1` (`LOCALAI_MAX_CONCURRENCY=1`, `PARALLEL_REQUESTS=false`, `SINGLE_ACTIVE_BACKEND=true`)

ContentHub AI's **Resource Guardian** also monitors host CPU, RAM, and 1-minute load average and defers non-essential AI jobs whenever the server enters a critical resource state.

Monitor live container usage before raising limits:

```bash
docker compose stats --no-stream localai
```

Run image builds while generation is idle. On hosts with limited memory, use a smaller model or reduce its context window. An installed model's YAML can override the container's context and thread settings. Check it before recreating the container.

```bash
docker compose up -d --force-recreate localai
```

---

## 6. Safe Container Restarts, Backups & Rollback

### Restarting Without Losing Models or Database

```bash
cd /www/wwwroot/website-management/contenthub-ai
docker compose restart localai
# Or recreate application containers after a git pull:
docker compose build api web
docker compose up -d --no-deps api worker scheduler web
```

### Backing Up Models and MySQL Before Major Changes

```bash
# Back up LocalAI models volume to a tarball
docker run --rm -v contenthub-ai_localai_models:/models:ro -v /www/wwwroot/backup:/backup alpine \
  tar czf /backup/localai-models-$(date +%F).tar.gz -C /models .
```

### Safe Rollback

1. To revert a LocalAI image upgrade without touching model files, change `LOCALAI_IMAGE` in `.env` back to the prior pinned tag and run `docker compose up -d --no-deps localai`.
2. To temporarily disable LocalAI without stopping ContentHub AI, set `LOCALAI_ENABLED=false` (or toggle the LocalAI provider inactive in **AI Management**) and run `docker compose stop localai`.
