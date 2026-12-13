"""Thin, instrumented wrapper around the Anthropic Messages API.

Responsibilities
----------------
* One place that builds every request: model per role, adaptive thinking, effort,
  prompt caching, server-side refusal fallback.
* Token + cost accounting per run (including cache reads/writes) and a hard USD budget.
* Typed structured outputs (Pydantic) and streaming text, with explicit stop-reason handling.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, TypeVar

from anthropic import AsyncAnthropic
from pydantic import BaseModel

from insightmesh.config import Settings

T = TypeVar("T", bound=BaseModel)

# USD per million tokens: (input, output, cache_write_5m, cache_read). Keep in sync with
# https://platform.claude.com/docs/en/about-claude/pricing - used for budgeting/reporting only.
PRICING: dict[str, tuple[float, float, float, float]] = {
    "claude-opus-5-5": (4.00, 20.00, 5.00, 0.20),
    "claude-sonnet-5-5": (2.00, 10.00, 2.50, 0.10),
    "claude-haiku-5-5": (0.10, 0.50, 0.125, 0.01),
    "claude-fable-5-2": (8.00, 40.00, 10.00, 0.20),
}
DEFAULT_PRICE = PRICING["claude-opus-5-5"]

# Models that accept the server-side refusal fallback (beta).
FALLBACK_BETA = "server-side-fallback-2026-07-01"
FALLBACK_MODELS = {"claude-opus-5-5", "claude-sonnet-5-5", "claude-fable-5-2", "claude-opus-5", "claude-fable-5-1"}


class RefusalError(RuntimeError):
    def __init__(self, category: str | None, explanation: str | None = None):
        super().__init__(f"Model declined the request (category={category}): {explanation or ''}")
        self.category = category


class BudgetExceeded(RuntimeError):
    pass


@dataclass
class UsageMeter:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0
    cost_usd: float = 0.0
    calls: int = 0
    by_role: dict[str, dict[str, float]] = field(default_factory=dict)

    def add(self, role: str, model: str, usage: Any) -> None:
        inp = getattr(usage, "input_tokens", 0) or 0
        out = getattr(usage, "output_tokens", 0) or 0
        cw = getattr(usage, "cache_creation_input_tokens", 0) or 0
        cr = getattr(usage, "cache_read_input_tokens", 0) or 0
        p_in, p_out, p_cw, p_cr = PRICING.get(model, DEFAULT_PRICE)
        cost = (inp * p_in + out * p_out + cw * p_cw + cr * p_cr) / 1_000_000
        self.input_tokens += inp
        self.output_tokens += out
        self.cache_write_tokens += cw
        self.cache_read_tokens += cr
        self.cost_usd += cost
        self.calls += 1
        r = self.by_role.setdefault(role, {"calls": 0, "cost_usd": 0.0, "output_tokens": 0})
        r["calls"] += 1
        r["cost_usd"] += cost
        r["output_tokens"] += out

    def snapshot(self) -> dict[str, Any]:
        total_in = self.input_tokens + self.cache_read_tokens + self.cache_write_tokens
        return {
            "calls": self.calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cache_read_tokens": self.cache_read_tokens,
            "cache_write_tokens": self.cache_write_tokens,
            "cache_hit_rate": round(self.cache_read_tokens / total_in, 3) if total_in else 0.0,
            "cost_usd": round(self.cost_usd, 4),
            "by_role": {k: {**v, "cost_usd": round(v["cost_usd"], 4)} for k, v in self.by_role.items()},
        }


class LLM:
    """Per-run facade over a shared AsyncAnthropic client."""

    def __init__(self, settings: Settings, client: AsyncAnthropic, meter: UsageMeter | None = None):
        self.settings = settings
        self.client = client
        self.meter = meter or UsageMeter()

    # ------------------------------------------------------------------ request building
    def _request(self, role: str, system: str, messages: list[dict], max_tokens: int,
                 tools: list[dict] | None = None) -> dict[str, Any]:
        if self.meter.cost_usd >= self.settings.run_budget_usd:
            raise BudgetExceeded(f"Run budget of ${self.settings.run_budget_usd:.2f} exhausted")
        model = self.settings.model_for(role)
        kw: dict[str, Any] = {
            "model": model,
            "max_tokens": max_tokens,
            # Stable system prompt gets an explicit cache breakpoint; top-level cache_control
            # additionally caches the growing conversation tail on every agent-loop iteration.
            "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            "messages": messages,
            "cache_control": {"type": "ephemeral"},
            "output_config": {"effort": self.settings.effort_for(role)},
        }
        if self.settings.show_thinking:
            kw["thinking"] = {"type": "adaptive", "display": "summarized"}
        if tools:
            kw["tools"] = tools
        if self.settings.refusal_fallback and model in FALLBACK_MODELS:
            kw["betas"] = [FALLBACK_BETA]
            kw["fallbacks"] = "default"
        return kw

    def _account(self, role: str, response: Any) -> None:
        self.meter.add(role, getattr(response, "model", self.settings.model_for(role)), response.usage)
        if response.stop_reason == "refusal":
            details = getattr(response, "stop_details", None)
            raise RefusalError(getattr(details, "category", None), getattr(details, "explanation", None))

    # ------------------------------------------------------------------ public API
    async def create(self, role: str, *, system: str, messages: list[dict],
                     tools: list[dict] | None = None, max_tokens: int = 16_000) -> Any:
        response = await self.client.beta.messages.create(
            **self._request(role, system, messages, max_tokens, tools))
        self._account(role, response)
        return response

    async def parse(self, role: str, *, system: str, messages: list[dict], output_format: type[T],
                    max_tokens: int = 16_000) -> T:
        """Structured output validated against a Pydantic model (JSON-schema constrained decoding)."""
        response = await self.client.beta.messages.parse(
            **self._request(role, system, messages, max_tokens), output_format=output_format)
        self._account(role, response)
        if response.parsed_output is None:
            raise ValueError(f"{role}: model returned no parseable output (stop_reason={response.stop_reason})")
        return response.parsed_output

    async def stream_text(self, role: str, *, system: str, messages: list[dict],
                          on_text: Callable[[str], None], max_tokens: int = 32_000) -> str:
        """Stream a text answer, forwarding deltas to ``on_text``. Returns the full text."""
        async with self.client.beta.messages.stream(**self._request(role, system, messages, max_tokens)) as stream:
            async for delta in stream.text_stream:
                on_text(delta)
            final = await stream.get_final_message()
        self._account(role, final)
        return "".join(b.text for b in final.content if b.type == "text")
