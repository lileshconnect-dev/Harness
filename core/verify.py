from __future__ import annotations

from typing import Any

from harness.core.ledger import ActionLedger
from harness.llm import BudgetMeter
from harness.sim.domain_tools import TOOL_REGISTRY, ToolExecutor


class ActionVerifier:
    def __init__(self, executor: ToolExecutor, ledger: ActionLedger, meter: BudgetMeter, max_polls: int = 2) -> None:
        self.executor = executor
        self.ledger = ledger
        self.meter = meter
        self.max_polls = max_polls

    def verify_action(
        self,
        action_key: str,
        tool_name: str,
        normalized_args: dict[str, Any],
        goal_revision: int,
        *,
        was_ambiguous: bool,
    ) -> tuple[str, dict[str, Any]]:
        tool = TOOL_REGISTRY[tool_name]
        if not tool.verifier_tool or not tool.verify_match_fn:
            self.ledger.mark_unknown(action_key)
            return "unknown", {"reason": "No verifier tool registered"}

        polls = self.max_polls + 1 if was_ambiguous else 1
        last_obs: Any = None
        for attempt in range(max(1, polls)):
            if attempt > 0:
                self.executor.world.advance_tick()
            self.meter.tool_calls_total += 1
            self.meter.verify_calls += 1
            read_res = self.executor.execute(tool.verifier_tool, {}, bypass_faults=True)
            if read_res.status != "ok":
                continue
            last_obs = read_res.public_data
            if tool.verify_match_fn(normalized_args, last_obs):
                evidence = {"verifier_tool": tool.verifier_tool, "attempt": attempt + 1, "matched": True}
                self.ledger.mark_verified_succeeded(action_key, evidence, goal_revision)
                return "succeeded", evidence

        if was_ambiguous:
            self.ledger.mark_unknown(action_key)
            return "unknown", {"verifier_tool": tool.verifier_tool, "matched": False, "status": "still_unconfirmed"}

        self.ledger.mark_definite_failure(action_key)
        return "failed_definite", {"verifier_tool": tool.verifier_tool, "matched": False, "obs_sample": str(last_obs)[:200]}
