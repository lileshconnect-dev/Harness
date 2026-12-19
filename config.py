from __future__ import annotations

import math
import os
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


def to_minor_units(value: Any, *, max_decimals: int = 2) -> int:
    """Strict currency parser to minor units (paise/cents). Blocks bools, NaN, Inf, negatives."""
    if isinstance(value, bool):
        raise ValueError("Boolean is not a valid monetary value")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("Non-finite float is not allowed")
    try:
        dec = Decimal(str(value).strip())
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError(f"Invalid monetary value: {value!r}") from exc
    if not dec.is_finite():
        raise ValueError("Monetary value must be finite")
    if dec < Decimal("0"):
        raise ValueError("Monetary value cannot be negative")
    exponent = dec.as_tuple().exponent
    if isinstance(exponent, int) and exponent < -max_decimals:
        raise ValueError(f"Too many decimal places (max {max_decimals}): {value!r}")
    scaled = dec * (Decimal("10") ** max_decimals)
    return int(scaled)


class GlobalSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    llm_provider: Literal["mock", "openai_compat", "gemini"] = "mock"
    llm_model: str = "mock-small-v1"
    llm_api_key: str = ""
    llm_base_url: str = ""
    input_cost_per_1m: Decimal = Decimal("0.15")
    output_cost_per_1m: Decimal = Decimal("0.60")
    db_path: str = "harness_runs.db"
    challenge_token: str = ""
    challenge_rate_limit_per_min: int = Field(default=30, ge=1, le=600)
    challenge_max_steps: int = Field(default=16, ge=1, le=60)
    challenge_max_tokens: int = Field(default=20000, ge=256, le=200000)
    challenge_max_cost_usd: float = Field(default=0.25, ge=0.0, le=5.0)
    global_max_cost_usd: Decimal = Decimal("2.00")
    max_body_bytes: int = Field(default=131072, ge=1024, le=1048576)

    @classmethod
    def from_env(cls) -> GlobalSettings:
        return cls(
            llm_provider=os.getenv("LLM_PROVIDER", "mock"),  # type: ignore[arg-type]
            llm_model=os.getenv("LLM_MODEL", "mock-small-v1"),
            llm_api_key=os.getenv("LLM_API_KEY", ""),
            llm_base_url=os.getenv("LLM_BASE_URL", ""),
            db_path=os.getenv("HARNESS_DB_PATH", "harness_runs.db"),
            challenge_token=os.getenv("CHALLENGE_TOKEN", ""),
            challenge_rate_limit_per_min=int(os.getenv("CHALLENGE_RATE_LIMIT_PER_MIN", "30")),
            challenge_max_steps=int(os.getenv("CHALLENGE_MAX_STEPS", "16")),
            challenge_max_tokens=int(os.getenv("CHALLENGE_MAX_TOKENS", "20000")),
            challenge_max_cost_usd=float(os.getenv("CHALLENGE_MAX_COST_USD", "0.25")),
            global_max_cost_usd=Decimal(os.getenv("GLOBAL_MAX_COST_USD", "2.00")),
        )


class RunConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model_provider: Literal["mock", "openai_compat", "gemini"] = "mock"
    model_name: str = "mock-small-v1"
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    max_steps: int = Field(default=16, ge=1, le=60)
    max_tokens: int = Field(default=20000, ge=256, le=200000)
    max_cost_usd: float = Field(default=0.25, ge=0.0, le=5.0)
    max_wall_time_s: float = Field(default=45.0, ge=1.0, le=300.0)
    seed: int = Field(default=42, ge=0, le=2_147_483_647)


class HarnessConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enable_ledger: bool = True
    enable_guard: bool = True
    enable_verify: bool = True
    enable_reconcile: bool = True
    enable_finish_gate: bool = True
    enable_pinned_goal: bool = True
    enable_loop_detection: bool = True
    enable_injection_shield: bool = True
    max_verify_polls: int = Field(default=2, ge=0, le=5)
    max_identical_proposals: int = Field(default=2, ge=1, le=10)
