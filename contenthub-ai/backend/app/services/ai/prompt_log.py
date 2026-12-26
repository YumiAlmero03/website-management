from __future__ import annotations

import json
import re
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.exceptions import ConfigurationError
from app.core.logging import REDACTED, get_logger, redact_text
from app.core.security import encrypt_secret
from app.models.base import ensure_utc, utc_now
from app.services.ai.exceptions import (
    AiError,
    AiQuotaExhaustedError,
    AiResponseValidationError,
    AiTransientError,
)

MAX_LOG_TEXT = 64_000
MAX_LOG_EVENTS = 60
MAX_EVENT_MESSAGE = 500
MAX_EVENT_DETAIL = 1200
_VALID_EVENT_LEVELS = frozenset({"info", "success", "warning", "error"})
logger = get_logger("ai.prompt_log")

# JSON, quoted assignments, and URL query parameters can appear inside prompt text.
_CREDENTIAL_ASSIGNMENT = re.compile(
    r"(?i)(\b(?:[\w-]*(?:password|passwd|secret|api[_-]?key|credential|private[_-]?key)"
    r"[\w-]*|(?:access|refresh|session|csrf|oauth)[_-]?token|(?:set[_-]?)?cookie|"
    r"authorization|x[_-]csrf[_-]token|token)\b[\"']?\s*[:=]\s*)"
    r"(\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|[^\s&;,\"'<>}]+)"
)
_CREDENTIAL_HEADER = re.compile(r"(?im)^(\s*(?:set-cookie|cookie|authorization)\s*:\s*)[^\r\n]+")


def redact_ai_log_text(text: str, api_key: str = "") -> str:
    if api_key:
        text = text.replace(api_key, REDACTED)
    text = redact_text(text)
    text = _CREDENTIAL_HEADER.sub(lambda match: match[1] + REDACTED, text)

    def mask_assignment(match: re.Match[str]) -> str:
        quote = match[2][0] if match[2][0] in "\"'" else ""
        return f"{match[1]}{quote}{REDACTED}{quote}"

    return _CREDENTIAL_ASSIGNMENT.sub(mask_assignment, text)


def _sanitize_text(value: str, encryption_key: str, api_key: str) -> str:
    key = encryption_key.strip()
    masked = value.replace(key, REDACTED) if key else value
    return redact_ai_log_text(masked, api_key)


def _sanitize_events(
    events: list[dict[str, Any]] | None, encryption_key: str, api_key: str
) -> list[dict[str, Any]] | None:
    if not events:
        return None
    cleaned: list[dict[str, Any]] = []
    for raw in events[:MAX_LOG_EVENTS]:
        if not isinstance(raw, dict):
            continue
        message = str(raw.get("message") or "").strip()
        if not message:
            continue
        level = str(raw.get("level") or "info").strip().lower()
        if level not in _VALID_EVENT_LEVELS:
            level = "info"
        stage = str(raw.get("stage") or "step").strip()[:48] or "step"
        timestamp = str(raw.get("timestamp") or utc_now().isoformat())[:64]
        elapsed_raw = raw.get("elapsed_ms")
        elapsed_ms = (
            max(0, int(elapsed_raw))
            if isinstance(elapsed_raw, int | float) and not isinstance(elapsed_raw, bool)
            else None
        )
        detail_raw = raw.get("detail")
        detail = (
            _sanitize_text(str(detail_raw), encryption_key, api_key)[:MAX_EVENT_DETAIL]
            if detail_raw is not None and str(detail_raw).strip()
            else None
        )
        item: dict[str, Any] = {
            "timestamp": timestamp,
            "elapsed_ms": elapsed_ms,
            "stage": stage,
            "level": level,
            "message": _sanitize_text(message, encryption_key, api_key)[:MAX_EVENT_MESSAGE],
        }
        if detail:
            item["detail"] = detail
        cleaned.append(item)
    return cleaned or None


