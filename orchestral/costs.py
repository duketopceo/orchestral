"""Cost accounting for orchestral, ported from perplexityai/search_evals.

Tracks per-call token usage and cost in Decimal to avoid floating-point drift.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from orchestral.config import ModelConfig

USD_QUANT = Decimal("0.0000001")


@dataclass
class TokenUsage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    # Decomposed cache components (OpenRouter/Anthropic usage shape):
    # cache_read_input_tokens are billed at the cache-read rate;
    # cache_creation_input_tokens are billed at the (full) input rate.
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0
    reasoning_tokens: int = 0
    total_tokens: int = 0

    def to_dict(self) -> dict[str, int]:
        return {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "cached_tokens": self.cached_tokens,
            "cache_read_input_tokens": self.cache_read_input_tokens,
            "cache_creation_input_tokens": self.cache_creation_input_tokens,
            "reasoning_tokens": self.reasoning_tokens,
            "total_tokens": self.total_tokens,
        }


@dataclass
class CostRecord:
    phase: str
    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: float
    usage: dict[str, int] | None = None
    # Decomposed cache token counts (0 when a call didn't report them).
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0
    # where cost_usd came from: "api_reported" (provider usage.cost),
    # "configured" (token pricing), "configured_estimate" (rate-card
    # fallback), or "none" (dry-run fake)
    pricing_source: str | None = None
    api_cost_usd: float | None = None


class CostLedger:
    """Sums per-call costs exactly once."""

    def __init__(self) -> None:
        self.records: list[CostRecord] = []

    def add(self, record: CostRecord | dict[str, Any]) -> None:
        if isinstance(record, dict):
            record = CostRecord(
                phase=record["phase"],
                model=record["model"],
                input_tokens=record.get("input_tokens", 0),
                output_tokens=record.get("output_tokens", 0),
                cost_usd=record.get("cost_usd", 0.0),
                usage=record.get("usage"),
                cache_read_input_tokens=_cache_count(record, "cache_read_input_tokens"),
                cache_creation_input_tokens=_cache_count(record, "cache_creation_input_tokens"),
                pricing_source=record.get("pricing_source"),
                api_cost_usd=record.get("api_cost_usd"),
            )
        self.records.append(record)

    def add_many(self, records: Sequence[CostRecord | dict[str, Any]]) -> None:
        for record in records:
            self.add(record)

    def total_cost_usd(self) -> float:
        return usd(sum((Decimal(str(r.cost_usd)) for r in self.records), Decimal(0)))

    def total_input_tokens(self) -> int:
        return sum(r.input_tokens for r in self.records)

    def total_output_tokens(self) -> int:
        return sum(r.output_tokens for r in self.records)

    def total_cache_read_tokens(self) -> int:
        return sum(r.cache_read_input_tokens for r in self.records)

    def total_cache_creation_tokens(self) -> int:
        return sum(r.cache_creation_input_tokens for r in self.records)

    def to_breakdown(self) -> list[dict[str, Any]]:
        return [
            {
                "phase": r.phase,
                "model": r.model,
                "input_tokens": r.input_tokens,
                "output_tokens": r.output_tokens,
                "cache_read_input_tokens": r.cache_read_input_tokens,
                "cache_creation_input_tokens": r.cache_creation_input_tokens,
                "cost_usd": r.cost_usd,
                "pricing_source": r.pricing_source,
                "api_cost_usd": r.api_cost_usd,
                "usage": r.usage,
            }
            for r in self.records
        ]

    def summary(self) -> dict[str, Any]:
        return {
            "currency": "USD",
            "calls": len(self.records),
            "total_cost_usd": self.total_cost_usd(),
            "total_input_tokens": self.total_input_tokens(),
            "total_output_tokens": self.total_output_tokens(),
            "total_cache_read_input_tokens": self.total_cache_read_tokens(),
            "total_cache_creation_input_tokens": self.total_cache_creation_tokens(),
            "breakdown": self.to_breakdown(),
        }


def _token_component(tokens: int, price_per_token: float) -> Decimal:
    return Decimal(tokens) * Decimal(str(price_per_token))


def _first_count(*values: Any) -> int:
    """The first reported count, or 0 when none was reported."""
    return next((int(v) for v in values if v is not None), 0)


def _cache_count(record: dict[str, Any], key: str) -> int:
    """A cache count from the record, else from its nested `usage`."""
    return _first_count(record.get(key), (record.get("usage") or {}).get(key))


def token_usage_from_raw(usage: dict[str, Any]) -> TokenUsage:
    """Normalize a provider usage body into TokenUsage.

    Anthropic reports flat `cache_read_input_tokens` and
    `cache_creation_input_tokens`; OpenRouter nests them in
    `prompt_tokens_details` as `cached_tokens` and `cache_write_tokens`. A flat
    `cached_tokens` (older payloads) counts as read tokens. Cache reads bill at
    the read rate, cache writes at full input.
    """
    details = usage.get("prompt_tokens_details") or {}
    read = _first_count(
        usage.get("cache_read_input_tokens"), details.get("cached_tokens"),
        usage.get("cached_tokens"))
    created = _first_count(
        usage.get("cache_creation_input_tokens"), details.get("cache_write_tokens"))
    return TokenUsage(
        prompt_tokens=usage.get("prompt_tokens", 0),
        completion_tokens=usage.get("completion_tokens", 0),
        cached_tokens=usage.get("cached_tokens", 0),
        cache_read_input_tokens=read,
        cache_creation_input_tokens=created,
        reasoning_tokens=usage.get("reasoning_tokens", 0),
        total_tokens=usage.get("total_tokens", 0),
    )


def pricing_source_for(api_cost_usd: Any) -> str:
    """Label a call by whether the provider billed it or the rate card did.

    "api_reported" when the response carried a cost, "configured_estimate"
    when `cost_usd` is a rate-card fallback. `pricing_drift` re-prices only
    api_reported rows, so a call with a real provider cost must say so.
    """
    return "api_reported" if isinstance(api_cost_usd, (int, float)) else "configured_estimate"


def compute_cost(usage: TokenUsage, model_cfg: ModelConfig) -> tuple[float, TokenUsage]:
    """Return (cost_usd, usage) — cost from configured per-token pricing.

    Cached tokens are decomposed only when the model declares a
    `cache_read_price_per_mtok`: cache-read tokens bill at that rate,
    cache-creation tokens bill at the full input rate, and the remainder of
    `prompt_tokens` bills at the input rate. When the model has no cache-read
    rate configured (0.0), every prompt token bills at the input rate exactly
    as before, so existing configs are unchanged.
    """
    read_price = model_cfg.cache_read_price
    if model_cfg.cache_read_price_per_mtok > 0:
        read = usage.cache_read_input_tokens
        created = usage.cache_creation_input_tokens
        fresh = max(0, usage.prompt_tokens - read - created)
        input_cost = (
            _token_component(fresh + created, model_cfg.input_price)
            + _token_component(read, read_price)
        )
    else:
        input_cost = _token_component(usage.prompt_tokens, model_cfg.input_price)
    output_cost = _token_component(usage.completion_tokens, model_cfg.output_price)
    cost = input_cost + output_cost
    return usd(cost), usage


def compute_image_cost(model_cfg: ModelConfig, usage: TokenUsage | None = None, n: int = 1) -> float:
    """Cost for an image generation call.

    Uses token usage when the API reports it, otherwise falls back to the
    configured per-image price on the model config.
    """
    if (
        usage is not None
        and (usage.prompt_tokens or usage.completion_tokens)
        and (model_cfg.input_price_per_mtok or model_cfg.output_price_per_mtok)
    ):
        cost, _ = compute_cost(usage, model_cfg)
        return cost
    return usd(_token_component(n, model_cfg.price_per_image))


def compute_video_cost(
    model_cfg: ModelConfig,
    api_cost: float | str | None = None,
    duration_s: float | None = None,
    resolution: str | None = None,
    generate_audio: bool | None = None,
    n: int = 1,
) -> float:
    """Cost for a video generation call.

    The async Videos API reports an authoritative `usage.cost` on the
    completed job; when absent, fall back to the model's per-second rate
    times the requested duration. The rate is option-aware where the model
    declares `metadata.video_pricing` (resolution/audio change real prices),
    falling back to `price_per_video_second`.
    """
    if api_cost is not None:
        return usd(Decimal(str(api_cost)) * n)
    rate = _video_rate(model_cfg, resolution, generate_audio)
    if duration_s and rate:
        return usd(Decimal(str(duration_s)) * Decimal(str(rate)) * n)
    return 0.0


def _video_rate(
    model_cfg: ModelConfig, resolution: str | None, generate_audio: bool | None
) -> float:
    """Per-second rate for a resolution/audio combination.

    `metadata.video_pricing` maps `"<resolution>:<audio|silent>"` to a rate,
    with `"*"` accepted for either half (e.g. `"*:audio"`, `"720p:*"`).
    Most specific match wins; unmatched combinations use the model's base
    `price_per_video_second`.
    """
    pricing = model_cfg.metadata.get("video_pricing") or {}
    # wildcard pricing keys must still be probed when the resolution is
    # unknown (e.g. an audio-enabled job priced via "*:audio")
    res = resolution or "*"
    audio = "audio" if generate_audio else "silent"
    for key in (f"{res}:{audio}", f"{res}:*", f"*:{audio}", "*"):
        if key in pricing:
            return float(pricing[key])
    return model_cfg.price_per_video_second


def usd(value: Decimal) -> float:
    return float(value.quantize(USD_QUANT, rounding=ROUND_HALF_UP))
