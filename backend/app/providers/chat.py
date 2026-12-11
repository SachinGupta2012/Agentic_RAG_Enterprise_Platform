"""Small runtime provider adapters. No dependency on evaluation/judging code."""

from __future__ import annotations

import json
import re
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from typing import Any, Protocol
from urllib.parse import quote

import httpx

from app.core.config import get_settings
from app.core.io_budget import BudgetExceeded, active_budget
from app.generation.config import GenerationSettings, Provider
from app.observability import error, fields, span


class ProviderError(Exception):
    """Sanitized provider failure; never contains a raw provider error body."""


class ProviderNotConfigured(ProviderError):
    pass


class ProviderRateLimited(ProviderError):
    def __init__(self, retry_after: float = 60) -> None:
        super().__init__("Generation quota unavailable; retry later.")
        self.retry_after = max(1, int(retry_after + 0.999))


@dataclass(frozen=True)
class Completion:
    text: str
    usage: dict[str, int] = field(default_factory=dict)
    reported_model: str | None = None


class ChatBackend(Protocol):
    def complete(self, system: str, user: str) -> Completion: ...


@dataclass
class Reservation:
    timestamp: float
    tokens: int


def duration(value: str) -> float:
    try:
        return max(0, float(value))
    except ValueError:
        units = {"ms": 0.001, "s": 1, "m": 60, "h": 3600, "d": 86400}
        return sum(float(n) * units[u] for n, u in re.findall(r"([\d.]+)(ms|s|m|h|d)", value))


