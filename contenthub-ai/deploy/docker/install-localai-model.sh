#!/usr/bin/env bash
# Verify an existing LocalAI model or install CPU Q4_K_M weights for Qwen2.5 3B
# (default) or Qwen3 4B into the persistent Docker volumes.
#
# Usage (from contenthub-ai/):
#   bash deploy/docker/install-localai-model.sh
set -Eeuo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"
cd "$APP_DIR"

read_dotenv() {
  local key="$1"
  local fallback="$2"
  if [[ -f .env ]]; then
    local line
    line="$(grep -E "^[[:space:]]*${key}=" .env | tail -n 1 || true)"
    if [[ -n "$line" ]]; then
      local val="${line#*=}"
      val="${val%$'\r'}"
      # Strip matching single or double quotes if present
      if [[ "$val" =~ ^\"(.*)\"$ ]]; then
        val="${BASH_REMATCH[1]}"
      elif [[ "$val" =~ ^\'(.*)\'$ ]]; then
        val="${BASH_REMATCH[1]}"
      fi
      if [[ -n "$val" ]]; then
        printf '%s' "$val"
        return 0
      fi
    fi
  fi
  printf '%s' "$fallback"
}

MODEL_NAME="${LOCALAI_MODEL:-$(read_dotenv LOCALAI_MODEL qwen2.5-3b-instruct)}"
THREADS="${LOCALAI_THREADS:-$(read_dotenv LOCALAI_THREADS 4)}"
CONTEXT_SIZE="${LOCALAI_CONTEXT_SIZE:-$(read_dotenv LOCALAI_CONTEXT_SIZE 8192)}"
PUBLISH_PORT="${LOCALAI_PUBLISH_PORT:-$(read_dotenv LOCALAI_PUBLISH_PORT 8081)}"
API_KEY="${LOCALAI_API_KEY:-$(read_dotenv LOCALAI_API_KEY "")}"
TIMEOUT="${LOCALAI_TIMEOUT_SECONDS:-${LOCALAI_TIMEOUT:-$(read_dotenv LOCALAI_TIMEOUT_SECONDS "$(read_dotenv LOCALAI_TIMEOUT 300)")}}"

die() { printf 'Error: %s\n' "$*" >&2; exit 1; }
command -v python3 >/dev/null || die 'Install Python 3 to validate LocalAI responses.'
[[ "$MODEL_NAME" =~ ^[a-zA-Z0-9][a-zA-Z0-9._-]*$ ]] || die 'Invalid LOCALAI_MODEL.'
[[ "$PUBLISH_PORT" =~ ^[1-9][0-9]{0,4}$ && "$PUBLISH_PORT" -le 65535 ]] || die 'Invalid LOCALAI_PUBLISH_PORT.'
[[ "$TIMEOUT" =~ ^[1-9][0-9]{0,3}$ ]] || die 'Invalid LocalAI timeout in seconds.'
[[ "$API_KEY" != CHANGE_ME* ]] || die 'Replace the placeholder LOCALAI_API_KEY in .env.'

# Supply the key on stdin and keep these requests on the published loopback port.
localai_request() {
  local endpoint="$1" timeout="$2"
  shift 2
  {
    if [[ -n "$API_KEY" ]]; then printf 'Authorization: Bearer %s\n' "$API_KEY"; fi
  } | curl --disable --noproxy '*' -fsS --connect-timeout 3 --max-time "$timeout" \
    -H @- "http://127.0.0.1:${PUBLISH_PORT}${endpoint}" "$@"
}

wait_for_localai() {
  for _i in {1..30}; do
    if localai_request /readyz 3 >/dev/null 2>&1; then return 0; fi
    sleep 2
  done
  die 'LocalAI did not become ready. Inspect docker compose logs localai.'
}

model_registered() {
  localai_request /v1/models 15 | python3 -c '
import json, sys
models = json.load(sys.stdin)["data"]
print("yes" if any(model.get("id") == sys.argv[1] for model in models) else "no")
' "$MODEL_NAME"
}

echo "Starting the local inference container..."
LOCALAI_PUBLISH_PORT="$PUBLISH_PORT" LOCALAI_API_KEY="$API_KEY" docker compose up -d localai
wait_for_localai
registered="$(model_registered)"
if [[ "$registered" == yes ]]; then
  echo "Keeping existing configuration and weights for $MODEL_NAME."
else
  MODEL_URL="${LOCALAI_MODEL_URL:-$(read_dotenv LOCALAI_MODEL_URL "")}"
  MODEL_FILE="${LOCALAI_MODEL_FILE:-$(read_dotenv LOCALAI_MODEL_FILE "")}"
  MODEL_SUBDIR="${LOCALAI_MODEL_SUBDIR:-$(read_dotenv LOCALAI_MODEL_SUBDIR "")}"
  MODEL_SHA256="${LOCALAI_MODEL_SHA256:-$(read_dotenv LOCALAI_MODEL_SHA256 "")}"
  if [[ -n "$MODEL_URL" || -n "$MODEL_FILE" ]]; then
    [[ -n "$MODEL_URL" && -n "$MODEL_FILE" ]] || die 'Set LOCALAI_MODEL_URL and LOCALAI_MODEL_FILE together.'
    MODEL_SUBDIR="${MODEL_SUBDIR:-$MODEL_NAME}"
  else
    case "$MODEL_NAME" in
      qwen2.5-3b-instruct)
        MODEL_SUBDIR="${MODEL_SUBDIR:-qwen2.5-3b}"
        MODEL_FILE=Qwen2.5-3B-Instruct-Q4_K_M.gguf
        MODEL_URL="https://huggingface.co/bartowski/Qwen2.5-3B-Instruct-GGUF/resolve/main/$MODEL_FILE"
        MODEL_SHA256=9c9f56a391a3abbd5b89d0245bf6106081bcc3173119d4229235dd9d23253f94
        ;;
      qwen3-4b)
        MODEL_SUBDIR="${MODEL_SUBDIR:-qwen3-4b}"
        MODEL_FILE=Qwen3-4B-Q4_K_M.gguf
        MODEL_URL="https://huggingface.co/Qwen/Qwen3-4B-GGUF/resolve/main/$MODEL_FILE"
        MODEL_SHA256=7485fe6f11af29433bc51cab58009521f205840f5b4ae3a32fa7f92e8534fdf5
        ;;
      *) die 'For a new custom model, set LOCALAI_MODEL_URL and LOCALAI_MODEL_FILE.' ;;
    esac
  fi
  [[ "$MODEL_SUBDIR" =~ ^[a-zA-Z0-9][a-zA-Z0-9._-]*$ ]] || die 'Invalid LOCALAI_MODEL_SUBDIR.'
  [[ "$MODEL_FILE" =~ ^[a-zA-Z0-9][a-zA-Z0-9._-]*\.gguf$ ]] || die 'Invalid LOCALAI_MODEL_FILE.'
  [[ -z "$MODEL_SHA256" || "$MODEL_SHA256" =~ ^[a-f0-9]{64}$ ]] || die 'Invalid LOCALAI_MODEL_SHA256.'
  [[ "$THREADS" =~ ^[1-9][0-9]*$ && "$CONTEXT_SIZE" =~ ^[1-9][0-9]*$ ]] || die 'Invalid thread count or context size.'

  echo "Preparing $MODEL_NAME with the llama-cpp CPU backend..."
  docker compose exec -T localai sh -s -- "$MODEL_NAME" "$MODEL_SUBDIR" "$MODEL_FILE" \
    "$MODEL_URL" "$MODEL_SHA256" "$THREADS" "$CONTEXT_SIZE" <<'INSTALL'
set -eu
name=$1
target="/models/$2/$3"
config="/models/$name.yaml"
# An unregistered model may already have administrator-managed configuration.
if [ -e "$config" ] || [ -e "/models/$name.yml" ]; then
  echo "Existing configuration for $name was kept. Check the LocalAI logs for loading errors." >&2
  exit 1
fi
if [ ! -d /backends/llama-cpp ] || [ -z "$(ls -A /backends/llama-cpp)" ]; then
  /local-ai backends install llama-cpp
fi
mkdir -p "/models/$2"
weights="$target"
if [ ! -s "$target" ]; then
  weights="$target.part"
  curl -fL --connect-timeout 15 --max-time 3600 --retry 3 --progress-bar -o "$weights" -- "$4"
fi
if [ -n "$5" ]; then
  printf '%s  %s\n' "$5" "$weights" | sha256sum -c -
fi
if [ "$weights" != "$target" ]; then mv "$weights" "$target"; fi

# Refuse to overwrite a configuration created during a long model download.
set -C
cat > "$config" <<EOF
name: $name
backend: llama-cpp
context_size: $7
threads: $6
f16: false
gpu_layers: 0
mmap: true
parameters:
  model: $2/$3
  temperature: 0.2
  top_p: 0.95
template:
  use_tokenizer_template: true
EOF
INSTALL
  docker compose restart localai
  wait_for_localai
  registered="$(model_registered)"
  [[ "$registered" == yes ]] || die "LocalAI did not register $MODEL_NAME."
fi

echo "Verifying JSON inference for $MODEL_NAME (timeout ${TIMEOUT}s)..."
localai_request /v1/chat/completions "$TIMEOUT" \
  -H "Content-Type: application/json" \
  -d "{\"model\":\"${MODEL_NAME}\",\"messages\":[{\"role\":\"system\",\"content\":\"Return only valid JSON.\"},{\"role\":\"user\",\"content\":\"Return {\\\"status\\\":\\\"ready\\\"}\"}],\"chat_template_kwargs\":{\"enable_thinking\":false},\"response_format\":{\"type\":\"json_object\"},\"temperature\":0,\"max_tokens\":128}" \
  | python3 -c '
import json, re, sys
raw = sys.stdin.read()
try:
    payload = json.loads(raw)
    if "error" in payload:
        raise ValueError(f"LocalAI error: {payload[\"error\"]}")
    choice = payload["choices"][0]
    content = re.sub(r"(?s)^\s*<think>.*?</think>", "", choice["message"]["content"]).strip()
    if choice.get("finish_reason") == "length" or json.loads(content) != {"status": "ready"}:
        raise ValueError(f"Unexpected output (finish_reason={choice.get(\"finish_reason\")}): {content[:200]}")
except Exception as exc:
    raise SystemExit(
        f"LocalAI returned an invalid or incomplete JSON verification response ({exc}). "
        f"Raw: {raw[:200]}"
    )
'
echo "LocalAI model '$MODEL_NAME' is installed and verified."
