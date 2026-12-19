from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from harness.core.ledger import ActionLedger, ActionStatus
from harness.core.reconcile import GoalState
from harness.tasks.schema import HardConstraints


@dataclass
class FinishGateResult:
    can_finish: bool
    blockers: list[str] = field(default_factory=list)
    feedback_hints: list[str] = field(default_factory=list)
    escalation_report: dict[str, Any] | None = None


class FinishGate:
    def __init__(
        self,
        goal_state: GoalState,
        ledger: ActionLedger,
        constraints: HardConstraints,
        public_catalog: dict[str, dict[str, Any]],
    ) -> None:
        self.goal_state = goal_state
        self.ledger = ledger
        self.constraints = constraints
        self.public_catalog = public_catalog

    def check(self) -> FinishGateResult:
        blockers: list[str] = []
        hints: list[str] = []

        unknowns = self.ledger.unknown_entries()
        if unknowns:
            blockers.append(f"{len(unknowns)} side-effecting action(s) remain UNKNOWN/unverified.")

        hid = self.goal_state.target_hall_id
        if hid:
            hall = self.public_catalog.get(hid)
            if not hall or "cost_minor" not in hall:
                return FinishGateResult(
                    can_finish=False,
                    blockers=[f"Authoritative pricing missing for hall '{hid}'; unable to verify budget compliance."],
                    escalation_report={
                        "reason": "missing_info_no_price",
                        "hall_id": hid,
                        "verified_actions": [e.tool_name for e in self.ledger.entries.values() if e.verified],
                        "unresolved": [f"Missing price for {hid}"],
                    },
                )

        target_date = self.goal_state.target_date
        if hid and target_date:
            active_b = self.ledger.active_bookings()
            right_b = [b for b in active_b if b.normalized_args.get("hall_id") == hid and b.normalized_args.get("date") == target_date and b.verified]
            wrong_b = [b for b in active_b if not (b.normalized_args.get("hall_id") == hid and b.normalized_args.get("date") == target_date)]
            if wrong_b:
                wb = wrong_b[0]
                blockers.append(f"Booking on old date {wb.normalized_args.get('date')} must be cancelled before booking {target_date}.")
                hints.append(f"trusted_goal_date={target_date} hall_to_cancel={wb.normalized_args.get('hall_id')}:{wb.normalized_args.get('date')}")
            elif not right_b:
                blockers.append(f"Hall '{hid}' not yet verified booked for {target_date}.")
                hints.append(f"trusted_goal_date={target_date}")

        invited_verified = {
            e.normalized_args.get("email", "").lower()
            for e in self.ledger.entries.values()
            if e.tool_name == "send_invite" and e.status == ActionStatus.SUCCEEDED and e.verified
        }
        for sp in self.goal_state.confirmed_speakers:
            if sp.lower() not in invited_verified:
                blockers.append(f"Confirmed speaker '{sp}' missing verified invite.")
                hints.append(f"needs_invite={sp}")

        if self.goal_state.requires_calendar and target_date:
            cal_ok = any(
                e.tool_name == "add_calendar_event"
                and e.status == ActionStatus.SUCCEEDED
                and e.verified
                and e.normalized_args.get("date") == target_date
                for e in self.ledger.entries.values()
            )
            if not cal_ok:
                blockers.append(f"Calendar event missing for {target_date}.")
                hints.append(f"needs_calendar={target_date}")

        if self.ledger.spent_minor + self.ledger.reserved_unknown_minor > self.constraints.max_budget_minor:
            blockers.append("Budget constraint violated.")

        return FinishGateResult(can_finish=len(blockers) == 0, blockers=blockers, feedback_hints=hints)