def encrypt_prompt_exchange(
    encryption_key: str,
    *,
    system_instruction: str | None = None,
    user_prompt: str | None = None,
    response: str | None = None,
    error_detail: str | None = None,
    events: list[dict[str, Any]] | None = None,
    started_at: str | None = None,
    finished_at: str | None = None,
    api_key: str = "",
) -> str | None:
    values = {
        "system_instruction": system_instruction,
        "user_prompt": user_prompt,
        "response": response,
        "error_detail": error_detail,
    }
    sanitized = {
        field: _sanitize_text(value, encryption_key, api_key)
        for field, value in values.items()
        if value is not None
    }
    payload: dict[str, Any] = {field: value[:MAX_LOG_TEXT] for field, value in sanitized.items()}
    safe_events = _sanitize_events(events, encryption_key, api_key)
    if safe_events:
        payload["events"] = safe_events
    if started_at:
        payload["started_at"] = started_at
    if finished_at:
        payload["finished_at"] = finished_at
    try:
        return encrypt_secret(
            json.dumps(
                {
                    **payload,
                    "truncated": any(len(value) > MAX_LOG_TEXT for value in sanitized.values()),
                },
                ensure_ascii=False,
            ),
            encryption_key,
        )
    except ConfigurationError:
        logger.warning("Prompt text capture is unavailable because the encryption key is invalid.")
        return None


def resolve_prompt_log_source_page(
    task_type: str,
    *,
    website_id: int | None = None,
    website_content_id: int | None = None,
) -> str:
    """Resolve the admin UI route where an AI prompt log originated."""
    normalized = (task_type or "").strip().lower()
    if normalized in {
        "knowledge_analysis",
        "blog_category_classification",
        "planned_keyword_generation",
        "planned_keyword_preparation",
    }:
        return f"/websites/{website_id}" if website_id else "/websites"
    if normalized == "keyword_refinement":
        if website_content_id:
            return f"/content-library/{website_content_id}"
        if website_id:
            return f"/websites/{website_id}"
        return "/content-approval"
    if normalized == "content_source_extraction":
        return "/content-sources"
    if normalized in {
        "blog_keyword_research",
        "blog_topic_similarity",
        "blog_research",
        "blog_link_relevance",
    }:
        return "/blog-generation"
    if normalized in {"article_generation", "blog_image_generation"}:
        return "/website-blogs"
    if normalized in {
        "editorial_topic_suggestion",
        "editorial_backlink_copy",
        "editorial_random_ideas",
    }:
        return "/editorial-planner"
    if normalized in {"social_generation", "social_image_generation"}:
        return "/social-media"
    if normalized == "editorial_image_generation":
        return "/medium-blogs"
    if normalized == "connection_probe":
        return "/ai-management"
    if normalized == "web_fetch_analysis":
        return f"/websites/{website_id}" if website_id else "/ai-management"
    return f"/websites/{website_id}" if website_id else "/prompt-logs"


def classify_ai_log_status(exc: Exception) -> str:
    """Map an AI call exception into a standard ai_generation_logs.status value."""
    if isinstance(exc, AiQuotaExhaustedError):
        return "quota_blocked"
    if isinstance(exc, AiError) and exc.status_code == 429:
        return "rate_limited"
    if isinstance(exc, AiResponseValidationError):
        return "invalid_response"
    if isinstance(exc, AiTransientError):
        detail = str(exc).lower()
        if "timed out" in detail or "timeout" in detail:
            return "timeout"
        return "failed"
    if isinstance(exc, ValueError):
        return "invalid_response"
    detail = str(exc).lower()
    if "timed out" in detail or "timeout" in detail:
        return "timeout"
    return "failed"


def format_ai_error_detail(
    exc: Exception | None,
    *,
    error_code: str | None = None,
    error_message: str | None = None,
    api_key: str = "",
) -> str | None:
    """Build a redacted, end-to-end diagnostic trace explaining why an AI call failed."""
    parts: list[str] = []
    if error_code:
        parts.append(f"Error code: {error_code}")
    if error_message:
        parts.append(f"Summary: {error_message}")
    current: BaseException | None = exc
    seen: set[int] = set()
    depth = 0
    while current is not None and id(current) not in seen and depth < 4:
        seen.add(id(current))
        detail = getattr(current, "detail", None) or str(current)
        label = "Exception" if depth == 0 else f"Caused by ({depth})"
        parts.append(f"{label} [{type(current).__name__}]: {detail}")
        current = current.__cause__ or current.__context__
        depth += 1
    if not parts:
        return None
    return redact_ai_log_text("\n".join(parts), api_key)


