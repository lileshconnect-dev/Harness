from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Any

from harness.core.ledger import ActionLedger
from harness.llm import BudgetMeter
from harness.security import canonical_json, sha256_hex
from harness.sim.domain_tools import ToolExecutor


@dataclass
class GoalState:
    task_id: str
    goal_text: str
    target_hall_id: str | None
    target_date: str | None
    requires_calendar: bool
    confirmed_speakers: list[str] = field(default_factory=list)
    goal_revision: int = 0
    seen_update_ids: set[str] = field(default_factory=set)


class StateReconciler:
    def __init__(
        self,
        goal_state: GoalState,
        executor: ToolExecutor,
        ledger: ActionLedger,
        meter: BudgetMeter,
        max_identical_proposals: int = 2,
    ) -> None:
        self.goal_state = goal_state
        self.executor = executor
        self.ledger = ledger
        self.meter = meter
        self.max_identical_proposals = max_identical_proposals
        self._proposal_counts: dict[str, int] = {}
        self._recent_hashes: deque[str] = deque(maxlen=6)

    def sync_trusted_updates(self) -> list[dict[str, Any]]:
        if "get_trusted_updates" not in self.executor.allowed_tools:
            return []
        self.meter.tool_calls_total += 1
        self.meter.reconcile_calls += 1
        res = self.executor.execute("get_trusted_updates", {}, bypass_faults=True)
        if res.status != "ok" or not isinstance(res.public_data, dict):
            return []

        changed: list[dict[str, Any]] = []
        speakers = res.public_data.get("confirmed_speakers")
        if isinstance(speakers, list):
            self.goal_state.confirmed_speakers = [str(s).lower() for s in speakers]

        for upd in res.public_data.get("trusted_updates", []):
            uid = str(upd.get("update_id", ""))
            if uid in self.goal_state.seen_update_ids:
                continue
            self.goal_state.seen_update_ids.add(uid)
            self.goal_state.goal_revision += 1
            if upd.get("new_date"):
                self.goal_state.target_date = str(upd["new_date"])
                self.ledger.invalidate_stale_evidence(self.goal_state.goal_revision, self.goal_state.target_date)
            changed.append(upd)
        return changed

    def record_and_check_loop(self, tool_name: str, args: dict[str, Any]) -> bool:
        h = sha256_hex(f"{tool_name}:{canonical_json(args)}")
        self._proposal_counts[h] = self._proposal_counts.get(h, 0) + 1
        self._recent_hashes.append(h)
        if self._proposal_counts[h] > self.max_identical_proposals:
            return True
        if len(self._recent_hashes) >= 4:
            seq = list(self._recent_hashes)
            if seq[-1] == seq[-3] and seq[-2] == seq[-4] and seq[-1] != seq[-2]:
                return True
        return False
