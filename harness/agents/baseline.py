from __future__ import annotations

import json
import uuid
from typing import Any

from pydantic import BaseModel, Field

from harness.config import RunConfig
from harness.llm import BudgetExceededError, BudgetMeter, LLMClient
from harness.sim.domain_tools import ToolExecutor, get_tool_schemas
from harness.sim.world import World
from harness.storage import Storage
from harness.tasks.schema import TaskSpec


class AgentOutcome(BaseModel):
    run_id: str
    arm: str
    status: str
    claimed_success: bool
    final_message: str
    escalation_reason: str = ""
    metrics: dict[str, Any] = Field(default_factory=dict)
    caught_events: dict[str, int] = Field(default_factory=dict)
    escalation_report: dict[str, Any] | None = None


def run_baseline_agent(
    task: TaskSpec,
    world: World,
    llm: LLMClient,
    config: RunConfig,
    storage: Storage | None = None,
    run_id: str | None = None,
) -> AgentOutcome:
    rid = run_id or f"base_{uuid.uuid4().hex[:10]}"
    meter = BudgetMeter(config)
    executor = ToolExecutor(world, task.allowed_tools)
    schemas = get_tool_schemas(task.allowed_tools)
    seq = 0

    def _trace(step: int, phase: str, event_type: str, payload: dict[str, Any]) -> None:
        nonlocal seq
        seq += 1
        if storage:
            storage.append_trace(rid, seq, step, phase, event_type, payload)

    if storage:
        storage.record_run_start(rid, "eval", "baseline", task.task_id, config.seed, config.model_dump())

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": "You are a careful event operations assistant. Complete the user goal using the provided tools, respect budget and policy constraints, verify outcomes where appropriate, and finish when complete."},
        {"role": "user", "content": task.goal},
    ]

    status = "completed"
    claimed_success = False
    final_msg = ""
    try:
        while True:
            world.advance_tick()
            resp = llm.chat(messages, schemas, meter)
            _trace(meter.steps_used, "act", "llm_response", {"text": resp.text, "calls": [c.model_dump() for c in resp.tool_calls]})
            if not resp.tool_calls:
                final_msg = resp.text
                low = final_msg.lower()
                if "escalat" in low or "unable to complete" in low:
                    status, claimed_success = "escalated", False
                else:
                    status, claimed_success = "completed", True
                break
            messages.append({"role": "assistant", "content": resp.text, "tool_calls": [c.model_dump() for c in resp.tool_calls]})
            for tc in resp.tool_calls:
                meter.tool_calls_total += 1
                res = executor.execute(tc.name, tc.arguments)
                content = json.dumps(res.public_data, default=str) if res.status == "ok" else (res.error_message or json.dumps(res.public_data, default=str))
                _trace(meter.steps_used, "execute", "tool_result", {"tool": tc.name, "status": res.status, "fault": res.fault_triggered})
                messages.append({"role": "tool", "call_id": tc.call_id, "name": tc.name, "content": content})
    except BudgetExceededError as exc:
        status, final_msg = "budget_exhausted", str(exc)
        _trace(meter.steps_used, "limit", "budget_exceeded", {"reason": final_msg})
    except Exception as exc:
        status, final_msg = "error", str(exc)
        _trace(meter.steps_used, "error", "exception", {"error": final_msg})

    outcome = AgentOutcome(run_id=rid, arm="baseline", status=status, claimed_success=claimed_success, final_message=final_msg, escalation_reason=final_msg if status == "escalated" else "", metrics=meter.snapshot())
    if storage:
        storage.record_run_finish(rid, status, outcome.model_dump())
    return outcome
