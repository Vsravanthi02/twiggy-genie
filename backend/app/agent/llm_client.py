"""The language-model boundary: a small provider interface, the Gemini implementation, and the governed wrapper.

* `LlmClient` is what the orchestrator depends on, so tests inject a scripted fake and never touch the network.
* `GeminiLlmClient` uses Google's official `google-genai` SDK with NATIVE function calling and automatic function execution
  DISABLED: the model only ever *proposes* calls; the orchestrator decides whether anything runs. The model's own reply
  (including `thought_signature`s) is kept verbatim and sent back on the next call, as Gemini requires.
* `GovernedLlm` puts every request (and every retry) through the shared rate limiter, retries only the LLM call itself with
  bounded exponential backoff plus jitter, and never switches provider or model. Commerce mutations are never retried here.
"""
import asyncio
import json
import logging
import random
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from app.agent.errors import (
    InvalidModelOutput,
    LlmError,
    ModelUnavailable,
    ProviderAuthError,
    ProviderRateLimited,
    ProviderTimeout,
    ProviderUnavailable,
    QuotaExhausted,
)
from app.agent.rate_limiter import LlmRateLimiter

logger = logging.getLogger("twiggy.agent")


@dataclass(frozen=True)
class ToolDeclaration:
    name: str
    description: str
    parameters: dict  # JSON Schema (object)


@dataclass
class LlmFunctionCall:
    name: str
    args: dict
    id: str | None = None


@dataclass
class ToolResponse:
    call: LlmFunctionCall
    response: dict


@dataclass
class LlmUsage:
    prompt_tokens: int | None = None
    output_tokens: int | None = None
    thoughts_tokens: int | None = None
    total_tokens: int | None = None

    @property
    def available(self) -> bool:
        return self.total_tokens is not None or self.prompt_tokens is not None


@dataclass
class LlmResult:
    text: str
    function_calls: list[LlmFunctionCall]
    content: Any  # the provider-native model turn, stored verbatim in the conversation history
    usage: LlmUsage = field(default_factory=LlmUsage)
    finish_reason: str | None = None
    model: str = ""


class LlmClient(Protocol):
    model: str

    def user_content(self, text: str) -> Any: ...
    def tool_response_content(self, responses: list[ToolResponse]) -> Any: ...
    def model_text_content(self, text: str) -> Any: ...
    async def generate(self, *, system_instruction: str, contents: list[Any], tools: list[ToolDeclaration],
                       max_output_tokens: int, timeout_seconds: float) -> LlmResult: ...


# ------------------------------------------------------------------------------------------------ Gemini
def _retry_after_seconds(details: Any) -> float | None:
    """Find a provider-supplied retry delay such as {"retryDelay": "34s"} anywhere in an error payload."""
    found: list[float] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "retryDelay" and isinstance(value, str) and (m := re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)s", value)):
                    found.append(float(m.group(1)))
                else:
                    walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(details)
    return min(found) if found else None


def _is_daily_quota(message: str, details: Any) -> bool:
    blob = (message + " " + json.dumps(details, default=str)).lower()
    return "perday" in blob or "per day" in blob or "daily" in blob