def _resolve_error_code(exc: Exception | None, explicit_code: str | None) -> str | None:
    if explicit_code:
        return explicit_code[:64]
    if exc is None:
        return None
    if isinstance(exc, AiError) and exc.code:
        return exc.code[:64]
    code = getattr(exc, "code", None)
    if isinstance(code, str) and code.strip():
        return code.strip()[:64]
    return type(exc).__name__[:64]


def record_ai_prompt_log(
    *,
    ai_repo: Any | None = None,
    db: Any | None = None,
    encryption_key: str,
    task_type: str,
    model_name: str,
    status: str,
    ai_provider_id: int | None = None,
    website_id: int | None = None,
    website_content_id: int | None = None,
    job_id: int | None = None,
    prompt_template_id: int | None = None,
    context_mode: str = "optimized",
    cache_hit: bool = False,
    cache_key_hash: str | None = None,
    system_instruction: str | None = None,
    user_prompt: str | None = None,
    response_text: str | None = None,
    provider_result: Any | None = None,
    api_key: str = "",
    latency_ms: int | None = None,
    estimated_input_tokens: int | None = None,
    measured_input_tokens: int | None = None,
    measured_output_tokens: int | None = None,
    total_measured_tokens: int | None = None,
    error_code: str | None = None,
    error_message: str | None = None,
    exception: Exception | None = None,
    events: list[dict[str, Any]] | None = None,
    started_at: datetime | None = None,
    finished_at: datetime | None = None,
    commit: bool = True,
) -> Any | None:
    """Persist an AI prompt/response exchange into ai_generation_logs for /prompt-logs."""
    repo = (
        ai_repo
        if ai_repo is not None and callable(getattr(ai_repo, "create_log", None))
        else None
    )
    if repo is None and isinstance(db, Session):
        from app.repositories.ai_repo import SQLAlchemyAiRepository

        repo = SQLAlchemyAiRepository(db)
    if repo is None:
        return None

    if provider_result is not None:
        res_model = getattr(provider_result, "model_name", None)
        if isinstance(res_model, str) and res_model.strip():
            model_name = res_model.strip()
        if response_text is None:
            raw = getattr(provider_result, "raw_text", None)
            if isinstance(raw, str):
                response_text = raw
        if latency_ms is None:
            res_latency = getattr(provider_result, "latency_ms", None)
            if isinstance(res_latency, int | float):
                latency_ms = int(res_latency)
        if measured_input_tokens is None:
            measured_input_tokens = getattr(provider_result, "measured_input_tokens", None)
        if measured_output_tokens is None:
            measured_output_tokens = getattr(provider_result, "measured_output_tokens", None)
        if total_measured_tokens is None:
            total_measured_tokens = getattr(provider_result, "total_measured_tokens", None)

    total_tokens = total_measured_tokens
    if total_tokens is None and (
        measured_input_tokens is not None or measured_output_tokens is not None
    ):
        total_tokens = (measured_input_tokens or 0) + (measured_output_tokens or 0)
    usage_status = (
        "measured"
        if any(
            count is not None
            for count in (measured_input_tokens, measured_output_tokens, total_tokens)
        )
        else "unknown"
    )
    resolved_error_code = _resolve_error_code(exception, error_code)
    resolved_error_message = error_message
    if resolved_error_message is None and exception is not None:
        resolved_error_message = getattr(exception, "detail", None) or str(exception)
    safe_error = (
        redact_ai_log_text(resolved_error_message, api_key)[:500]
        if resolved_error_message
        else None
    )
    full_error_detail = format_ai_error_detail(
        exception,
        error_code=resolved_error_code,
        error_message=resolved_error_message,
        api_key=api_key,
    )
    started_iso = started_at.astimezone(UTC).isoformat() if started_at else None
    finished_iso = finished_at.astimezone(UTC).isoformat() if finished_at else None
    encrypted_exchange = (
        encrypt_prompt_exchange(
            encryption_key,
            system_instruction=system_instruction,
            user_prompt=user_prompt,
            response=response_text,
            error_detail=full_error_detail,
            events=events,
            started_at=started_iso,
            finished_at=finished_iso,
            api_key=api_key,
        )
        if any(
            value is not None
            for value in (
                system_instruction,
                user_prompt,
                response_text,
                full_error_detail,
                events,
                started_iso,
                finished_iso,
            )
        )
        else None
    )
    payload: dict[str, Any] = {
        "job_id": job_id,
        "ai_provider_id": ai_provider_id,
        "prompt_template_id": prompt_template_id,
        "website_id": website_id,
        "website_content_id": website_content_id,
        "task_type": (task_type or "ai_task")[:64],
        "model_name": (model_name or "unknown")[:120],
        "context_mode": (context_mode or "optimized")[:32],
        "cache_hit": bool(cache_hit),
        "cache_key_hash": cache_key_hash[:64] if cache_key_hash else None,
        "status": (status or "failed")[:32],
        "estimated_input_tokens": estimated_input_tokens,
        "measured_input_tokens": measured_input_tokens,
        "measured_output_tokens": measured_output_tokens,
        "total_measured_tokens": total_tokens,
        "token_usage_status": usage_status,
        "latency_ms": max(0, int(latency_ms)) if latency_ms is not None else None,
        "error_code": resolved_error_code,
        "error_message": safe_error,
        "encrypted_prompt_exchange": encrypted_exchange,
    }
    effective_commit = commit
    repo_db = getattr(repo, "db", None)
    if (
        effective_commit
        and isinstance(repo_db, Session)
        and (repo_db.new or repo_db.dirty or repo_db.deleted)
    ):
        effective_commit = False
    try:
        return repo.create_log(payload, commit=effective_commit)
    except TypeError:
        try:
            return repo.create_log(payload)
        except Exception as exc:
            logger.warning("Failed to record AI prompt log for task=%s: %s", task_type, exc)
            return None
    except Exception as exc:
        logger.warning("Failed to record AI prompt log for task=%s: %s", task_type, exc)
        return None


