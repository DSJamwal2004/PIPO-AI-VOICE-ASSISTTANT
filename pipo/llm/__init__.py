"""LLM providers.

Every provider speaks the OpenAI-compatible Chat Completions protocol, so one client covers
Gemini, Groq, Ollama, LM Studio, OpenRouter and OpenAI.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any, Iterator

import httpx

from ..config import Settings

log = logging.getLogger(__name__)


class LLMError(Exception):
    pass


class RateLimited(LLMError):
    """The provider refused because of a usage quota (HTTP 429). retry_after is in seconds, if known."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str = ""
    extra: dict[str, Any] = field(default_factory=dict)  # provider fields to echo back (e.g. Gemini thought_signature)

    def to_message(self) -> dict[str, Any]:
        return {"id": self.id, "type": "function", "function": {"name": self.name, "arguments": self.arguments or "{}"},
                **self.extra}

    def parsed_args(self) -> dict[str, Any]:
        if not self.arguments.strip():
            return {}
        try:
            val = json.loads(self.arguments)
        except json.JSONDecodeError as exc:
            raise LLMError(f"model produced invalid JSON arguments for {self.name}: {exc}") from None
        if not isinstance(val, dict):
            raise LLMError(f"arguments for {self.name} must be an object")
        return val


@dataclass
class StreamEvent:
    kind: str  # text | tool_calls | done
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    finish_reason: str | None = None


class OpenAICompatProvider:
    def __init__(self, name: str, base_url: str, model: str, api_key: str = "", *, temperature: float = 0.6,
                 max_tokens: int = 1024, timeout: float = 60.0, extra: dict[str, Any] | None = None) -> None:
        self.name = name
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.extra = extra or {}
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        self._client = httpx.Client(headers=headers, timeout=httpx.Timeout(timeout, connect=8.0))

    def __repr__(self) -> str:  # never include the key
        return f"OpenAICompatProvider({self.name!r}, {self.model!r})"

    # ----------------------------------------------------------------- health
    def health(self) -> tuple[bool, str]:
        try:
            r = self._client.get(f"{self.base_url}/models", timeout=5.0)
        except httpx.HTTPError as exc:
            return False, f"cannot reach {self.base_url}: {exc.__class__.__name__}"
        if r.status_code == 401:
            return False, "API key rejected (401)"
        if r.status_code >= 400:
            return False, f"HTTP {r.status_code}: {_error_text(r)}"
        try:
            # Gemini lists ids as "models/<name>" but accepts the bare name in requests.
            ids = [str(m.get("id", "")).removeprefix("models/") for m in r.json().get("data", [])]
        except ValueError:
            return True, "reachable"
        if ids and self.model not in ids:
            return False, f"model '{self.model}' not offered by {self.name}; available e.g.: {', '.join(ids[:8])}"
        return True, f"ok ({self.model})"

    # ------------------------------------------------------------------- chat
    def stream_chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None,
                    should_stop=lambda: False) -> Iterator[StreamEvent]:
        body: dict[str, Any] = {"model": self.model, "messages": messages, "stream": True,
                                "temperature": self.temperature, "max_tokens": self.max_tokens, **self.extra}
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        calls: dict[int, ToolCall] = {}
        finish = None
        try:
            with self._client.stream("POST", f"{self.base_url}/chat/completions", json=body) as resp:
                if resp.status_code == 429:
                    resp.read()
                    raise RateLimited(f"{self.name} rate limit: {_error_text(resp)}", _retry_after(resp))
                if resp.status_code >= 400:
                    resp.read()
                    raise LLMError(f"{self.name} returned HTTP {resp.status_code}: {_error_text(resp)}")
                for line in resp.iter_lines():
                    if should_stop():
                        log.info("generation cancelled")
                        return
                    if not line or not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        break
                    try:
                        chunk = json.loads(payload)
                    except json.JSONDecodeError:
                        continue
                    if chunk.get("error"):
                        raise LLMError(str(chunk["error"].get("message", chunk["error"]))[:300])
                    for choice in chunk.get("choices", []):
                        delta = choice.get("delta") or {}
                        if delta.get("content"):
                            yield StreamEvent("text", text=delta["content"])
                        for tc in delta.get("tool_calls") or []:
                            idx = _call_index(tc, calls)
                            call = calls.setdefault(idx, ToolCall(id=tc.get("id") or f"call_{idx}", name=""))
                            for key, val in tc.items():
                                if key not in ("index", "id", "type", "function"):
                                    call.extra[key] = val
                            if tc.get("id"):
                                call.id = tc["id"]
                            fn = tc.get("function") or {}
                            if fn.get("name"):
                                call.name += fn["name"]
                            if fn.get("arguments"):
                                call.arguments += fn["arguments"] if isinstance(fn["arguments"], str) \
                                    else json.dumps(fn["arguments"])
                        if choice.get("finish_reason"):
                            finish = choice["finish_reason"]
        except httpx.TimeoutException:
            raise LLMError(f"{self.name} timed out") from None
        except httpx.HTTPError as exc:
            raise LLMError(f"cannot reach {self.name}: {exc.__class__.__name__}") from None
        if calls:
            yield StreamEvent("tool_calls", tool_calls=[calls[i] for i in sorted(calls)])
        yield StreamEvent("done", finish_reason=finish)

    def complete(self, messages: list[dict[str, Any]]) -> str:
        return "".join(ev.text for ev in self.stream_chat(messages) if ev.kind == "text")

    def close(self) -> None:
        self._client.close()


