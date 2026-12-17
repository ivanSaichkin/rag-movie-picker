import json
import os
from pathlib import Path
from time import monotonic

import httpx
from dotenv import dotenv_values

from movie_rag.config import LLMSettings
from movie_rag.diagnostics import LLMAttempt, LLMCallTrace
from movie_rag.ranking.llm_ranker import RankingUnavailable


def read_api_key(variable: str, env_file: Path) -> str:
    if variable in os.environ:
        return os.environ[variable]
    if env_file.is_file():
        return dotenv_values(env_file, encoding="utf-8-sig", interpolate=False).get(variable) or ""
    return ""


class OpenRouterClient:
    def __init__(self, http: httpx.Client, settings: LLMSettings, api_key: str) -> None:
        self._http = http
        self._settings = settings
        self._api_key = api_key

    def complete(self, system: str, user: str, schema: dict, *, timeout: float | None, trace: LLMCallTrace | None = None) -> str:
        settings = self._settings
        if not self._api_key or not settings.model:
            raise RankingUnavailable("OpenRouter credentials or model missing")
        if timeout is not None and timeout <= 0:
            raise RankingUnavailable("Request time exhausted")
        payload = {
            "model": settings.model,
            "temperature": 0,
            "max_tokens": settings.max_output_tokens,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "response_format": {"type": "json_object"},
        }
        if settings.structured_outputs:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "movie_ranking", "strict": True, "schema": schema},
            }
        if settings.reasoning_enabled is not None:
            payload["reasoning"] = {"enabled": settings.reasoning_enabled}
        if settings.structured_outputs or settings.reasoning_enabled is not None:
            payload["provider"] = {"require_parameters": True}
        attempt = None
        if trace is not None:
            trace.request_json, trace.request_truncated = self._redact(json.dumps(payload, ensure_ascii=False))
            attempt = LLMAttempt()
            trace.attempts.append(attempt)
        started = monotonic()
        try:
            response = self._http.post(
                settings.base_url.rstrip("/") + "/chat/completions",
                json=payload,
                headers={"Authorization": f"Bearer {self._api_key}"},
                timeout=settings.timeout_seconds if timeout is None else min(settings.timeout_seconds, timeout),
            )
            if attempt is not None:
                attempt.http_status = response.status_code
                attempt.provider_response, attempt.truncated = self._redact(response.text)
            response.raise_for_status()
            content = response.json()["choices"][0]["message"]["content"]
        except (httpx.HTTPError, ValueError, IndexError, KeyError, TypeError) as exc:
            if attempt is not None:
                attempt.error = type(exc).__name__
            raise RankingUnavailable("OpenRouter completion failed") from exc
        finally:
            if attempt is not None:
                attempt.elapsed_ms = (monotonic() - started) * 1000
        if not isinstance(content, str):
            raise RankingUnavailable("OpenRouter returned no ranking")
        if attempt is not None:
            attempt.content, truncated = self._redact(content)
            attempt.truncated |= truncated
        return content

    def _redact(self, text: str) -> tuple[str, bool]:
        limit = 256 * 1024
        redacted = text.replace(self._api_key, "[redacted]")
        return redacted[:limit], len(redacted) > limit