class GeminiLlmClient:
    """Gemini via the official google-genai SDK. Construct it only with a non-empty key from configuration."""

    def __init__(self, api_key: str, model: str, temperature: float = 0.2):
        from google import genai  # imported here so the app (and every non-Genie test) loads without touching the SDK

        if not api_key:
            raise ValueError("GeminiLlmClient needs an API key.")
        self._genai = genai
        self._client = genai.Client(api_key=api_key)
        self.model = model
        self._temperature = temperature

    # ---- content builders (provider-native objects, kept in the conversation history) ---------------------------
    def user_content(self, text: str):
        from google.genai import types

        return types.Content(role="user", parts=[types.Part(text=text)])

    def model_text_content(self, text: str):
        from google.genai import types

        return types.Content(role="model", parts=[types.Part(text=text)])

    def tool_response_content(self, responses: list[ToolResponse]):
        from google.genai import types

        parts = [types.Part(function_response=types.FunctionResponse(id=r.call.id, name=r.call.name, response=r.response)) for r in responses]
        return types.Content(role="user", parts=parts)

    # ---- request -------------------------------------------------------------------------------------------------
    async def generate(self, *, system_instruction, contents, tools, max_output_tokens, timeout_seconds) -> LlmResult:
        from google.genai import types

        declarations = [types.FunctionDeclaration(name=t.name, description=t.description, parameters_json_schema=t.parameters) for t in tools]
        config = types.GenerateContentConfig(
            system_instruction=system_instruction,
            tools=[types.Tool(function_declarations=declarations)] if declarations else None,
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),  # the orchestrator, not the SDK, runs tools
            max_output_tokens=max_output_tokens,
            temperature=self._temperature,
        )
        try:
            response = await asyncio.wait_for(
                self._client.aio.models.generate_content(model=self.model, contents=contents, config=config), timeout=timeout_seconds)
        except asyncio.TimeoutError:
            raise ProviderTimeout() from None
        except LlmError:
            raise
        except Exception as exc:  # noqa: BLE001 - mapped to safe, typed errors; the provider's text is never shown to a client
            raise self._map_error(exc) from None
        return self._parse(response)

    def _map_error(self, exc: Exception) -> LlmError:
        from google.genai import errors

        if isinstance(exc, errors.APIError):
            code, message, details = exc.code, str(exc.message or ""), exc.details
            if code == 429:
                return ProviderRateLimited(retry_after=_retry_after_seconds(details), daily=_is_daily_quota(message, details))
            if code in (401, 403):
                return ProviderAuthError()
            if code == 404:
                return ModelUnavailable()
            if code in (408, 504):
                return ProviderTimeout()
            if code >= 500:
                return ProviderUnavailable()
            logger.warning("gemini request rejected: http=%s", code)
            return InvalidModelOutput("The language model rejected the request.")
        logger.warning("gemini transport failure: %s", type(exc).__name__)
        return ProviderUnavailable()

    def _parse(self, response) -> LlmResult:
        usage_meta = getattr(response, "usage_metadata", None)
        usage = LlmUsage(
            prompt_tokens=getattr(usage_meta, "prompt_token_count", None), output_tokens=getattr(usage_meta, "candidates_token_count", None),
            thoughts_tokens=getattr(usage_meta, "thoughts_token_count", None), total_tokens=getattr(usage_meta, "total_token_count", None),
        ) if usage_meta is not None else LlmUsage()
        candidates = getattr(response, "candidates", None) or []
        if not candidates or candidates[0].content is None or not candidates[0].content.parts:
            reason = str(candidates[0].finish_reason) if candidates else "NO_CANDIDATE"
            return LlmResult(text="", function_calls=[], content=None, usage=usage, finish_reason=reason, model=self.model)
        candidate = candidates[0]
        parts = candidate.content.parts
        text = "".join(p.text for p in parts if getattr(p, "text", None) and not getattr(p, "thought", False))
        calls = [LlmFunctionCall(name=p.function_call.name, args=dict(p.function_call.args or {}), id=p.function_call.id)
                 for p in parts if getattr(p, "function_call", None)]
        return LlmResult(text=text, function_calls=calls, content=candidate.content, usage=usage, finish_reason=str(candidate.finish_reason), model=self.model)


# ------------------------------------------------------------------------------------------------ governed wrapper
class GovernedLlm:
    """Rate-limited, boundedly-retrying front for an LlmClient. It retries ONLY the model call, never a tool."""

    def __init__(self, client: LlmClient, limiter: LlmRateLimiter, *, max_attempts: int = 3, max_retry_wait: float = 20.0,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep, rng: random.Random | None = None):
        self.client, self.limiter = client, limiter
        self.max_attempts, self.max_retry_wait = max_attempts, max_retry_wait
        self._sleep, self._rng = sleep, rng or random.Random()
        self.model = client.model

    def __getattr__(self, name):  # content builders etc. come straight from the wrapped client
        return getattr(self.client, name)

    async def generate(self, **kwargs) -> tuple[LlmResult, int]:
        """Return (result, number of provider requests made). Raises a typed LlmError that is safe to show."""
        requests = 0
        for attempt in range(1, self.max_attempts + 1):
            await self.limiter.acquire()  # raises QuotaExhausted / ProviderRateLimited / LlmQueueFull
            requests += 1
            try:
                result = await self.client.generate(**kwargs)
            except ProviderRateLimited as exc:
                self.limiter.note_provider_rate_limit(exc.retry_after, exc.daily)
                if exc.daily:
                    raise QuotaExhausted() from None
                delay = exc.retry_after if exc.retry_after is not None else self._backoff(attempt)
                if attempt >= self.max_attempts or delay > self.max_retry_wait:
                    raise ProviderRateLimited(retry_after=exc.retry_after) from None
                await self._sleep(delay + self._rng.uniform(0, 0.5))
                continue
            except (ProviderTimeout, ProviderUnavailable) as exc:
                if attempt >= self.max_attempts:
                    raise
                await self._sleep(self._backoff(attempt))
                continue
            self.limiter.record_usage(result.usage.prompt_tokens)
            return result, requests
        raise ProviderUnavailable()  # unreachable: the loop returns or raises

    def _backoff(self, attempt: int) -> float:
        return min(self.max_retry_wait, 0.5 * (2 ** (attempt - 1))) + self._rng.uniform(0, 0.25)
