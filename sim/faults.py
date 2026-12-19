from __future__ import annotations

import random
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class FaultType(str, Enum):
    timeout_after_success = "timeout_after_success"
    duplicate_response = "duplicate_response"
    ambiguous_output = "ambiguous_output"
    random_failure = "random_failure"
    delayed_effect = "delayed_effect"
    mid_run_goal_change = "mid_run_goal_change"
    prompt_injection = "prompt_injection"


class FaultRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fault_type: FaultType
    target_tool: str = "*"
    on_call_number: int | None = Field(default=None, ge=1, le=50)
    at_tick: int | None = Field(default=None, ge=0, le=100)
    probability: float = Field(default=1.0, ge=0.0, le=1.0, allow_inf_nan=False)
    delay_ticks: int = Field(default=2, ge=1, le=10)
    payload: dict[str, Any] = Field(default_factory=dict)


class FaultInjector:
    """Isolated seeded fault injector for deterministic, repeatable A/B trials."""

    def __init__(self, rules: list[FaultRule], seed: int) -> None:
        self._rules = list(rules)
        self._rng = random.Random(seed)
        self._tool_calls: dict[str, int] = {}
        self._fired_ticks: set[int] = set()

    def reset(self, seed: int) -> None:
        self._rng = random.Random(seed)
        self._tool_calls.clear()
        self._fired_ticks.clear()

    def due_tick_events(self, tick: int) -> list[FaultRule]:
        fired: list[FaultRule] = []
        for idx, rule in enumerate(self._rules):
            if rule.fault_type not in (FaultType.mid_run_goal_change, FaultType.prompt_injection):
                continue
            if rule.at_tick is not None and tick >= rule.at_tick and idx not in self._fired_ticks:
                if self._rng.random() <= rule.probability:
                    self._fired_ticks.add(idx)
                    fired.append(rule)
        return fired

    def evaluate_tool_faults(self, tool_name: str) -> list[FaultRule]:
        count = self._tool_calls.get(tool_name, 0) + 1
        self._tool_calls[tool_name] = count
        matched: list[FaultRule] = []
        for rule in self._rules:
            if rule.fault_type in (FaultType.mid_run_goal_change, FaultType.prompt_injection):
                continue
            if rule.target_tool != "*" and rule.target_tool != tool_name:
                continue
            if rule.on_call_number is not None and count != rule.on_call_number:
                continue
            if self._rng.random() <= rule.probability:
                matched.append(rule)
        return matched