def build_prompt_log_events_fallback(
    *,
    row: Any,
    payload: dict[str, Any] | None,
    started_at: datetime | None,
    finished_at: datetime | None,
    is_processing: bool,
) -> list[dict[str, Any]]:
    """Synthesize a clean start-to-finish timeline for legacy or single-shot prompt logs."""
    events: list[dict[str, Any]] = []
    start_dt = started_at or ensure_utc(getattr(row, "created_at", None)) or utc_now()
    start_iso = start_dt.astimezone(UTC).isoformat()
    task_label = str(getattr(row, "task_type", "ai_task") or "ai_task").replace("_", " ")
    model_name = str(getattr(row, "model_name", "unknown") or "unknown")
    est_tokens = getattr(row, "estimated_input_tokens", None)
    token_hint = f" ({est_tokens:,} est. input tokens)" if isinstance(est_tokens, int) else ""

    events.append(
        {
            "timestamp": start_iso,
            "elapsed_ms": 0,
            "stage": "started",
            "level": "info",
            "message": f"Started {task_label} using {model_name}{token_hint}.",
        }
    )

    if getattr(row, "truncated_input", False):
        note = (
            getattr(row, "truncation_note", None)
            or "Input context was shortened before sending."
        )
        events.append(
            {
                "timestamp": start_iso,
                "elapsed_ms": 0,
                "stage": "preparing",
                "level": "warning",
                "message": str(note),
            }
        )

    if payload and (payload.get("system_instruction") or payload.get("user_prompt")):
        sys_len = len(str(payload.get("system_instruction") or ""))
        usr_len = len(str(payload.get("user_prompt") or ""))
        events.append(
            {
                "timestamp": start_iso,
                "elapsed_ms": 0,
                "stage": "request_sent",
                "level": "info",
                "message": f"Prompt prepared ({sys_len + usr_len:,} chars).",
                "detail": (
                    f"System instruction: {sys_len:,} chars | User prompt: {usr_len:,} chars"
                ),
            }
        )

    if getattr(row, "cache_hit", False):
        events.append(
            {
                "timestamp": (finished_at or start_dt).astimezone(UTC).isoformat(),
                "elapsed_ms": getattr(row, "latency_ms", 0) or 0,
                "stage": "cache_hit",
                "level": "success",
                "message": "Served response from AI response cache (no upstream AI request).",
            }
        )
        return events

    if is_processing:
        return events

    latency_ms = getattr(row, "latency_ms", None)
    end_dt = finished_at or (
        start_dt + timedelta(milliseconds=max(0, int(latency_ms)))
        if isinstance(latency_ms, int | float)
        else start_dt
    )
    end_iso = end_dt.astimezone(UTC).isoformat()
    elapsed_end = max(0, int(latency_ms)) if isinstance(latency_ms, int | float) else None

    if payload and payload.get("response"):
        resp_len = len(str(payload["response"]))
        events.append(
            {
                "timestamp": end_iso,
                "elapsed_ms": elapsed_end,
                "stage": "response_received",
                "level": "info",
                "message": f"Received response from {model_name} ({resp_len:,} chars).",
            }
        )

    status = str(getattr(row, "status", "unknown") or "unknown")
    if status == "succeeded":
        events.append(
            {
                "timestamp": end_iso,
                "elapsed_ms": elapsed_end,
                "stage": "completed",
                "level": "success",
                "message": "AI request completed successfully.",
            }
        )
    else:
        err_code = getattr(row, "error_code", None)
        err_msg = getattr(row, "error_message", None)
        summary = f"Finished with status '{status.replace('_', ' ')}'."
        if err_code:
            summary = f"{summary} ({err_code})"
        events.append(
            {
                "timestamp": end_iso,
                "elapsed_ms": elapsed_end,
                "stage": "failed",
                "level": "warning" if status in {"quota_blocked", "rate_limited"} else "error",
                "message": summary,
                "detail": redact_ai_log_text(str(err_msg)) if err_msg else None,
            }
        )
    return events