class RequestBudget:
    """Thread-safe per-process admission control; remote quotas remain authoritative."""

    def __init__(
        self, settings: GenerationSettings, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.settings = settings
        self.clock = clock
        self._lock = threading.Lock()
        self._events: deque[Reservation] = deque()
        self._cooldown = 0.0

    def reserve(self, tokens: int, *, flexible_output: int = 0) -> Reservation:
        return self._admit(tokens, reserve=True, flexible_output=flexible_output)

    def check_available(self, tokens: int | None = None) -> None:
        """Observe known cooldowns and exhausted windows without reserving capacity."""
        self._admit(
            tokens if tokens is not None else self.settings.max_output_tokens + 1, reserve=False
        )

    def _admit(self, tokens: int, *, reserve: bool, flexible_output: int = 0) -> Reservation:
        with self._lock:
            now = self.clock()
            while self._events and now - self._events[0].timestamp >= 60:
                self._events.popleft()
            if now < self._cooldown:
                raise ProviderRateLimited(self._cooldown - now)
            minimum = tokens - flexible_output
            if minimum > self.settings.tokens_per_minute:
                raise ProviderError("Configured context exceeds the per-request token budget.")
            used = sum(event.tokens for event in self._events)
            # Size and reserve under the same lock as concurrent admissions.
            tokens = max(minimum, min(tokens, self.settings.tokens_per_minute - used))
            if self._events and (
                len(self._events) >= self.settings.requests_per_minute
                or used + tokens > self.settings.tokens_per_minute
            ):
                # Wait until BOTH limits admit the whole reservation. Expiring just
                # the oldest event can still leave insufficient capacity for a retry.
                remaining_tokens = used
                remaining_requests = len(self._events)
                for event in self._events:
                    remaining_tokens -= event.tokens
                    remaining_requests -= 1
                    if (
                        remaining_requests < self.settings.requests_per_minute
                        and remaining_tokens + minimum <= self.settings.tokens_per_minute
                    ):
                        raise ProviderRateLimited(60 - (now - event.timestamp))
            reservation = Reservation(now, tokens)
            if reserve:
                self._events.append(reservation)
            return reservation

    def reconcile(self, reservation: Reservation, actual_tokens: int) -> None:
        with self._lock:
            reservation.tokens = actual_tokens

    def release_unused(self, reservation: Reservation) -> None:
        with self._lock:
            self._events = deque(event for event in self._events if event is not reservation)

    def cooldown(self, seconds: float) -> None:
        with self._lock:
            self._cooldown = max(self._cooldown, self.clock() + seconds)


class HTTPChatClient:
    def __init__(
        self,
        provider: Provider,
        settings: GenerationSettings,
        *,
        budget: RequestBudget | None = None,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.provider = provider
        self.settings = settings
        self.model = settings.model_for(provider)
        self.budget = budget or RequestBudget(settings)
        self.transport = transport
        self.sleep = sleep

    def complete(self, system: str, user: str) -> Completion:
        return self._complete(system, user)

    def complete_structured(self, system: str, user: str, schema: dict[str, Any]) -> Completion:
        """Opt-in strict decoding for supported Groq models; other contracts stay unchanged."""
        if self.provider != "groq" or self.model not in {
            "openai/gpt-oss-20b",
            "openai/gpt-oss-120b",
        }:
            return self.complete(system, user)
        return self._complete(system, user, schema=schema)

    def _complete(
        self, system: str, user: str, *, schema: dict[str, Any] | None = None
    ) -> Completion:
        if self.provider not in self.settings.enabled_providers or not self.settings.configured(
            self.provider
        ):
            raise ProviderNotConfigured(
                "Selected generation provider is disabled or not configured."
            )
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": self.settings.temperature,
            "max_tokens": self.settings.max_output_tokens,
            "response_format": {"type": "json_object"},
        }
        if schema is not None:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": "grounded_document_answer",
                    "strict": True,
                    "schema": schema,
                },
            }
        if self.provider == "groq":
            url = "https://api.groq.com/openai/v1/chat/completions"
            headers = {"Authorization": "Bearer " + self.settings.groq_api_key.get_secret_value()}
            if self.model.startswith("openai/gpt-oss"):
                payload["reasoning_effort"] = "low"
        elif self.provider == "gemini":
            url = (
                "https://generativelanguage.googleapis.com/v1beta/models/"
                + quote(self.model, safe="")
                + ":generateContent"
            )
            headers = {"x-goog-api-key": self.settings.gemini_api_key.get_secret_value()}
            payload = {
                "systemInstruction": {"parts": [{"text": system}]},
                "contents": [{"role": "user", "parts": [{"text": user}]}],
                "generationConfig": {
                    "temperature": self.settings.temperature,
                    "maxOutputTokens": self.settings.max_output_tokens,
                    "responseMimeType": "application/json",
                },
            }
        else:
            account = quote(self.settings.cloudflare_account_id.get_secret_value(), safe="")
            url = f"https://api.cloudflare.com/client/v4/accounts/{account}/ai/run/" + quote(
                self.model, safe="@/"
            )
            headers = {
                "Authorization": "Bearer " + self.settings.cloudflare_api_token.get_secret_value()
            }
            payload.pop("model")
        schema_bytes = (
            len(json.dumps(payload["response_format"], separators=(",", ":")).encode())
            if schema is not None
            else 0
        )
        tokens = (
            len(system.encode()) + len(user.encode()) + schema_bytes
        ) // 3 + self.settings.max_output_tokens
        with httpx.Client(
            timeout=self.settings.timeout_seconds, transport=self.transport
        ) as client:
            for attempt in range(2):
                run_budget = active_budget.get()
                flexible_output = 0
                if schema is not None and run_budget is not None and run_budget.usage_reports:
                    flexible_output = max(
                        0,
                        self.settings.max_output_tokens
                        - get_settings().generation_repair_min_output_tokens,
                    )
                reservation = self.budget.reserve(tokens, flexible_output=flexible_output)
                if flexible_output:
                    payload["max_tokens"] = self.settings.max_output_tokens - (
                        tokens - reservation.tokens
                    )
                timeout = self.settings.timeout_seconds
                if run_budget is not None:
                    try:
                        timeout = min(timeout, run_budget.reserve("llm", reservation.tokens))
                    except BudgetExceeded:
                        self.budget.release_unused(reservation)
                        raise
                try:
                    with span("generation.http_attempt"):
                        fields(provider=self.provider, attempt=attempt + 1)
                        response = client.post(url, headers=headers, json=payload, timeout=timeout)
                        fields(status=response.status_code)
                        if response.status_code >= 400:
                            error()
                except httpx.TransportError as exc:
                    # A timeout can occur after billing/completion; never blindly resend.
                    raise ProviderError(
                        "Generation request failed; remote completion is uncertain."
                    ) from exc
                reset_delay = max(
                    (
                        duration(response.headers.get(f"x-ratelimit-reset-{unit}", "")) or default
                        for unit, default in (("requests", 86400), ("tokens", 60))
                        if response.headers.get(f"x-ratelimit-remaining-{unit}") == "0"
                    ),
                    default=0,
                )
                if reset_delay:
                    self.budget.cooldown(reset_delay)
                if response.status_code == 429:
                    retry = response.headers.get("retry-after", "")
                    try:
                        delay: float = max(1, int(retry))
                    except ValueError:
                        try:
                            delay = max(1, parsedate_to_datetime(retry).timestamp() - time.time())
                        except (TypeError, ValueError, OverflowError):
                            delay = duration(retry) or 60
                    delay = max(delay, reset_delay)
                    self.budget.cooldown(delay)
                    raise ProviderRateLimited(delay)
                if response.status_code >= 500 and attempt == 0:
                    delay = max(0.5, duration(response.headers.get("retry-after", "0")))
                    if delay <= 1:
                        self.sleep(delay)
                        continue
                if response.status_code in (401, 403, 404):
                    raise ProviderNotConfigured(
                        f"Generation provider configuration rejected (HTTP {response.status_code})."
                    )
                if response.status_code != 200:
                    raise ProviderError(
                        f"Generation provider failed (HTTP {response.status_code})."
                    )
                try:
                    body = response.json()
                    if self.provider == "gemini":
                        candidate = body["candidates"][0]
                        if candidate.get("finishReason", "STOP") != "STOP":
                            raise ValueError("unfinished generation")
                        text = "".join(
                            part.get("text", "")
                            for part in candidate["content"]["parts"]
                            if not part.get("thought")
                        )
                        raw_usage = body.get("usageMetadata", {})
                        usage = {
                            key: raw_usage[value]
                            for key, value in {
                                "prompt_tokens": "promptTokenCount",
                                "completion_tokens": "candidatesTokenCount",
                                "total_tokens": "totalTokenCount",
                            }.items()
                            if value in raw_usage
                        }
                        reported_model = body.get("modelVersion")
                    elif self.provider == "cloudflare":
                        if body.get("success") is not True:
                            raise ValueError("unsuccessful generation")
                        text = body["result"]["response"]
                        # Workers AI JSON mode can return an already parsed object.
                        if isinstance(text, dict):
                            text = json.dumps(text)
                        usage = body["result"].get("usage", {})
                        reported_model = body["result"].get("model")
                    else:
                        choice = body["choices"][0]
                        if choice.get("finish_reason", "stop") != "stop":
                            raise ValueError("unfinished generation")
                        text = choice["message"]["content"]
                        usage = body.get("usage", {})
                        reported_model = body.get("model")
                    if not isinstance(text, str) or not text.strip():
                        raise ValueError("empty generation")
                    counts = {
                        key: value
                        for key, value in usage.items()
                        if key in ("prompt_tokens", "completion_tokens", "total_tokens")
                        and type(value) is int
                        and value >= 0
                    }
                    if "total_tokens" in counts:
                        if run_budget is not None:
                            run_budget.report_usage(counts["total_tokens"])
                        fields(total_tokens=counts["total_tokens"])
                        self.budget.reconcile(reservation, counts["total_tokens"])
                    return Completion(text, counts, reported_model)
                except (ValueError, KeyError, IndexError, TypeError) as exc:
                    raise ProviderError(
                        "Generation provider returned an incomplete or invalid response."
                    ) from exc
        raise ProviderError("Generation failed.")
