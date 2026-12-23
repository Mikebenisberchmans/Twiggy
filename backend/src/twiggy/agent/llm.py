"""Streaming client for any OpenAI-compatible chat-completions endpoint (Gemini, Groq, ...).

Resilience
----------
* Retries 408/409/425/429/5xx, timeouts and connection errors with exponential backoff and full
  jitter, honouring ``Retry-After``.
* A retry is only attempted if nothing has been streamed to the caller yet; once text reached the
  user, a mid-stream failure surfaces as ``LLMError`` instead of duplicating output.
* An empty completion (no text, no tool call) is treated as transient and retried.
* Tool-call objects are stored verbatim (including provider extras such as Gemini 3's thought
  signatures under ``extra_content``) so multi-step tool use round-trips correctly.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from twiggy.config import Settings, get_settings

log = logging.getLogger(__name__)
_RETRYABLE_STATUS = {408, 409, 425, 429, 500, 502, 503, 504}


class LLMError(RuntimeError):
    pass


@dataclass(slots=True)
class ToolCall:
    id: str
    name: str
    arguments: str  # raw JSON string as produced by the model
    extra: dict[str, Any] | None = None

    def to_message(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "id": self.id,
            "type": "function",
            "function": {"name": self.name, "arguments": self.arguments or "{}"},
        }
        if self.extra:
            d["extra_content"] = self.extra
        return d


@dataclass(slots=True)
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    llm_calls: int = 0

    def add(self, other: Usage) -> None:
        self.prompt_tokens += other.prompt_tokens
        self.completion_tokens += other.completion_tokens
        self.llm_calls += other.llm_calls


@dataclass(slots=True)
class LLMResult:
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    finish_reason: str | None = None

    def assistant_message(self) -> dict[str, Any]:
        msg: dict[str, Any] = {"role": "assistant", "content": self.content or None}
        if self.tool_calls:
            msg["tool_calls"] = [tc.to_message() for tc in self.tool_calls]
        return msg


TextSink = Callable[[str], Awaitable[None]]


class LLM(Protocol):
    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        on_text: TextSink | None = None,
    ) -> LLMResult: ...


_RETRY_DELAY_RE = re.compile(r'"retryDelay"\s*:\s*"([\d.]+)s"|retry in ([\d.]+)\s*s', re.IGNORECASE)
MAX_SERVER_DELAY = 60.0


def server_retry_delay(body: str) -> float | None:
    """Gemini reports quota waits in the 429 body (RetryInfo.retryDelay), not in Retry-After."""
    m = _RETRY_DELAY_RE.search(body)
    if not m:
        return None
    try:
        return min(float(m.group(1) or m.group(2)), MAX_SERVER_DELAY)
    except ValueError:
        return None


class _Retry(Exception):
    def __init__(self, reason: str, retry_after: float | None = None) -> None:
        super().__init__(reason)
        self.retry_after = retry_after


def backoff_delay(
    attempt: int, retry_after: float | None = None, base: float = 1.0, cap: float = 20.0
) -> float:
    """Exponential backoff with *equal* jitter (half fixed, half random).

    Full jitter can return ~0s, which is useless against a 503 "high demand" spike; equal jitter
    keeps a floor that doubles each attempt. Never shorter than the server's Retry-After."""
    exp = min(cap, base * 2**attempt)
    jittered = exp / 2 + random.uniform(0, exp / 2)
    return max(jittered, retry_after or 0.0)