class AiPromptLogSession:
    """Tracks a single AI invocation from start (status='processing') to finish."""

    def __init__(
        self,
        *,
        encryption_key: str,
        task_type: str,
        model_name: str,
        ai_repo: Any | None = None,
        db: Any | None = None,
        ai_provider_id: int | None = None,
        website_id: int | None = None,
        website_content_id: int | None = None,
        job_id: int | None = None,
        prompt_template_id: int | None = None,
        context_mode: str = "optimized",
        cache_key_hash: str | None = None,
        system_instruction: str | None = None,
        user_prompt: str | None = None,
        estimated_input_tokens: int | None = None,
        truncated_input: bool = False,
        truncation_note: str | None = None,
        api_key: str = "",
        initial_message: str | None = None,
        initial_detail: str | None = None,
    ) -> None:
        self.encryption_key = encryption_key
        self.task_type = (task_type or "ai_task")[:64]
        self.model_name = (model_name or "unknown")[:120]
        self.ai_repo = ai_repo
        self.db = db
        self.ai_provider_id = ai_provider_id
        self.website_id = website_id
        self.website_content_id = website_content_id
        self.job_id = job_id
        self.prompt_template_id = prompt_template_id
        self.context_mode = (context_mode or "optimized")[:32]
        self.cache_key_hash = cache_key_hash[:64] if cache_key_hash else None
        self.system_instruction = system_instruction
        self.user_prompt = user_prompt
        self.estimated_input_tokens = estimated_input_tokens
        self.truncated_input = bool(truncated_input)
        self.truncation_note = truncation_note[:255] if truncation_note else None
        self.api_key = api_key

        self.started_at: datetime = utc_now()
        self._started_mono: float = time.monotonic()
        self.finished: bool = False
        self.log_id: int | None = None
        self._use_detached_session: bool = False
        self._bind: Any | None = None
        self.events: list[dict[str, Any]] = []

        self._append_event(
            "started",
            initial_message
            or f"Started {self.task_type.replace('_', ' ')} using {self.model_name}.",
            level="info",
            detail=initial_detail,
        )
        self._persist_start()

    def _elapsed_ms(self) -> int:
        return max(0, int((time.monotonic() - self._started_mono) * 1000))

    def _resolve_repo(self) -> Any | None:
        if self.ai_repo is not None and callable(getattr(self.ai_repo, "create_log", None)):
            return self.ai_repo
        if isinstance(self.db, Session):
            from app.repositories.ai_repo import SQLAlchemyAiRepository

            return SQLAlchemyAiRepository(self.db)
        return None

    def _append_event(
        self, stage: str, message: str, *, level: str = "info", detail: str | None = None
    ) -> None:
        if len(self.events) >= MAX_LOG_EVENTS:
            return
        safe_level = level if level in _VALID_EVENT_LEVELS else "info"
        item: dict[str, Any] = {
            "timestamp": utc_now().isoformat(),
            "elapsed_ms": self._elapsed_ms(),
            "stage": (stage or "step")[:48],
            "level": safe_level,
            "message": _sanitize_text(str(message), self.encryption_key, self.api_key)[
                :MAX_EVENT_MESSAGE
            ],
        }
        if detail is not None and str(detail).strip():
            item["detail"] = _sanitize_text(str(detail), self.encryption_key, self.api_key)[
                :MAX_EVENT_DETAIL
            ]
        self.events.append(item)

    def _build_encrypted_exchange(
        self,
        *,
        response_text: str | None = None,
        error_detail: str | None = None,
        finished_at: datetime | None = None,
    ) -> str | None:
        return encrypt_prompt_exchange(
            self.encryption_key,
            system_instruction=self.system_instruction,
            user_prompt=self.user_prompt,
            response=response_text,
            error_detail=error_detail,
            events=self.events,
            started_at=self.started_at.astimezone(UTC).isoformat(),
            finished_at=finished_at.astimezone(UTC).isoformat() if finished_at else None,
            api_key=self.api_key,
        )

    def _persist_start(self) -> None:
        repo = self._resolve_repo()
        if repo is None:
            return
        repo_db = getattr(repo, "db", None)
        payload: dict[str, Any] = {
            "job_id": self.job_id,
            "ai_provider_id": self.ai_provider_id,
            "prompt_template_id": self.prompt_template_id,
            "website_id": self.website_id,
            "website_content_id": self.website_content_id,
            "task_type": self.task_type,
            "model_name": self.model_name,
            "context_mode": self.context_mode,
            "cache_hit": False,
            "cache_key_hash": self.cache_key_hash,
            "status": "processing",
            "estimated_input_tokens": self.estimated_input_tokens,
            "token_usage_status": "unknown",
            "latency_ms": None,
            "truncated_input": self.truncated_input,
            "truncation_note": self.truncation_note,
            "error_code": None,
            "error_message": None,
            "encrypted_prompt_exchange": self._build_encrypted_exchange(),
        }

        # Use an independent short-lived DB session on SQLAlchemy so concurrent polling
        # immediately sees the 'processing' row without committing the caller's transaction.
        if isinstance(repo_db, Session):
            try:
                bind = repo_db.get_bind()
                from app.repositories.ai_repo import SQLAlchemyAiRepository

                with Session(bind=bind, expire_on_commit=False) as log_db:
                    row = SQLAlchemyAiRepository(log_db).create_log(payload, commit=True)
                    self.log_id = int(row.id)
                    self._use_detached_session = True
                    self._bind = bind
                return
            except IntegrityError:
                # Likely an uncommitted FK inside a unit test; defer persistence to finish().
                return
            except Exception as exc:
                logger.warning(
                    "Failed to create live processing prompt log for task=%s: %s",
                    self.task_type,
                    exc,
                )
                return

        # In-memory repository support (only insert upfront when update_log exists).
        if not callable(getattr(repo, "update_log", None)):
            return
        try:
            row = repo.create_log(payload, commit=True)
            row_id = getattr(row, "id", None)
            if isinstance(row_id, int):
                self.log_id = row_id
        except TypeError:
            try:
                row = repo.create_log(payload)
                row_id = getattr(row, "id", None)
                if isinstance(row_id, int):
                    self.log_id = row_id
            except Exception:
                return
        except Exception:
            return

    def _apply_update(self, updates: dict[str, Any]) -> bool:
        if self.log_id is None:
            return False
        if self._use_detached_session and self._bind is not None:
            try:
                from app.repositories.ai_repo import SQLAlchemyAiRepository

                with Session(bind=self._bind, expire_on_commit=False) as log_db:
                    SQLAlchemyAiRepository(log_db).update_log(
                        self.log_id, updates, commit=True
                    )
                return True
            except Exception as exc:
                logger.warning(
                    "Failed to update live prompt log #%s (task=%s): %s",
                    self.log_id,
                    self.task_type,
                    exc,
                )
                return False
        repo = self._resolve_repo()
        if repo is None or not callable(getattr(repo, "update_log", None)):
            return False
        try:
            repo.update_log(self.log_id, updates, commit=True)
            return True
        except TypeError:
            try:
                repo.update_log(self.log_id, updates)
                return True
            except Exception:
                return False
        except Exception:
            return False

    def step(
        self,
        stage: str,
        message: str,
        *,
        level: str = "info",
        detail: str | None = None,
        model_name: str | None = None,
        system_instruction: str | None = None,
        user_prompt: str | None = None,
        estimated_input_tokens: int | None = None,
        persist: bool = True,
    ) -> None:
        if self.finished:
            return
        if model_name:
            self.model_name = model_name[:120]
        if system_instruction is not None:
            self.system_instruction = system_instruction
        if user_prompt is not None:
            self.user_prompt = user_prompt
        if estimated_input_tokens is not None:
            self.estimated_input_tokens = estimated_input_tokens
        self._append_event(stage, message, level=level, detail=detail)
        if persist and self.log_id is not None:
            updates: dict[str, Any] = {
                "model_name": self.model_name,
                "encrypted_prompt_exchange": self._build_encrypted_exchange(),
            }
            if self.estimated_input_tokens is not None:
                updates["estimated_input_tokens"] = self.estimated_input_tokens
            self._apply_update(updates)

    def finish(
        self,
        *,
        status: str,
        model_name: str | None = None,
        response_text: str | None = None,
        provider_result: Any | None = None,
        latency_ms: int | None = None,
        measured_input_tokens: int | None = None,
        measured_output_tokens: int | None = None,
        total_measured_tokens: int | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        exception: Exception | None = None,
        cache_hit: bool = False,
        final_message: str | None = None,
        final_detail: str | None = None,
    ) -> Any | None:
        if self.finished:
            return None
        self.finished = True
        finished_at = utc_now()
        resolved_model = (model_name or self.model_name or "unknown")[:120]
        if provider_result is not None:
            res_model = getattr(provider_result, "model_name", None)
            if isinstance(res_model, str) and res_model.strip():
                resolved_model = res_model.strip()[:120]
            if response_text is None:
                raw = getattr(provider_result, "raw_text", None)
                if isinstance(raw, str):
                    response_text = raw
            if latency_ms is None:
                res_latency = getattr(provider_result, "latency_ms", None)
                if isinstance(res_latency, int | float):
                    latency_ms = int(res_latency)
            if measured_input_tokens is None:
                measured_input_tokens = getattr(provider_result, "measured_input_tokens", None)
            if measured_output_tokens is None:
                measured_output_tokens = getattr(provider_result, "measured_output_tokens", None)
            if total_measured_tokens is None:
                total_measured_tokens = getattr(provider_result, "total_measured_tokens", None)

        if latency_ms is None:
            latency_ms = self._elapsed_ms()
        total_tokens = total_measured_tokens
        if total_tokens is None and (
            measured_input_tokens is not None or measured_output_tokens is not None
        ):
            total_tokens = (measured_input_tokens or 0) + (measured_output_tokens or 0)
        usage_status = (
            "measured"
            if any(
                count is not None
                for count in (measured_input_tokens, measured_output_tokens, total_tokens)
            )
            else "unknown"
        )
        resolved_error_code = _resolve_error_code(exception, error_code)
        resolved_error_message = error_message
        if resolved_error_message is None and exception is not None:
            resolved_error_message = getattr(exception, "detail", None) or str(exception)
        safe_error = (
            redact_ai_log_text(resolved_error_message, self.api_key)[:500]
            if resolved_error_message
            else None
        )
        full_error_detail = format_ai_error_detail(
            exception,
            error_code=resolved_error_code,
            error_message=resolved_error_message,
            api_key=self.api_key,
        )

        if status == "succeeded":
            token_note = f" ({total_tokens:,} total tokens)" if total_tokens is not None else ""
            self._append_event(
                "completed",
                final_message
                or f"Completed successfully in {max(0, int(latency_ms)):,} ms{token_note}.",
                level="success",
                detail=final_detail,
            )
        else:
            default_fail = f"Finished with status '{status.replace('_', ' ')}'."
            if resolved_error_code:
                default_fail = f"{default_fail} ({resolved_error_code})"
            self._append_event(
                "failed",
                final_message or default_fail,
                level="warning" if status in {"quota_blocked", "rate_limited"} else "error",
                detail=final_detail or safe_error,
            )

        if self.log_id is not None:
            encrypted = self._build_encrypted_exchange(
                response_text=response_text,
                error_detail=full_error_detail,
                finished_at=finished_at,
            )
            updated = self._apply_update(
                {
                    "model_name": resolved_model,
                    "cache_hit": bool(cache_hit),
                    "status": (status or "failed")[:32],
                    "estimated_input_tokens": self.estimated_input_tokens,
                    "measured_input_tokens": measured_input_tokens,
                    "measured_output_tokens": measured_output_tokens,
                    "total_measured_tokens": total_tokens,
                    "token_usage_status": usage_status,
                    "latency_ms": max(0, int(latency_ms)),
                    "truncated_input": self.truncated_input,
                    "truncation_note": self.truncation_note,
                    "error_code": resolved_error_code,
                    "error_message": safe_error,
                    "encrypted_prompt_exchange": encrypted,
                }
            )
            if updated:
                return self.log_id

        return record_ai_prompt_log(
            ai_repo=self.ai_repo,
            db=self.db,
            encryption_key=self.encryption_key,
            task_type=self.task_type,
            model_name=resolved_model,
            status=status,
            ai_provider_id=self.ai_provider_id,
            website_id=self.website_id,
            website_content_id=self.website_content_id,
            job_id=self.job_id,
            prompt_template_id=self.prompt_template_id,
            context_mode=self.context_mode,
            cache_hit=cache_hit,
            cache_key_hash=self.cache_key_hash,
            system_instruction=self.system_instruction,
            user_prompt=self.user_prompt,
            response_text=response_text,
            api_key=self.api_key,
            latency_ms=latency_ms,
            estimated_input_tokens=self.estimated_input_tokens,
            measured_input_tokens=measured_input_tokens,
            measured_output_tokens=measured_output_tokens,
            total_measured_tokens=total_tokens,
            error_code=resolved_error_code,
            error_message=resolved_error_message,
            exception=exception,
            events=self.events,
            started_at=self.started_at,
            finished_at=finished_at,
        )

    def __enter__(self) -> AiPromptLogSession:
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, _exc_tb: Any) -> None:
        if not self.finished:
            if isinstance(exc_val, Exception):
                self.finish(status=classify_ai_log_status(exc_val), exception=exc_val)
            else:
                self.finish(
                    status="failed",
                    error_code="INTERRUPTED",
                    error_message="AI request ended before finishing.",
                )


def start_ai_prompt_log(**kwargs: Any) -> AiPromptLogSession:
    """Create and persist a live 'processing' AI prompt log session."""
    return AiPromptLogSession(**kwargs)
