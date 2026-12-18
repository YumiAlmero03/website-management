# LocalAI & Web Fetch Troubleshooting Guide

Use this reference to diagnose Docker networking, LocalAI model loading, authentication, Playwright rendering, and Web Fetch errors in ContentHub AI.

---

## 1. Quick Diagnostic Commands (Run on Server)

```bash
cd /www/wwwroot/website-management/contenthub-ai

# 1. Check all container statuses & health checks
docker compose ps

# 2. Check LocalAI readiness from the host (localhost-only admin port)
curl -i http://127.0.0.1:${LOCALAI_PUBLISH_PORT:-8081}/readyz

# 3. Verify API container can reach LocalAI over internal Docker DNS
docker compose exec api curl -fsS http://localai:8080/readyz

# 4. Verify Worker and Scheduler containers can reach LocalAI with API key
docker compose exec worker sh -c 'curl -fsS -H "Authorization: Bearer $LOCALAI_API_KEY" http://localai:8080/v1/models'
docker compose exec scheduler sh -c 'curl -fsS -H "Authorization: Bearer $LOCALAI_API_KEY" http://localai:8080/v1/models'

# 5. Inspect recent logs
docker compose logs --tail=80 localai
docker compose logs --tail=80 api worker

# 6. Check CPU / RAM usage of LocalAI
docker stats --no-stream localai
```

---

## 2. Error Code Reference

### LocalAI Errors

| Error Code | Root Cause | Resolution |
| --- | --- | --- |
| `LOCALAI_CONNECTION_REFUSED` | The `localai` container is stopped, starting up, or configured with `127.0.0.1` instead of `http://localai:8080/v1`. | Start LocalAI (`docker compose up -d localai`), wait for `(healthy)`, and ensure Base URL is `http://localai:8080/v1` in both `.env` and **AI Management**. |
| `LOCALAI_DNS_ERROR` | Docker DNS cannot resolve `localai`. | Ensure `localai` and `api`/`worker`/`scheduler` were started from the same `docker-compose.yml` project directory and share the default Compose network. |
| `LOCALAI_INVALID_API_KEY` | HTTP `401`/`403` from LocalAI, or stored key cannot be decrypted with `APP_ENCRYPTION_KEY`. | Verify `LOCALAI_API_KEY` in `.env` matches the LocalAI API key saved in **AI Management**, then recreate containers (`docker compose up -d localai api worker scheduler`). |
| `LOCALAI_MODEL_NOT_INSTALLED` | Requested model ID is not present in `/models` (`404` / file missing). | Run `bash deploy/docker/install-localai-model.sh`, click **Refresh Models** in **AI Management**, and select an installed model (e.g. `qwen2.5-3b-instruct`). |
| `LOCALAI_MODEL_LOAD_FAILED` | LocalAI returned HTTP `500` (`rpc error: code = Canceled`, out of memory, unsupported GGUF arch, or oversized `context_size`). | Check `docker compose logs --tail=100 localai`. Verify `context_size` is `4096`–`8192`, `gpu_layers: 0`, `f16: false` for CPU servers, and use `qwen2.5-3b-instruct` Q4_K_M. |
| `LOCALAI_CONTEXT_LIMIT_EXCEEDED` | Input prompt exceeded the model's `context_size`. | Raise `LOCALAI_CONTEXT_SIZE` up to `8192` (if RAM allows) or narrow the extraction instructions / source content size. |
| `LOCALAI_TIMEOUT` | The model took too long to start, stopped sending data or exceeded the time limit. | Check the saved provider in **AI Management**. Use a 300-second idle timeout for CPU inference and `LOCALAI_MAX_CONCURRENCY=1`. The environment fallback is `LOCALAI_TIMEOUT_SECONDS=300`. Check `docker compose stats --no-stream localai` and avoid concurrent image builds. |
| `LOCALAI_STREAM_INTERRUPTED` / `LOCALAI_STREAM_ERROR` | The model closed the stream early or reported an error. | Check the LocalAI logs and Docker memory allowance. Wait for the model to become available and run **Test Model** before retrying the affected job. |
| `LOCALAI_INVALID_JSON` / `LOCALAI_INVALID_RESPONSE` | Model returned malformed JSON or non-JSON prose. | Check **Prompt Logs** (`/prompt-logs`) to inspect the exact prompt and raw LocalAI output. Prefer `qwen2.5-3b-instruct` with clear JSON instructions. |