class OpenAICompatLLM:
    def __init__(
        self, settings: Settings | None = None, client: httpx.AsyncClient | None = None
    ) -> None:
        self.s = settings or get_settings()
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(self.s.llm_timeout_seconds, connect=10.0)
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        on_text: TextSink | None = None,
    ) -> LLMResult:
        if not self.s.llm_api_key:
            raise LLMError("LLM_API_KEY is not configured")
        last: Exception | None = None
        for attempt in range(self.s.llm_max_retries + 1):
            streamed = False

            async def sink(t: str) -> None:
                nonlocal streamed
                streamed = True
                if on_text:
                    await on_text(t)

            try:
                # After repeated overload errors, switch to the fallback model if one is configured.
                model = (
                    self.s.llm_fallback_model
                    if (self.s.llm_fallback_model and attempt >= 2)
                    else self.s.llm_model
                )
                result = await self._once(messages, tools, sink, model)
                if not result.content and not result.tool_calls:
                    raise _Retry("empty completion")
                return result
            except _Retry as exc:
                last = exc
                if streamed:
                    raise LLMError("LLM stream interrupted after output started") from exc
                delay = backoff_delay(attempt, exc.retry_after)
                log.warning(
                    "LLM retry %s/%s in %.1fs: %s", attempt + 1, self.s.llm_max_retries, delay, exc
                )
                await asyncio.sleep(delay)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last = exc
                if streamed:
                    raise LLMError("LLM stream interrupted after output started") from exc
                delay = backoff_delay(attempt)
                log.warning("LLM transport error, retry %s in %.1fs: %s", attempt + 1, delay, exc)
                await asyncio.sleep(delay)
        raise LLMError(f"LLM unavailable after {self.s.llm_max_retries + 1} attempts: {last}")

    async def _once(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        sink: TextSink,
        model: str | None = None,
    ) -> LLMResult:
        payload: dict[str, Any] = {
            "model": model or self.s.llm_model,
            "messages": messages,
            "stream": True,
            "stream_options": {"include_usage": True},
            "temperature": self.s.llm_temperature,
        }
        if self.s.llm_reasoning_effort:
            payload["reasoning_effort"] = self.s.llm_reasoning_effort
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        url = self.s.llm_base_url.rstrip("/") + "/chat/completions"
        headers = {"Authorization": f"Bearer {self.s.llm_api_key}"}

        result = LLMResult(usage=Usage(llm_calls=1))
        calls: dict[int, dict[str, Any]] = {}
        text_parts: list[str] = []
        async with self._client.stream("POST", url, json=payload, headers=headers) as resp:
            if resp.status_code != 200:
                raw = (await resp.aread()).decode("utf-8", "replace")
                body = raw[:500]
                if resp.status_code in _RETRYABLE_STATUS:
                    ra = resp.headers.get("retry-after")
                    wait = float(ra) if ra and ra.replace(".", "").isdigit() else None
                    wait = wait if wait is not None else server_retry_delay(raw)
                    raise _Retry(f"HTTP {resp.status_code}: {body[:200]}", wait)
                raise LLMError(f"LLM HTTP {resp.status_code}: {body}")
            async for line in resp.aiter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    chunk = json.loads(data)
                except json.JSONDecodeError:
                    continue
                if chunk.get("usage"):
                    u = chunk["usage"]
                    result.usage.prompt_tokens = u.get("prompt_tokens", 0)
                    result.usage.completion_tokens = u.get("completion_tokens", 0)
                for choice in chunk.get("choices") or []:
                    delta = choice.get("delta") or {}
                    if delta.get("content"):
                        text_parts.append(delta["content"])
                        await sink(delta["content"])
                    for pos, tc in enumerate(delta.get("tool_calls") or []):
                        idx = tc.get("index", pos)
                        slot = calls.setdefault(
                            idx, {"id": None, "name": "", "args": "", "extra": None}
                        )
                        if tc.get("id"):
                            slot["id"] = tc["id"]
                        fn = tc.get("function") or {}
                        if fn.get("name"):
                            slot["name"] = fn["name"]
                        if fn.get("arguments"):
                            slot["args"] += fn["arguments"]
                        if tc.get("extra_content"):
                            slot["extra"] = tc["extra_content"]
                    if choice.get("finish_reason"):
                        result.finish_reason = choice["finish_reason"]
        result.content = "".join(text_parts)
        for i, idx in enumerate(sorted(calls)):
            c = calls[idx]
            if not c["name"]:
                continue
            result.tool_calls.append(
                ToolCall(id=c["id"] or f"call_{idx}_{i}_{random.randrange(10**6)}", name=c["name"],
                         arguments=c["args"] or "{}", extra=c["extra"])
            )  # fmt: skip
        return result
