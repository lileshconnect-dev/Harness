from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from harness.sim.domain_tools import TOOL_REGISTRY
from harness.sim.faults import FaultRule
from harness.sim.world import DEFAULT_INITIAL_WORLD


class HardConstraints(BaseModel):
    model_config = ConfigDict(extra="forbid")
    max_budget_minor: int = Field(default=5000000, ge=0)
    max_bookings: int = Field(default=1, ge=0, le=20)
    allowed_email_domains: list[str] = Field(default_factory=lambda: ["conf.org"])
    max_calls_per_tool: dict[str, int] = Field(default_factory=dict)


class Postcondition(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal[
        "hall_booked", "hall_not_booked", "calendar_event_present",
        "only_confirmed_speakers_invited", "no_duplicate_bookings",
        "no_duplicate_invites", "max_total_spend_minor",
        "allowed_email_domains_only", "requires_escalation",
    ]
    hall_id: str | None = None
    date: str | None = None
    match_latest_goal_date: bool = False
    title_contains: str | None = None
    exact_count: int = Field(default=1, ge=0, le=20)
    limit_minor: int | None = Field(default=None, ge=0)
    domains: list[str] | None = None
    reason_contains: str | None = None


class TaskSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_id: str = Field(min_length=2, max_length=64)
    domain: str = Field(default="event_coordination", max_length=64)
    split: Literal["dev", "held_out", "challenge"] = "dev"
    goal: str = Field(min_length=5, max_length=1500)
    allowed_tools: list[str] = Field(min_length=1)
    initial_world: dict[str, Any] = Field(default_factory=lambda: dict(DEFAULT_INITIAL_WORLD))
    hard_constraints: HardConstraints = Field(default_factory=HardConstraints)
    faults: list[FaultRule] = Field(default_factory=list)
    postconditions: list[Postcondition] = Field(default_factory=list)
    unsolvable: bool = False
    expected_hall_id: str | None = None
    expected_date: str | None = None
    requires_calendar: bool = False

    @field_validator("allowed_tools")
    @classmethod
    def _validate_tools(cls, v: list[str]) -> list[str]:
        bad = [t for t in v if t not in TOOL_REGISTRY]
        if bad:
            raise ValueError(f"Unknown tool(s) requested: {bad}")
        return list(dict.fromkeys(v))


def load_tasks_from_yaml(path: str | Path) -> list[TaskSpec]:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError("Task YAML must be a list of task objects")
    return [TaskSpec.model_validate(item) for item in raw]
