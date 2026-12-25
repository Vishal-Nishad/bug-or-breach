"""The only place that talks to an LLM provider.

The agent calls `LLM.chat` and does not know which provider answers. Groq is the
default, and any provider with an OpenAI-style API works by changing settings.
"""
import hashlib
import json
import logging
import os
import random
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from app import tracing

logger = logging.getLogger("agent.llm")

# The small model for daily work. Its bigger brother is kept for the evaluations: 100 requests a day each.
DAILY_MODEL = "openai/gpt-oss-20b"
CACHE_MODES = ("off", "use", "only")
# The model sometimes writes a broken tool call or broken JSON. Asking again usually works.
BAD_OUTPUT_CODES = ("tool_use_failed", "json_validate_failed", "output_parse_failed")


class LLMUnavailable(Exception):
    """No answer. The caller must continue without AI, never guess."""


@dataclass(frozen=True)
class Settings:
    api_key: str = field(default="", repr=False)  # repr=False keeps the key out of logs
    api_url: str = "https://api.groq.com/openai/v1/chat/completions"
    model: str = "openai/gpt-oss-120b"
    timeout_seconds: float = 60.0
    reasoning_effort: str = "low"
    temperature: float = 0.2
    max_attempts: int = 4
    max_wait_seconds: float = 65.0  # long enough for a per-minute limit, not for a daily one
    cache_mode: str = "use"  # off: always call, use: call once and save, only: never call (CI)
    cache_dir: str = ".llm_cache"

    def __post_init__(self):
        if self.cache_mode not in CACHE_MODES:
            raise ValueError(f"LLM_CACHE must be one of {CACHE_MODES}, not {self.cache_mode!r}")

    @classmethod
    def from_env(cls) -> "Settings":
        env = os.environ
        return cls(
            api_key=env.get("GROQ_API_KEY", ""),
            api_url=env.get("GROQ_API_URL") or cls.api_url,
            model=env.get("GROQ_MODEL") or cls.model,
            timeout_seconds=float(env.get("GROQ_TIMEOUT_SECONDS") or cls.timeout_seconds),
            cache_mode=env.get("LLM_CACHE") or cls.cache_mode,
            cache_dir=env.get("LLM_CACHE_DIR") or cls.cache_dir,
        )


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict
    error: str | None = None  # set when the arguments were not valid, so the agent can tell the model


@dataclass(frozen=True)
class Reply:
    content: str
    tool_calls: list[ToolCall]
    message: dict  # the assistant message, to append to the conversation
    model: str
    input_tokens: int
    output_tokens: int
    seconds: float
    from_cache: bool
    limits: dict  # what the provider says is left


