from __future__ import annotations

import re
import time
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
        raw_tags = out.get("hashtags")
        if isinstance(raw_tags, list):
            clean_tags: list[str] = []
            for raw in raw_tags:
                token = re.sub(r"[^a-zA-Z0-9_]", "", str(raw or "").lstrip("#"))[:28]
                if token:
                    clean_tags.append(f"#{token}")
            out["hashtags"] = list(dict.fromkeys(clean_tags))[:6]
        else:
            out["hashtags"] = []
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


class LocalAiProvider:
    """OpenAI-compatible HTTPX client restricted to LocalAI keyword and topic assistance."""

    def _request(self, base_url: str, method: str, path: str, **kwargs: Any) -> httpx.Response:
        root = normalize_localai_base_url(base_url)
        url = f"{root}/v1{path}"
        timeout = kwargs.pop("timeout_seconds", 60)
        client_timeout = (
            timeout
            if isinstance(timeout, httpx.Timeout)
            else httpx.Timeout(timeout, connect=min(float(timeout), 3.0))
        )
        with httpx.Client(timeout=client_timeout, follow_redirects=False) as client:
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
            raise AiTransientError(
                "LocalAI is unavailable or the request timed out.",
                code="LOCALAI_UNAVAILABLE",
                status_code=503,
            ) from exc
        except httpx.HTTPStatusError as exc:
            raise AiPermanentError(
                f"LocalAI model discovery failed with HTTP {exc.response.status_code}.",
                code="LOCALAI_HTTP_ERROR",
                status_code=exc.response.status_code,
            ) from exc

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
                base_url=base_url, api_key=api_key, timeout_seconds=timeout_seconds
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
        probe_err = None if available else "Selected model is not in the installed model list."
        return ProviderTestResult(
            connected=True,
            selected_model=selected_model,
            model_available=available,
            latency_ms=int((time.monotonic() - started) * 1000),
            discovered_models=models,
            error_detail=probe_err,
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
            "chat_template_kwargs": {"enable_thinking": True},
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
            except httpx.TimeoutException as exc:
                last_error = exc
            except httpx.TransportError as exc:
                last_error = exc
            except httpx.HTTPStatusError as exc:
                raise AiPermanentError(
                    f"LocalAI keyword request failed with HTTP {exc.response.status_code}.",
                    code="LOCALAI_HTTP_ERROR",
                    status_code=502,
                ) from exc
            except (AttributeError, IndexError, KeyError, TypeError, ValueError) as exc:
                raise AiPermanentError(
                    "LocalAI returned an invalid keyword response envelope.",
                    code="LOCALAI_INVALID_RESPONSE",
                    status_code=502,
                ) from exc
        raise AiTransientError(
            "LocalAI keyword request failed after retries.",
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
        enable_thinking: bool | None = None,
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
                "chat_template_kwargs": {"enable_thinking": True},
            }
            if json_schema is not None
            else {**base_payload, "response_format": {"type": "json_object"}}
        )
        fallback_payload: dict[str, Any] = {
            **base_payload,
            "response_format": {"type": "json_object"},
        }
        if enable_thinking is not None:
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
        except httpx.TimeoutException as exc:
            raise AiTransientError(
                "LocalAI request timed out.",
                code="LOCALAI_UNAVAILABLE",
                status_code=503,
            ) from exc
        except httpx.TransportError as exc:
            raise AiTransientError(
                "LocalAI is unreachable.",
                code="LOCALAI_UNAVAILABLE",
                status_code=503,
            ) from exc
        except httpx.HTTPStatusError as exc:
            raise AiPermanentError(
                f"LocalAI request failed with HTTP {exc.response.status_code}.",
                code="LOCALAI_HTTP_ERROR",
                status_code=502,
            ) from exc
        except (AttributeError, IndexError, KeyError, TypeError, ValueError) as exc:
            raise AiPermanentError(
                "LocalAI returned an invalid response envelope.",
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
        enable_thinking: bool | None = None,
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
            timeout_seconds=max(30, min(timeout_seconds, 180)),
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
        try:
            raw = self._chat_json(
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
            if not raw:
                return []
            parsed = LocalAiTopicSuggestionList.model_validate_json(raw)
            return [item for item in parsed.topics if item.title or item.caption]
        except Exception:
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
        try:
            raw = self._chat_json(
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
            if not raw:
                return []
            parsed = LocalAiRandomTopicList.model_validate_json(raw)
            return [item for item in parsed.topics if item.title or item.caption]
        except Exception:
            return []