def _call_index(tc: dict[str, Any], calls: dict[int, ToolCall]) -> int:
    """Index of the tool call a streamed delta belongs to.

    OpenAI sends an explicit "index". Some compatible APIs (Gemini) omit it; then a new id starts a
    new call and an id-less delta continues the latest one.
    """
    if "index" in tc and tc["index"] is not None:
        return int(tc["index"])
    tid = tc.get("id")
    for i, c in calls.items():
        if tid and c.id == tid:
            return i
    if tid or not calls:
        return len(calls)
    return max(calls)


def _retry_after(resp: httpx.Response) -> float | None:
    """Seconds to wait, from a Retry-After header or Google's RetryInfo detail ("38s")."""
    header = resp.headers.get("retry-after")
    if header:
        try:
            return float(header)
        except ValueError:
            pass
    try:
        data = resp.json()
        data = data[0] if isinstance(data, list) and data else data
        for d in data.get("error", {}).get("details", []):
            delay = d.get("retryDelay")
            if isinstance(delay, str) and delay.endswith("s"):
                return float(delay[:-1])
    except (ValueError, AttributeError, TypeError):
        pass
    return None


def _error_text(resp: httpx.Response) -> str:
    try:
        data = resp.json()
        if isinstance(data, list) and data:
            data = data[0]
        err = data.get("error", data)
        msg = err.get("message") if isinstance(err, dict) else str(err)
        return str(msg)[:300]
    except ValueError:
        return resp.text[:300]


def create_llm(settings: Settings, probe: bool = True) -> OpenAICompatProvider | None:
    """Build the configured provider. Returns None when no usable LLM is configured."""
    provider, base_url, model, key = settings.resolved_llm()
    if provider == "none":
        return None
    if provider in ("gemini", "groq", "openai", "openrouter") and not key:
        log.warning("LLM provider '%s' selected but no API key is set; running without an LLM.", provider)
        return None
    llm = OpenAICompatProvider(provider, base_url, model, key, temperature=settings.llm_temperature,
                               max_tokens=settings.llm_max_tokens, timeout=settings.llm_timeout_s,
                               extra=settings.llm_extra_body(provider))
    if probe and provider == "ollama" and (settings.llm_provider or "auto") == "auto":
        ok, detail = llm.health()
        if not ok:
            log.info("No LLM key and Ollama not available (%s); running without an LLM.", detail)
            llm.close()
            return None
    return llm
