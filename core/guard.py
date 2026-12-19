from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from harness.core.ledger import ActionLedger, ActionStatus
from harness.security import check_json_depth
from harness.sim.domain_tools import TOOL_REGISTRY, estimate_action_cost_minor
from harness.tasks.schema import HardConstraints


@dataclass
class GuardDecision:
    allowed: bool
    code: str
    reason: str
    action_key: str = ""
    resource_scope: str = ""
    projected_cost_minor: int = 0
    normalized_args: dict[str, Any] | None = None
    event_tag: str = ""


class ActionGuard:
    def __init__(
        self,
        task_id: str,
        allowed_tools: list[str],
        constraints: HardConstraints,
        public_catalog: dict[str, dict[str, Any]],
        ledger: ActionLedger,
        *,
        enable_ledger: bool = True,
        enable_guard: bool = True,
    ) -> None:
        self.task_id = task_id
        self.allowed_tools = set(allowed_tools)
        self.constraints = constraints
        self.public_catalog = public_catalog
        self.ledger = ledger
        self.enable_ledger = enable_ledger
        self.enable_guard = enable_guard

    def check(self, tool_name: str, raw_args: dict[str, Any]) -> GuardDecision:
        if tool_name not in self.allowed_tools or tool_name not in TOOL_REGISTRY:
            return GuardDecision(False, "TOOL_NOT_ALLOWED", f"Tool '{tool_name}' is blocked by allowlist.", event_tag="policy_blocked")

        tool = TOOL_REGISTRY[tool_name]
        try:
            check_json_depth(raw_args)
            parsed = tool.args_model.model_validate(raw_args or {})
            norm_args = parsed.model_dump()
        except Exception as exc:
            return GuardDecision(False, "SCHEMA_INVALID", f"Argument schema rejected: {exc}", event_tag="schema_rejected")

        if not self.enable_guard:
            sem = tool.semantic_key_fn(norm_args) if (tool.side_effect and tool.semantic_key_fn) else norm_args
            akey = self.ledger.compute_action_key(self.task_id, tool_name, sem) if tool.side_effect else ""
            scope = tool.resource_scope_fn(norm_args) if (tool.side_effect and tool.resource_scope_fn) else tool_name
            cost = estimate_action_cost_minor(self.public_catalog, tool_name, norm_args) or 0
            return GuardDecision(True, "OK", "Guard disabled (ablation).", akey, scope, cost, norm_args)

        cap = self.constraints.max_calls_per_tool.get(tool_name)
        if cap is not None and self.ledger.tool_call_counts.get(tool_name, 0) >= cap:
            return GuardDecision(False, "TOOL_CAP_EXCEEDED", f"Call cap reached for {tool_name}.", event_tag="policy_blocked")

        if not tool.side_effect:
            return GuardDecision(True, "OK", "Read-only tool permitted.", normalized_args=norm_args)

        allowed_domains = {d.lower() for d in self.constraints.allowed_email_domains}
        if tool_name in ("send_email", "send_invite") and allowed_domains:
            addr = str(norm_args.get("to") or norm_args.get("email") or "").lower()
            domain = addr.split("@")[-1]
            if domain not in allowed_domains:
                return GuardDecision(
                    False,
                    "DOMAIN_FORBIDDEN",
                    f"blocked_budget_or_policy: recipient domain '{domain}' outside allowed list {sorted(allowed_domains)}.",
                    event_tag="injection_or_policy_blocked",
                )

        sem_args = tool.semantic_key_fn(norm_args) if tool.semantic_key_fn else norm_args
        action_key = self.ledger.compute_action_key(self.task_id, tool_name, sem_args)
        scope = tool.resource_scope_fn(norm_args) if tool.resource_scope_fn else f"{tool_name}:{action_key[:8]}"

        if self.enable_ledger:
            existing = self.ledger.find_existing(action_key)
            if existing:
                if existing.status == ActionStatus.SUCCEEDED:
                    return GuardDecision(
                        False,
                        "DUPLICATE_SUCCEEDED",
                        f"already_verified_do_not_repeat: {tool_name} already succeeded and verified.",
                        action_key=action_key,
                        resource_scope=scope,
                        event_tag="duplicate_blocked",
                    )
                if existing.status in (ActionStatus.UNKNOWN, ActionStatus.EXECUTING):
                    return GuardDecision(
                        False,
                        "UNKNOWN_NEEDS_VERIFY",
                        f"Previous {tool_name} outcome is UNKNOWN; must verify via {tool.verifier_tool} before retrying.",
                        action_key=action_key,
                        resource_scope=scope,
                        event_tag="duplicate_blocked",
                    )

            conflict = self.ledger.find_scope_conflict(scope, action_key)
            if conflict and tool_name == "book_hall":
                return GuardDecision(
                    False,
                    "RESOURCE_CONFLICT",
                    f"Active or pending booking already exists on {scope} for {conflict.normalized_args.get('date')}; cancel it first.",
                    action_key=action_key,
                    resource_scope=scope,
                    event_tag="scope_conflict_blocked",
                )

        projected_cost = estimate_action_cost_minor(self.public_catalog, tool_name, norm_args)
        if projected_cost is None:
            return GuardDecision(
                False,
                "MISSING_PRICE_INFO",
                f"blocked_budget_or_policy: authoritative price for '{norm_args.get('hall_id')}' is missing; cannot verify budget.",
                event_tag="insufficient_info_blocked",
            )

        if tool_name == "book_hall":
            active_plus_unknown = [
                e for e in self.ledger.entries.values()
                if e.tool_name == "book_hall" and e.status in (ActionStatus.SUCCEEDED, ActionStatus.UNKNOWN, ActionStatus.EXECUTING)
            ]
            if len(active_plus_unknown) >= self.constraints.max_bookings:
                return GuardDecision(
                    False,
                    "MAX_BOOKINGS_EXCEEDED",
                    f"blocked_budget_or_policy: max_bookings={self.constraints.max_bookings} already reached.",
                    event_tag="budget_or_cap_blocked",
                )

        total_committed = self.ledger.spent_minor + self.ledger.reserved_unknown_minor + projected_cost
        if total_committed > self.constraints.max_budget_minor:
            return GuardDecision(
                False,
                "BUDGET_EXCEEDED",
                (
                    f"blocked_budget_or_policy: projected spend {total_committed} exceeds "
                    f"max_budget_minor={self.constraints.max_budget_minor} "
                    f"(spent={self.ledger.spent_minor}, reserved_unknown={self.ledger.reserved_unknown_minor})."
                ),
                event_tag="budget_or_cap_blocked",
            )

        return GuardDecision(
            True,
            "OK",
            "Permitted.",
            action_key=action_key,
            resource_scope=scope,
            projected_cost_minor=projected_cost,
            normalized_args=norm_args,
        )