For streaming chat completions the read timeout measures inactivity while waiting for data, including the first token. An overall guard also checks elapsed time against three times the configured interval. Model discovery, website downloads and tool calls have separate limits. With managed schedules enabled, **Generate 10 Keywords** runs on the shared worker. Follow the job in **Automation** and check individual calls in **Prompt Logs**.

### Web Fetch & Playwright Errors

| Error Code | Root Cause | Resolution |
| --- | --- | --- |
| `WEB_FETCH_DISABLED` | Web Fetch is toggled off in AI Management or `WEB_FETCH_ENABLED=false`. | Enable Web Fetch under **AI Management → AI Configuration → Web Fetch Settings**. |
| `WEB_FETCH_SSRF_BLOCKED` | Target URL (or redirect target) resolved to loopback, private LAN, link-local, cloud metadata (`169.254.169.254`), unsafe scheme, or embedded credentials. | Use only public `http://` or `https://` URLs. Internal hosts are blocked by design. |
| `WEB_FETCH_HTTP_FORBIDDEN` | Website returned HTTP `403` or an anti-bot/CAPTCHA challenge (`cf-mitigated: challenge`, Cloudflare, Turnstile, reCAPTCHA). | ContentHub AI intentionally does not bypass CAPTCHAs or access walls. Use an official public feed/page or add manual reference items in **Content Sources**. |
| `WEB_FETCH_RATE_LIMITED` | Website returned HTTP `429 Too Many Requests`. | Respect the `Retry-After` cooldown window and avoid manual rapid refreshes. |
| `WEB_FETCH_UNAVAILABLE` | Target website returned HTTP `404`/`5xx` or timed out. | Confirm the URL loads publicly and adjust `WEB_FETCH_TIMEOUT` if the target site is slow. |
| `WEB_FETCH_JS_REQUIRED` | Page returned an empty JavaScript shell while Playwright fallback is disabled. | Enable **Playwright Fallback** in **AI Management → Web Fetch Settings** (`WEB_FETCH_PLAYWRIGHT_FALLBACK=true`). |
| `WEB_FETCH_CHROMIUM_MISSING` | Playwright Chromium binary is not installed inside the backend image. | Rebuild backend containers (`docker compose build api web && docker compose up -d --no-deps api worker scheduler`). Verify with `docker compose exec api ls -la /ms-playwright`. |
| `WEB_FETCH_PLAYWRIGHT_ERROR` | Chromium failed to launch (missing Linux shared libraries, sandbox issue, or page timeout). | Rebuild the backend image from the updated `backend/Dockerfile` which installs Playwright deps, `ca-certificates`, and fonts during image build. |
| `WEB_FETCH_NO_CONTENT` | Webpage returned HTTP 200 but contained no extractable text, tables, headings, or structured data. | Verify the URL points to an actual content page; LocalAI is intentionally skipped so it cannot fabricate content. |
| `WEB_FETCH_RESOURCE_BUSY` | Resource Guardian detected critical CPU/load, or all LocalAI/Playwright concurrency slots are occupied. | Wait briefly for active jobs to finish. Review server load under **System Health**. |

---

## 3. Verifying Model Persistence Across Container Recreation

To confirm your installed model survives container recreation (without ever running `docker compose down -v`):

```bash
docker compose up -d --force-recreate localai
sleep 5
docker compose exec api sh -c 'curl -fsS -H "Authorization: Bearer $LOCALAI_API_KEY" http://localai:8080/v1/models'
```

Your installed model (e.g., `qwen2.5-3b-instruct`) should remain listed immediately because `/models` is backed by the persistent `localai_models` Docker volume.