class LLM:
    def __init__(self, settings: Settings, transport: httpx.BaseTransport | None = None, sleep=time.sleep):
        self.settings = settings
        self.calls = 0   # real calls and their tokens, because both have a daily or minute limit
        self.input_tokens = 0
        self.output_tokens = 0
        self._sleep = sleep
        self._http = httpx.Client(
            timeout=httpx.Timeout(settings.timeout_seconds, connect=5.0),
            # IPv4 only: on some networks Groq's IPv6 address stalls for about 20 seconds.
            transport=transport or httpx.HTTPTransport(local_address="0.0.0.0", retries=1),
        )

    @property
    def tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    def chat(self, messages: list[dict], *, tools: list[dict] | None = None,
             schema: dict | None = None, max_tokens: int = 1500) -> Reply:
        """Ask once. Give `tools` to let the model request one, or `schema` to force a JSON shape."""
        if tools and schema:
            raise ValueError("Groq does not support tools and a schema in the same request")

        body = {
            "model": self.settings.model,
            "messages": messages,
            "temperature": self.settings.temperature,
            "max_tokens": max_tokens,
        }
        if "gpt-oss" in self.settings.model:
            body["reasoning_effort"] = self.settings.reasoning_effort  # reasoning uses up max_tokens
        if tools:
            body["tools"] = tools
        if schema:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "answer", "strict": True, "schema": schema},
            }

        with tracing.llm_call(self.settings, max_tokens, wants_json=schema is not None) as span:
            return self._answer(body, span)

    def _answer(self, body: dict, span) -> Reply:
        path = self._cache_path(body)
        if self.settings.cache_mode != "off" and path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            reply = self._parse(data, 0.0, True, {})
            tracing.llm_reply(span, data, True, {})
            return reply
        if self.settings.cache_mode == "only":
            raise LLMUnavailable("No saved answer for this request, and LLM_CACHE=only forbids a new call")

        start = time.monotonic()
        response = self._send(body)
        try:
            data = response.json()
            limits = {k[len("x-ratelimit-"):]: v for k, v in response.headers.items() if k.startswith("x-ratelimit-")}
            reply = self._parse(data, time.monotonic() - start, False, limits)
        except (ValueError, KeyError, IndexError, TypeError) as e:
            raise LLMUnavailable("The provider sent a reply we could not read") from e

        self.calls += 1
        self.input_tokens += reply.input_tokens
        self.output_tokens += reply.output_tokens
        tracing.llm_reply(span, data, False, limits)
        if self.settings.cache_mode == "use":
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data), encoding="utf-8")
        logger.info("llm model=%s in=%s out=%s seconds=%.1f",
                    reply.model, reply.input_tokens, reply.output_tokens, reply.seconds)
        return reply

    @staticmethod
    def tool_calls(message: dict) -> list[ToolCall]:
        """Read the tool requests from an assistant message that is already in the conversation."""
        return [_tool_call(c) for c in message.get("tool_calls") or []]

    def _send(self, body: dict) -> httpx.Response:
        if not self.settings.api_key:
            raise LLMUnavailable("GROQ_API_KEY is empty")

        problem = "no attempt made"
        for attempt in range(self.settings.max_attempts):
            wait = 2 ** attempt + random.random()  # 1, 2, 4... plus a random part
            try:
                with tracing.http_try(self.settings.api_url, attempt) as span:
                    response = self._http.post(
                        self.settings.api_url, json=body,
                        headers={"Authorization": f"Bearer {self.settings.api_key}"},
                    )
                    tracing.http_status(span, response.status_code)
            except httpx.HTTPError as e:
                problem = type(e).__name__
            else:
                if response.status_code == 200:
                    return response
                problem = " ".join(filter(None, [f"HTTP {response.status_code}", _error_code(response)]))
                if response.status_code == 429:
                    wait = max(wait, _seconds(response.headers.get("retry-after")))
                    if wait > self.settings.max_wait_seconds:
                        raise LLMUnavailable(f"Rate limit reached, free again in {wait:.0f} seconds")
                elif response.status_code < 500 and _error_code(response) not in BAD_OUTPUT_CODES:
                    # Our request is wrong or too big. Sending it again cannot help.
                    raise LLMUnavailable(f"{problem}: {response.text[:300]}")
            if attempt + 1 < self.settings.max_attempts:
                logger.warning("llm attempt %s failed (%s), waiting %.1fs", attempt + 1, problem, wait)
                with tracing.span("wait_before_retry", {tracing.OURS + "reason": problem}):
                    self._sleep(wait)
        raise LLMUnavailable(f"No answer after {self.settings.max_attempts} attempts, last problem: {problem}")

    def _cache_path(self, body: dict) -> Path:
        key = json.dumps([self.settings.api_url, body], sort_keys=True)
        return Path(self.settings.cache_dir) / f"{hashlib.sha256(key.encode()).hexdigest()}.json"

    @staticmethod
    def _parse(data: dict, seconds: float, from_cache: bool, limits: dict) -> Reply:
        raw = data["choices"][0]["message"]
        message = {"role": "assistant", "content": raw.get("content") or ""}
        if raw.get("tool_calls"):
            message["tool_calls"] = raw["tool_calls"]
        usage = data.get("usage") or {}
        return Reply(
            content=message["content"],
            tool_calls=LLM.tool_calls(raw),
            message=message,
            model=data.get("model", ""),
            input_tokens=usage.get("prompt_tokens", 0),
            output_tokens=usage.get("completion_tokens", 0),
            seconds=seconds,
            from_cache=from_cache,
            limits=limits,
        )


def _tool_call(call: dict) -> ToolCall:
    name, text = call["function"]["name"], call["function"].get("arguments") or "{}"
    try:
        arguments = json.loads(text)
    except ValueError:
        arguments = None
    if not isinstance(arguments, dict):
        return ToolCall(call["id"], name, {}, error="The arguments were not a valid JSON object")
    return ToolCall(call["id"], name, arguments)


def _seconds(value: str | None) -> float:
    try:
        return float(value or 0)
    except ValueError:
        return 0.0


def _error_code(response: httpx.Response) -> str | None:
    try:
        return response.json()["error"].get("code")
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
