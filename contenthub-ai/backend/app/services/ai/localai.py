from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from typing import Any

import httpx
from pydantic import BaseModel, Field, model_validator

from app.services.ai.exceptions import AiPermanentError, AiTransientError
from app.services.ai.provider import (
    ProviderGenerationResult,
    ProviderModelDescriptor,
    ProviderTestResult,
)
from app.services.ai.response_validator import GeneratedArticleOutput
from app.services.social_hashtags import clean_hashtags, email_aliases, strip_private_tags


class LocalAiTopicSuggestion(BaseModel):
    title: str = Field(default="", max_length=300)
    focus_keyphrase: str = Field(default="", max_length=160)
    secondary_keywords: list[str] = Field(default_factory=list, max_length=8)
    content_category: str | None = Field(default=None, max_length=120)
    caption: str = Field(default="", max_length=2000)
    angle: str = Field(default="", max_length=300)

    @model_validator(mode="before")
    @classmethod
    def _normalize(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        for key in ("title", "headline", "topic"):
            val = out.get(key)
            if isinstance(val, str) and val.strip():
                out["title"] = val.strip()[:300]
                break
        for key in ("focus_keyphrase", "focus_keyword", "primary_keyword", "keyword"):
            val = out.get(key)
            if isinstance(val, str) and val.strip():
                out["focus_keyphrase"] = val.strip()[:160]
                break
        if isinstance(out.get("secondary_keywords"), list):
            out["secondary_keywords"] = [
                str(item).strip()[:160]
                for item in out["secondary_keywords"]
                if str(item).strip()
            ][:8]
        for key in ("content_category", "category", "pillar"):
            val = out.get(key)
            if isinstance(val, str) and val.strip():
                out["content_category"] = val.strip()[:120]
                break
        for key in ("caption", "summary", "post", "description"):
            val = out.get(key)
            if isinstance(val, str) and val.strip():
                out["caption"] = val.strip()[:2000]
                break
        for key in ("angle", "brief"):
            val = out.get(key)
            if isinstance(val, str) and val.strip():
                out["angle"] = val.strip()[:300]
                break
        return out


class LocalAiTopicSuggestionList(BaseModel):
    topics: list[LocalAiTopicSuggestion] = Field(default_factory=list, max_length=30)

    @model_validator(mode="before")
    @classmethod
    def _coerce_items(cls, data: Any) -> Any:
        if isinstance(data, list):
            return {"topics": data}
        if isinstance(data, dict):
            for key in ("topics", "suggestions", "items", "posts", "ideas"):
                val = data.get(key)
                if isinstance(val, list):
                    return {"topics": val}
        return data


class LocalAiRandomTopicItem(BaseModel):
    title: str = Field(default="", max_length=240)
    caption: str = Field(default="", max_length=2000)
    angle: str = Field(default="", max_length=240)
    hashtags: list[str] = Field(default_factory=list, max_length=6)

    @model_validator(mode="before")
    @classmethod
    def _normalize(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        for key in ("title", "headline", "topic"):
            val = out.get(key)
            if isinstance(val, str) and val.strip():
                out["title"] = val.strip()[:240]
                break
        for key in ("caption", "summary", "post", "description", "content"):
            val = out.get(key)
            if isinstance(val, str) and val.strip():
                out["caption"] = val.strip()[:2000]
                break
        if isinstance(out.get("angle"), str):
            out["angle"] = out["angle"].strip()[:240]
        raw = out.get("hashtags")
        tags = [t for t in raw if isinstance(t, str)] if isinstance(raw, list) else []
        aliases = email_aliases(*tags, str(out.get("caption", "")), str(out.get("title", "")))
        out["hashtags"] = [t[:29] for t in clean_hashtags(tags, aliases=aliases)[:6]]
        for field in ("caption", "title"):
            if isinstance(out.get(field), str):
                out[field] = strip_private_tags(out[field], aliases)
        return out


class LocalAiRandomTopicList(BaseModel):
    topics: list[LocalAiRandomTopicItem] = Field(default_factory=list, max_length=30)

    @model_validator(mode="before")
    @classmethod
    def _coerce_items(cls, data: Any) -> Any:
        if isinstance(data, list):
            return {"topics": data}
        if isinstance(data, dict):
            for key in ("topics", "items", "posts", "ideas"):
                val = data.get(key)
                if isinstance(val, list):
                    return {"topics": val}
        return data


class LocalAiKeywordOutput(BaseModel):
    focus_keyphrase: str = Field(default="", max_length=120)
    secondary_keywords: list[str] = Field(default_factory=list, max_length=12)

    @model_validator(mode="before")
    @classmethod
    def _normalize_keys(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        normalized = dict(data)
        if "focus_keyphrase" not in normalized:
            for alt_key in ("primary_focus_keyphrase", "focus_keyword", "primary_keyphrase"):
                if normalized.get(alt_key):
                    normalized["focus_keyphrase"] = normalized[alt_key]
                    break
        if "secondary_keywords" not in normalized and isinstance(normalized.get("secondary"), list):
            normalized["secondary_keywords"] = normalized["secondary"]
        return normalized


class LocalAiKeywordResponseError(AiPermanentError):
    def __init__(self, result: ProviderGenerationResult) -> None:
        super().__init__(
            "LocalAI did not return valid keyword JSON.",
            code="LOCALAI_INVALID_RESPONSE",
            status_code=502,
        )
        self.result = result


def normalize_localai_base_url(base_url: str) -> str:
    value = (base_url or "").strip().rstrip("/")
    if not value:
        return "http://127.0.0.1:8081"
    if value.endswith("/v1"):
        return value[:-3].rstrip("/")
    return value


def _extract_localai_json_text(message: dict[str, Any]) -> str:
    """Extract JSON payload from LocalAI `content`, falling back to `reasoning` channels."""
    raw_text = str(message.get("content") or "").strip()
    if not raw_text:
        raw_text = str(message.get("reasoning") or message.get("reasoning_content") or "").strip()
    if not raw_text:
        return ""
    cleaned = re.sub(r"(?is)<think>.*?</think>", "", raw_text).strip()
    cleaned = re.sub(r"(?is)<think>.*$", "", cleaned).strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    cleaned = cleaned.strip()
    if cleaned and not cleaned.startswith(("{", "[")):
        obj_start, obj_end = cleaned.find("{"), cleaned.rfind("}")
        arr_start, arr_end = cleaned.find("["), cleaned.rfind("]")
        if obj_start != -1 and obj_end > obj_start:
            cleaned = cleaned[obj_start : obj_end + 1]
        elif arr_start != -1 and arr_end > arr_start:
            cleaned = cleaned[arr_start : arr_end + 1]
    return cleaned.strip()


def _extract_http_error_detail(response: httpx.Response) -> str:
    try:
        body = response.json()
        if isinstance(body, dict):
            err = body.get("error")
            if isinstance(err, dict):
                msg = err.get("message") or err.get("detail")
                if isinstance(msg, str) and msg.strip():
                    return " ".join(msg.split())[:400]
            elif isinstance(err, str) and err.strip():
                return " ".join(err.split())[:400]
            detail = body.get("detail") or body.get("message")
            if isinstance(detail, str) and detail.strip():
                return " ".join(detail.split())[:400]
    except ValueError:
        pass
    try:
        text = " ".join((response.text or "").split())
    except Exception:
        text = ""
    return text[:400] if text else ""


def _classify_localai_transport_error(
    exc: Exception, *, timeout_seconds: int, action: str = "LocalAI request"
) -> AiTransientError:
    if isinstance(exc, httpx.TimeoutException):
        return AiTransientError(
            f"{action} timed out after {timeout_seconds}s ({type(exc).__name__}: {exc}).",
            code="LOCALAI_TIMEOUT",
            status_code=503,
        )
    text = f"{type(exc).__name__}: {exc}"
    lower = text.lower()
    if any(
        needle in lower
        for needle in (
            "name or service not known",
            "nodename nor servname",
            "temporary failure in name resolution",
            "getaddrinfo",
            "dns",
        )
    ):
        return AiTransientError(
            f"Docker/DNS resolution failed while reaching LocalAI ({text}). "
            "Check that LOCALAI_BASE_URL uses http://localai:8080/v1 on the shared Docker network.",
            code="LOCALAI_DNS_ERROR",
            status_code=503,
        )
    if "connection refused" in lower or "errno 111" in lower or "errno 61" in lower:
        return AiTransientError(
            f"LocalAI connection refused ({text}). Verify the localai container is running.",
            code="LOCALAI_CONNECTION_REFUSED",
            status_code=503,
        )
    return AiTransientError(
        f"LocalAI is unreachable ({text}).",
        code="LOCALAI_UNAVAILABLE",
        status_code=503,
    )


def _classify_localai_http_error(
    exc: httpx.HTTPStatusError, *, action: str = "LocalAI request"
) -> AiPermanentError:
    status_code = exc.response.status_code
    detail = _extract_http_error_detail(exc.response)
    lower = detail.lower()
    suffix = f": {detail}" if detail else "."
    if status_code in {401, 403}:
        return AiPermanentError(
            f"LocalAI rejected the API key (HTTP {status_code}){suffix}",
            code="LOCALAI_INVALID_API_KEY",
            status_code=status_code,
        )
    if (
        status_code == 404
        or "model not found" in lower
        or "file doesn't exist" in lower
        or "no such file or directory" in lower
    ):
        return AiPermanentError(
            f"Requested LocalAI model is not installed (HTTP {status_code}){suffix}",
            code="LOCALAI_MODEL_NOT_INSTALLED",
            status_code=502,
        )
    if any(
        needle in lower
        for needle in (
            "context length",
            "context size",
            "exceeds context",
            "exceeds the context",
            "maximum context",
            "n_ctx",
        )
    ):
        return AiPermanentError(
            f"LocalAI context limit exceeded (HTTP {status_code}){suffix}",
            code="LOCALAI_CONTEXT_LIMIT_EXCEEDED",
            status_code=502,
        )
    if status_code >= 500 and any(
        needle in lower
        for needle in ("failed to load model", "could not load model", "rpc error", "backend")
    ):
        return AiPermanentError(
            f"LocalAI failed to load the model (HTTP {status_code}){suffix}",
            code="LOCALAI_MODEL_LOAD_FAILED",
            status_code=502,
        )
    return AiPermanentError(
        f"{action} failed with HTTP {status_code}{suffix}",
        code="LOCALAI_HTTP_ERROR",
        status_code=status_code if action == "LocalAI model discovery" else 502,
    )


def _read_chat_stream(response: httpx.Response, *, deadline: float) -> httpx.Response:
    """Reassemble one LocalAI completion without accepting a broken stream as a result."""
    fragments: dict[str, list[str]] = {"content": [], "reasoning": [], "reasoning_content": []}
    usage: dict[str, Any] = {}
    model = ""
    finished = False
    for line in response.iter_lines():
        if time.monotonic() > deadline:
            raise AiTransientError(
                "LocalAI exceeded the overall generation time limit.", code="LOCALAI_TIMEOUT"
            )
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            finished = True
            break
        if not data:
            continue
        chunk = json.loads(data)
        if chunk.get("error"):
            raise AiTransientError(
                "LocalAI reported an error while generating the response.",
                code="LOCALAI_STREAM_ERROR",
            )
        if chunk.get("model"):
            model = chunk["model"]
        if isinstance(chunk.get("usage"), dict):
            usage.update(chunk["usage"])
        if not chunk.get("choices"):
            continue
        choice = chunk["choices"][0]
        delta = choice.get("delta") or choice.get("message") or {}
        for field, parts in fragments.items():
            if delta.get(field):
                parts.append(delta[field])
        if choice.get("finish_reason"):
            finished = True
    if not finished or not any("".join(parts).strip() for parts in fragments.values()):
        raise AiTransientError(
            "LocalAI closed the stream before completing the response.",
            code="LOCALAI_STREAM_INTERRUPTED",
        )
    message = {field: "".join(parts) for field, parts in fragments.items()}
    return httpx.Response(
        response.status_code,
        request=response.request,
        json={"model": model, "choices": [{"message": message}], "usage": usage},
    )


class LocalAiProvider:
    """OpenAI-compatible HTTPX client restricted to LocalAI keyword and topic assistance."""

    def __init__(self) -> None:
        self.last_result: ProviderGenerationResult | None = None
        self.last_error: Exception | None = None

    def _request(self, base_url: str, method: str, path: str, **kwargs: Any) -> httpx.Response:
        root = normalize_localai_base_url(base_url)
        url = f"{root}/v1{path}"
        timeout = kwargs.pop("timeout_seconds", 60)
        # Preserve the short LocalAI connection check while allowing remote OpenRouter TLS.
        openrouter = "openrouter.ai" in root.lower()
        client_timeout = (
            timeout
            if isinstance(timeout, httpx.Timeout)
            else httpx.Timeout(timeout, connect=min(float(timeout), 10.0 if openrouter else 3.0))
        )
        headers = dict(kwargs.get("headers") or {})
        if openrouter:
            headers.setdefault("X-Title", "ContentHub AI")
            kwargs["headers"] = headers
        with httpx.Client(
            timeout=client_timeout, follow_redirects=False, trust_env=False
        ) as client:
            payload = kwargs.get("json") or {}
            if method == "POST" and path == "/chat/completions" and not payload.get("tools"):
                # Read timeouts measure silence between chunks. Allow active CPU generation
                # to continue, with a separate bound against indefinitely streaming peers.
                deadline = time.monotonic() + 3 * (client_timeout.read or 60)
                streamed = {**payload, "stream": True, "stream_options": {"include_usage": True}}
                with client.stream(method, url, **{**kwargs, "json": streamed}) as response:
                    if response.is_success and "text/event-stream" in response.headers.get(
                        "content-type", ""
                    ):
                        return _read_chat_stream(response, deadline=deadline)
                    response.read()
                    # Some compatible servers ignore streaming or reject these options.
                    if response.status_code not in {400, 422, 501} or (
                        response.status_code != 501
                        and "stream" not in _extract_http_error_detail(response).lower()
                    ):
                        response.raise_for_status()
                        return response
            response = client.request(method, url, **kwargs)
            response.raise_for_status()
            return response

    def list_models(
        self, *, base_url: str, api_key: str = "", timeout_seconds: int = 45
    ) -> list[ProviderModelDescriptor]:
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        try:
            response = self._request(
                base_url, "GET", "/models", headers=headers, timeout_seconds=timeout_seconds
            )
            payload = response.json()
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise _classify_localai_transport_error(
                exc, timeout_seconds=timeout_seconds, action="LocalAI model discovery"
            ) from exc
        except httpx.HTTPStatusError as exc:
            raise _classify_localai_http_error(exc, action="LocalAI model discovery") from exc

        models: list[ProviderModelDescriptor] = []
        for item in payload.get("data", []) if isinstance(payload, dict) else []:
            if not isinstance(item, dict):
                continue
            name = str(item.get("id") or "").strip()
            if name:
                models.append(
                    ProviderModelDescriptor(
                        name=name,
                        display_name=name,
                        description=item.get("object"),
                        is_flash_recommended=True,
                    )
                )
        return models

    def check_health(
        self, *, base_url: str, api_key: str = "", timeout_seconds: int = 10
    ) -> dict[str, Any]:
        """Check LocalAI readiness via /readyz and authenticated model listing via /v1/models."""
        root = normalize_localai_base_url(base_url)
        started = time.monotonic()
        ready = False
        readyz_error: str | None = None
        readyz_code: str | None = None
        try:
            with httpx.Client(
                timeout=httpx.Timeout(timeout_seconds, connect=min(float(timeout_seconds), 3.0)),
                follow_redirects=False,
                trust_env=False,
            ) as client:
                resp = client.get(f"{root}/readyz")
                ready = 200 <= resp.status_code < 300
                if not ready:
                    readyz_error = f"LocalAI /readyz returned HTTP {resp.status_code}."
                    readyz_code = "LOCALAI_NOT_READY"
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            mapped = _classify_localai_transport_error(
                exc, timeout_seconds=timeout_seconds, action="LocalAI health check"
            )
            return {
                "reachable": False,
                "ready": False,
                "authenticated": False,
                "base_url": f"{root}/v1",
                "latency_ms": int((time.monotonic() - started) * 1000),
                "models": [],
                "error_code": mapped.code,
                "error_detail": mapped.detail,
            }

        try:
            models = self.list_models(
                base_url=base_url, api_key=api_key, timeout_seconds=timeout_seconds
            )
            return {
                "reachable": True,
                "ready": ready,
                "authenticated": True,
                "base_url": f"{root}/v1",
                "latency_ms": int((time.monotonic() - started) * 1000),
                "models": [m.name for m in models],
                "error_code": readyz_code,
                "error_detail": readyz_error,
            }
        except (AiPermanentError, AiTransientError) as exc:
            return {
                "reachable": True,
                "ready": ready,
                "authenticated": exc.code != "LOCALAI_INVALID_API_KEY",
                "base_url": f"{root}/v1",
                "latency_ms": int((time.monotonic() - started) * 1000),
                "models": [],
                "error_code": exc.code,
                "error_detail": exc.detail,
            }

    def test_connection(
        self,
        *,
        base_url: str,
        api_key: str,
        selected_model: str,
        timeout_seconds: int = 45,
        verify_generation: bool = False,
    ) -> ProviderTestResult:
        started = time.monotonic()
        try:
            models = self.list_models(
                base_url=base_url, api_key=api_key, timeout_seconds=min(15, timeout_seconds)
            )
        except Exception as exc:
            return ProviderTestResult(
                connected=False,
                selected_model=selected_model,
                model_available=False,
                latency_ms=int((time.monotonic() - started) * 1000),
                error_detail=str(exc)[:500],
            )
        names = {model.name for model in models}
        available = selected_model in names
        if not available:
            return ProviderTestResult(
                connected=True,
                selected_model=selected_model,
                model_available=False,
                latency_ms=int((time.monotonic() - started) * 1000),
                discovered_models=models,
                error_detail=(
                    f"Model '{selected_model}' is not installed in LocalAI. "
                    f"Available: {', '.join(sorted(names)[:10]) or 'none'}."
                ),
            )
        probe_result: ProviderGenerationResult | None = None
        if verify_generation:
            try:
                raw, probe_result = self._chat_json_with_result(
                    base_url=base_url,
                    api_key=api_key,
                    model_name=selected_model,
                    system_instruction="Return only valid JSON.",
                    user_prompt='Return {"status":"ok"}',
                    temperature=0.0,
                    max_output_tokens=64,
                    timeout_seconds=timeout_seconds,
                    enable_thinking=False,
                )
                json.loads(raw)
            except Exception as exc:
                return ProviderTestResult(
                    connected=False,
                    selected_model=selected_model,
                    model_available=True,
                    latency_ms=int((time.monotonic() - started) * 1000),
                    discovered_models=models,
                    error_detail=str(exc)[:500],
                    generation_result=probe_result,
                )
        return ProviderTestResult(
            connected=True,
            selected_model=selected_model,
            model_available=True,
            latency_ms=int((time.monotonic() - started) * 1000),
            discovered_models=models,
            error_detail=None,
            generation_probe_tokens=(
                probe_result.total_measured_tokens if probe_result else None
            ),
            generation_result=probe_result,
        )

    def select_keywords(
        self,
        *,
        base_url: str,
        api_key: str,
        model_name: str,
        system_instruction: str,
        user_prompt: str,
        temperature: float = 0.1,
        max_output_tokens: int = 512,
        timeout_seconds: int = 60,
        max_retries: int = 1,
        json_schema: dict[str, Any] | None = None,
    ) -> tuple[LocalAiKeywordOutput, ProviderGenerationResult]:
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        response_format: dict[str, Any] = (
            {
                "type": "json_schema",
                "json_schema": {
                    "name": "keyword_selection",
                    "strict": True,
                    "schema": json_schema,
                },
            }
            if json_schema is not None
            else {"type": "json_object"}
        )
        base_payload: dict[str, Any] = {
            "model": model_name,
            "messages": [
                {"role": "system", "content": system_instruction},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": temperature,
            "max_tokens": max_output_tokens,
        }
        payload: dict[str, Any] = {
            **base_payload,
            "response_format": response_format,
            "chat_template_kwargs": {"enable_thinking": False},
        }
        fallback_payload: dict[str, Any] = {
            **base_payload,
            "response_format": {"type": "json_object"},
        }
        last_error: Exception | None = None
        for _attempt in range(max_retries + 1):
            started = time.monotonic()
            try:
                try:
                    response = self._request(
                        base_url,
                        "POST",
                        "/chat/completions",
                        headers=headers,
                        json=payload,
                        timeout_seconds=timeout_seconds,
                    )
                except httpx.HTTPStatusError as exc:
                    if exc.response.status_code not in {400, 422}:
                        raise
                    response = self._request(
                        base_url,
                        "POST",
                        "/chat/completions",
                        headers=headers,
                        json=fallback_payload,
                        timeout_seconds=timeout_seconds,
                    )
                data = response.json()
                message = data["choices"][0]["message"]
                content_raw = str(message.get("content") or "").strip()
                answer = _extract_localai_json_text({"content": content_raw})
                answer = re.sub(r"(?is)<think>.*$", "", answer).strip()
                usage = data.get("usage")
                usage = usage if isinstance(usage, dict) else {}
                input_tokens, output_tokens, total_tokens = (
                    value if type(value) is int and 0 <= value <= 2_147_483_647 else None
                    for value in (usage.get(key) for key in (
                        "prompt_tokens", "completion_tokens", "total_tokens"
                    ))
                )
                raw_model = data.get("model")
                used_model = raw_model.strip() if isinstance(raw_model, str) else ""
                try:
                    parsed = LocalAiKeywordOutput.model_validate_json(
                        _extract_localai_json_text(message)
                    )
                except ValueError:
                    parsed = None
                fallback_reasoning = (
                    str(
                        message.get("reasoning") or message.get("reasoning_content") or ""
                    ).strip()[:4000]
                    if not content_raw and parsed is None
                    else ""
                )
                raw_text = (
                    answer
                    or content_raw
                    or (parsed.model_dump_json() if parsed else "")
                    or fallback_reasoning
                )
                result = ProviderGenerationResult(
                    raw_text=raw_text,
                    model_name=(used_model or model_name)[:120],
                    latency_ms=int((time.monotonic() - started) * 1000),
                    measured_input_tokens=input_tokens,
                    measured_output_tokens=output_tokens,
                    total_measured_tokens=total_tokens,
                    raw_usage_available=any(
                        count is not None for count in (input_tokens, output_tokens, total_tokens)
                    ),
                )
                if parsed is None:
                    raise LocalAiKeywordResponseError(result)
                return parsed, result
            except httpx.ReadTimeout as exc:
                # The backend may still be processing the prompt. Avoid an immediate replay.
                raise _classify_localai_transport_error(
                    exc, timeout_seconds=timeout_seconds, action="LocalAI keyword request"
                ) from exc
            except httpx.TimeoutException as exc:
                last_error = exc
            except httpx.TransportError as exc:
                last_error = exc
            except httpx.HTTPStatusError as exc:
                detail = _extract_http_error_detail(exc.response)
                suffix = f": {detail}" if detail else "."
                raise AiPermanentError(
                    f"LocalAI keyword request failed with HTTP {exc.response.status_code}{suffix}",
                    code="LOCALAI_HTTP_ERROR",
                    status_code=502,
                ) from exc
            except (AttributeError, IndexError, KeyError, TypeError, ValueError) as exc:
                raise AiPermanentError(
                    f"LocalAI returned an invalid keyword response envelope "
                    f"({type(exc).__name__}: {exc}).",
                    code="LOCALAI_INVALID_RESPONSE",
                    status_code=502,
                ) from exc
        reason = f" ({type(last_error).__name__}: {last_error})" if last_error else ""
        raise AiTransientError(
            f"LocalAI keyword request failed after retries{reason}.",
            code="LOCALAI_UNAVAILABLE",
            status_code=503,
        ) from last_error

    def _chat_json_with_result(
        self,
        *,
        base_url: str,
        api_key: str,
        model_name: str,
        system_instruction: str,
        user_prompt: str,
        temperature: float = 0.4,
        max_output_tokens: int = 1024,
        timeout_seconds: int = 30,
        json_schema: dict[str, Any] | None = None,
        schema_name: str = "structured_response",
        enable_thinking: bool | None = False,
    ) -> tuple[str, ProviderGenerationResult]:
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        base_payload: dict[str, Any] = {
            "model": model_name,
            "messages": [
                {"role": "system", "content": system_instruction},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": temperature,
            "max_tokens": max_output_tokens,
        }
        payload: dict[str, Any] = (
            {
                **base_payload,
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {
                        "name": schema_name,
                        "strict": True,
                        "schema": json_schema,
                    },
                },
            }
            if json_schema is not None
            else {**base_payload, "response_format": {"type": "json_object"}}
        )
        fallback_payload: dict[str, Any] = {
            **base_payload,
            "response_format": {"type": "json_object"},
        }
        if enable_thinking is not None and "openrouter.ai" not in base_url.lower():
            payload["chat_template_kwargs"] = {"enable_thinking": enable_thinking}
        started = time.monotonic()
        try:
            try:
                response = self._request(
                    base_url,
                    "POST",
                    "/chat/completions",
                    headers=headers,
                    json=payload,
                    timeout_seconds=timeout_seconds,
                )
            except httpx.HTTPStatusError as exc:
                if (
                    (json_schema is None and enable_thinking is None)
                    or exc.response.status_code not in {400, 422}
                ):
                    raise
                response = self._request(
                    base_url,
                    "POST",
                    "/chat/completions",
                    headers=headers,
                    json=fallback_payload,
                    timeout_seconds=timeout_seconds,
                )
            data = response.json()
            message = data["choices"][0]["message"]
            raw_json = _extract_localai_json_text(message)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise _classify_localai_transport_error(
                exc, timeout_seconds=timeout_seconds, action="LocalAI request"
            ) from exc
        except httpx.HTTPStatusError as exc:
            raise _classify_localai_http_error(exc, action="LocalAI request") from exc
        except (AttributeError, IndexError, KeyError, TypeError, ValueError) as exc:
            raise AiPermanentError(
                f"LocalAI returned an invalid response envelope ({type(exc).__name__}: {exc}).",
                code="LOCALAI_INVALID_RESPONSE",
                status_code=502,
            ) from exc
        usage = data.get("usage")
        usage = usage if isinstance(usage, dict) else {}
        input_tokens, output_tokens, total_tokens = (
            value if type(value) is int and 0 <= value <= 2_147_483_647 else None
            for value in (
                usage.get(key) for key in ("prompt_tokens", "completion_tokens", "total_tokens")
            )
        )
        raw_model = data.get("model")
        used_model = raw_model.strip() if isinstance(raw_model, str) else ""
        return raw_json, ProviderGenerationResult(
            raw_text=raw_json,
            model_name=(used_model or model_name)[:120],
            latency_ms=int((time.monotonic() - started) * 1000),
            measured_input_tokens=input_tokens,
            measured_output_tokens=output_tokens,
            total_measured_tokens=total_tokens,
            raw_usage_available=any(
                count is not None for count in (input_tokens, output_tokens, total_tokens)
            ),
        )

    def chat_with_web_fetch_tools(
        self,
        *,
        base_url: str,
        api_key: str,
        model_name: str,
        system_instruction: str,
        user_prompt: str,
        tool_executor: Callable[[str], str],
        expect_json: bool = False,
        allow_json_array: bool = False,
        temperature: float = 0.1,
        max_output_tokens: int = 1536,
        timeout_seconds: int = 60,
        max_tool_calls: int = 2,
    ) -> tuple[str, ProviderGenerationResult, int]:
        """Run bounded OpenAI-compatible web_fetch tool calling with safe non-tool fallback."""
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        tools = [
            {
                "type": "function",
                "function": {
                    "name": "web_fetch",
                    "description": (
                        "Fetch and extract clean text/Markdown from a public HTTP/HTTPS URL."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "url": {
                                "type": "string",
                                "description": "The public HTTP or HTTPS URL to fetch.",
                            }
                        },
                        "required": ["url"],
                    },
                },
            }
        ]
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_instruction},
            {"role": "user", "content": user_prompt},
        ]
        started = time.monotonic()
        deadline = started + max(10, timeout_seconds)
        tool_calls_used = 0
        total_in: int | None = None
        total_out: int | None = None
        used_model = model_name
        tools_supported = True

        for _round in range(max_tool_calls + 1):
            remaining = max(5, int(deadline - time.monotonic()))
            payload: dict[str, Any] = {
                "model": model_name,
                "messages": messages,
                "temperature": temperature,
                "max_tokens": max_output_tokens,
                "chat_template_kwargs": {"enable_thinking": False},
            }
            if (
                expect_json
                and not allow_json_array
                and (not tools_supported or tool_calls_used >= max_tool_calls)
            ):
                payload["response_format"] = {"type": "json_object"}
            if tools_supported and tool_calls_used < max_tool_calls:
                payload["tools"] = tools
                payload["tool_choice"] = "auto"

            try:
                try:
                    response = self._request(
                        base_url,
                        "POST",
                        "/chat/completions",
                        headers=headers,
                        json=payload,
                        timeout_seconds=remaining,
                    )
                except httpx.HTTPStatusError as exc:
                    if tools_supported and exc.response.status_code in {400, 422, 501}:
                        tools_supported = False
                        payload.pop("tools", None)
                        payload.pop("tool_choice", None)
                        payload.pop("chat_template_kwargs", None)
                        if expect_json and not allow_json_array:
                            payload["response_format"] = {"type": "json_object"}
                        response = self._request(
                            base_url,
                            "POST",
                            "/chat/completions",
                            headers=headers,
                            json=payload,
                            timeout_seconds=remaining,
                        )
                    else:
                        raise
                data = response.json()
                message = data["choices"][0]["message"]
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                raise _classify_localai_transport_error(
                    exc, timeout_seconds=timeout_seconds, action="LocalAI web_fetch analysis"
                ) from exc
            except httpx.HTTPStatusError as exc:
                raise _classify_localai_http_error(
                    exc, action="LocalAI web_fetch analysis"
                ) from exc
            except (AttributeError, IndexError, KeyError, TypeError, ValueError) as exc:
                raise AiPermanentError(
                    f"LocalAI returned an invalid response envelope ({type(exc).__name__}: {exc}).",
                    code="LOCALAI_INVALID_RESPONSE",
                    status_code=502,
                ) from exc

            usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
            if type(usage.get("prompt_tokens")) is int:
                total_in = (total_in or 0) + usage["prompt_tokens"]
            if type(usage.get("completion_tokens")) is int:
                total_out = (total_out or 0) + usage["completion_tokens"]
            raw_model = data.get("model")
            if isinstance(raw_model, str) and raw_model.strip():
                used_model = raw_model.strip()

            raw_calls = message.get("tool_calls")
            if (
                isinstance(raw_calls, list)
                and raw_calls
                and tool_calls_used < max_tool_calls
                and time.monotonic() < deadline
            ):
                messages.append(
                    {
                        "role": "assistant",
                        "content": message.get("content") or "",
                        "tool_calls": raw_calls,
                    }
                )
                for call in raw_calls:
                    if tool_calls_used >= max_tool_calls:
                        break
                    fn = call.get("function") if isinstance(call, dict) else None
                    name = str((fn or {}).get("name") or "").strip()
                    call_id = str(call.get("id") or f"call_{tool_calls_used + 1}")
                    if name != "web_fetch":
                        tool_out = json.dumps({"error": f"Unsupported tool '{name}'."})
                    else:
                        raw_args = (fn or {}).get("arguments")
                        try:
                            args = (
                                json.loads(raw_args)
                                if isinstance(raw_args, str)
                                else (raw_args if isinstance(raw_args, dict) else {})
                            )
                            url_arg = str(args.get("url") or "").strip()
                            if not url_arg:
                                tool_out = json.dumps({"error": "Missing required 'url' argument."})
                            else:
                                tool_out = tool_executor(url_arg)
                        except Exception as exc:
                            tool_out = json.dumps({"error": str(exc)[:400]})
                    tool_calls_used += 1
                    messages.append(
                        {"role": "tool", "tool_call_id": call_id, "content": tool_out}
                    )
                continue

            raw_text = (
                _extract_localai_json_text(message)
                if expect_json
                else re.sub(
                    r"(?is)<think>.*?</think>", "", str(message.get("content") or "")
                ).strip()
            )
            total_tokens = (
                (total_in or 0) + (total_out or 0)
                if (total_in is not None or total_out is not None)
                else None
            )
            return (
                raw_text,
                ProviderGenerationResult(
                    raw_text=raw_text,
                    model_name=used_model[:120],
                    latency_ms=int((time.monotonic() - started) * 1000),
                    measured_input_tokens=total_in,
                    measured_output_tokens=total_out,
                    total_measured_tokens=total_tokens,
                    raw_usage_available=total_tokens is not None,
                ),
                tool_calls_used,
            )

        raise AiTransientError(
            "LocalAI exceeded maximum web_fetch tool call iterations.",
            code="LOCALAI_TOOL_LIMIT",
            status_code=502,
        )

    def _chat_json(
        self,
        *,
        base_url: str,
        api_key: str,
        model_name: str,
        system_instruction: str,
        user_prompt: str,
        temperature: float = 0.4,
        max_output_tokens: int = 1024,
        timeout_seconds: int = 30,
        json_schema: dict[str, Any] | None = None,
        schema_name: str = "structured_response",
        enable_thinking: bool | None = False,
    ) -> str:
        raw, _ = self._chat_json_with_result(
            base_url=base_url,
            api_key=api_key,
            model_name=model_name,
            system_instruction=system_instruction,
            user_prompt=user_prompt,
            temperature=temperature,
            max_output_tokens=max_output_tokens,
            timeout_seconds=timeout_seconds,
            json_schema=json_schema,
            schema_name=schema_name,
            enable_thinking=enable_thinking,
        )
        return raw

    def evaluate_blog_context(
        self,
        *,
        base_url: str,
        api_key: str,
        model_name: str,
        system_instruction: str,
        user_prompt: str,
        temperature: float = 0.0,
        max_output_tokens: int = 1536,
        timeout_seconds: int = 45,
        enable_thinking: bool = False,
        json_schema: dict[str, Any] | None = None,
    ) -> ProviderGenerationResult:
        """Request structured, local-only Blog Planner analysis."""
        _, result = self._chat_json_with_result(
            base_url=base_url,
            api_key=api_key,
            model_name=model_name,
            system_instruction=system_instruction,
            user_prompt=user_prompt,
            temperature=temperature,
            max_output_tokens=max_output_tokens,
            timeout_seconds=timeout_seconds,
            enable_thinking=enable_thinking,
            json_schema=json_schema,
        )
        return result

    def generate_article(
        self,
        *,
        base_url: str,
        api_key: str,
        model_name: str,
        system_instruction: str,
        user_prompt: str,
        temperature: float = 0.5,
        max_output_tokens: int = 3072,
        timeout_seconds: int = 120,
    ) -> ProviderGenerationResult:
        """Generate structured SEO/Telegraph article JSON via a LocalAI chat model."""
        raw, result = self._chat_json_with_result(
            base_url=base_url,
            api_key=api_key,
            model_name=model_name,
            system_instruction=system_instruction,
            user_prompt=user_prompt,
            temperature=temperature,
            max_output_tokens=max(2048, min(max_output_tokens, 4096)),
            timeout_seconds=timeout_seconds,
            enable_thinking=False,
        )
        if not raw:
            raise AiPermanentError(
                "LocalAI returned an empty article response.",
                code="AI_RESPONSE_VALIDATION_ERROR",
                status_code=502,
            )
        parsed = GeneratedArticleOutput.model_validate_json(raw)
        return ProviderGenerationResult(
            raw_text=parsed.model_dump_json(),
            model_name=result.model_name,
            latency_ms=result.latency_ms,
            measured_input_tokens=result.measured_input_tokens,
            measured_output_tokens=result.measured_output_tokens,
            total_measured_tokens=result.total_measured_tokens,
            raw_usage_available=result.raw_usage_available,
        )

    def generate_topics(
        self,
        *,
        base_url: str,
        api_key: str,
        model_name: str,
        system_instruction: str,
        user_prompt: str,
        temperature: float = 0.65,
        max_output_tokens: int = 1500,
        timeout_seconds: int = 45,
        json_schema: dict[str, Any] | None = None,
    ) -> list[LocalAiTopicSuggestion]:
        """Request structured editorial/social topic ideas from LocalAI cleanly."""
        self.last_result = None
        self.last_error = None
        try:
            raw, result = self._chat_json_with_result(
                base_url=base_url,
                api_key=api_key,
                model_name=model_name,
                system_instruction=system_instruction,
                user_prompt=user_prompt,
                temperature=temperature,
                max_output_tokens=max_output_tokens,
                timeout_seconds=timeout_seconds,
                json_schema=json_schema,
                schema_name="topic_suggestions",
            )
            self.last_result = result
            if not raw:
                return []
            parsed = LocalAiTopicSuggestionList.model_validate_json(raw)
            return [item for item in parsed.topics if item.title or item.caption]
        except Exception as exc:
            self.last_error = exc
            return []

    def generate_random_topics(
        self,
        *,
        base_url: str,
        api_key: str,
        model_name: str,
        system_instruction: str,
        user_prompt: str,
        temperature: float = 0.7,
        max_output_tokens: int = 1500,
        timeout_seconds: int = 45,
        json_schema: dict[str, Any] | None = None,
    ) -> list[LocalAiRandomTopicItem]:
        """Request non-backlink topic ideas from LocalAI; returns empty list if unreachable."""
        self.last_result = None
        self.last_error = None
        try:
            raw, result = self._chat_json_with_result(
                base_url=base_url,
                api_key=api_key,
                model_name=model_name,
                system_instruction=system_instruction,
                user_prompt=user_prompt,
                temperature=temperature,
                max_output_tokens=max_output_tokens,
                timeout_seconds=timeout_seconds,
                json_schema=json_schema,
                schema_name="random_social_posts",
            )
            self.last_result = result
            if not raw:
                return []
            parsed = LocalAiRandomTopicList.model_validate_json(raw)
            return [item for item in parsed.topics if item.title or item.caption]
        except Exception as exc:
            self.last_error = exc
            return []
