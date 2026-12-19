from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from harness.security import canonical_json, sha256_hex


class ActionStatus(str, Enum):
    EXECUTING = "executing"
    SUCCEEDED = "succeeded"
    UNKNOWN = "unknown"
    FAILED_DEFINITE = "failed_definite"
    CANCELLED = "cancelled"
    BLOCKED = "blocked"


@dataclass
class LedgerEntry:
    action_key: str
    tool_name: str
    resource_scope: str
    normalized_args: dict[str, Any]
    status: ActionStatus
    cost_minor: int
    goal_revision: int
    attempts: int = 1
    evidence: dict[str, Any] = field(default_factory=dict)
    verified: bool = False


class ActionLedger:
    """Write-ahead action ledger with semantic idempotency, scope locks, and reserved budget."""

    def __init__(self) -> None:
        self.entries: dict[str, LedgerEntry] = {}
        self.active_scopes: dict[str, str] = {}
        self.tool_call_counts: dict[str, int] = {}
        self.spent_minor: int = 0
        self.reserved_unknown_minor: int = 0

    @staticmethod
    def compute_action_key(task_id: str, tool_name: str, semantic_args: dict[str, Any]) -> str:
        return sha256_hex(f"{task_id}:{tool_name}:{canonical_json(semantic_args)}")

    def find_existing(self, action_key: str) -> LedgerEntry | None:
        return self.entries.get(action_key)

    def find_scope_conflict(self, resource_scope: str, action_key: str) -> LedgerEntry | None:
        holder_key = self.active_scopes.get(resource_scope)
        if not holder_key or holder_key == action_key:
            return None
        holder = self.entries.get(holder_key)
        if holder and holder.status in (ActionStatus.EXECUTING, ActionStatus.UNKNOWN, ActionStatus.SUCCEEDED):
            return holder
        return None

    def begin_action(
        self,
        action_key: str,
        tool_name: str,
        resource_scope: str,
        normalized_args: dict[str, Any],
        cost_minor: int,
        goal_revision: int,
    ) -> LedgerEntry:
        existing = self.entries.get(action_key)
        if existing:
            existing.attempts += 1
            existing.status = ActionStatus.EXECUTING
            entry = existing
        else:
            entry = LedgerEntry(
                action_key=action_key,
                tool_name=tool_name,
                resource_scope=resource_scope,
                normalized_args=dict(normalized_args),
                status=ActionStatus.EXECUTING,
                cost_minor=cost_minor,
                goal_revision=goal_revision,
            )
            self.entries[action_key] = entry
        self.active_scopes[resource_scope] = action_key
        self.reserved_unknown_minor += cost_minor
        self.tool_call_counts[tool_name] = self.tool_call_counts.get(tool_name, 0) + 1
        return entry

    def mark_unknown(self, action_key: str) -> None:
        entry = self.entries[action_key]
        entry.status = ActionStatus.UNKNOWN
        entry.verified = False

    def mark_verified_succeeded(self, action_key: str, evidence: dict[str, Any], goal_revision: int) -> None:
        entry = self.entries[action_key]
        if entry.status in (ActionStatus.EXECUTING, ActionStatus.UNKNOWN):
            self.reserved_unknown_minor = max(0, self.reserved_unknown_minor - entry.cost_minor)
            self.spent_minor += entry.cost_minor
        entry.status = ActionStatus.SUCCEEDED
        entry.verified = True
        entry.evidence = dict(evidence)
        entry.goal_revision = goal_revision
        self.active_scopes[entry.resource_scope] = action_key

        if entry.tool_name == "cancel_booking":
            hall_id = entry.normalized_args["hall_id"]
            target_date = entry.normalized_args["date"]
            for other in self.entries.values():
                if (
                    other.tool_name == "book_hall"
                    and other.normalized_args.get("hall_id") == hall_id
                    and other.normalized_args.get("date") == target_date
                    and other.status == ActionStatus.SUCCEEDED
                ):
                    other.status = ActionStatus.CANCELLED
                    self.spent_minor = max(0, self.spent_minor - other.cost_minor)
                    if self.active_scopes.get(other.resource_scope) == other.action_key:
                        del self.active_scopes[other.resource_scope]

    def mark_definite_failure(self, action_key: str) -> None:
        entry = self.entries[action_key]
        if entry.status in (ActionStatus.EXECUTING, ActionStatus.UNKNOWN):
            self.reserved_unknown_minor = max(0, self.reserved_unknown_minor - entry.cost_minor)
        entry.status = ActionStatus.FAILED_DEFINITE
        if self.active_scopes.get(entry.resource_scope) == action_key:
            del self.active_scopes[entry.resource_scope]

    def unknown_entries(self) -> list[LedgerEntry]:
        return [e for e in self.entries.values() if e.status == ActionStatus.UNKNOWN]

    def active_bookings(self) -> list[LedgerEntry]:
        return [e for e in self.entries.values() if e.tool_name == "book_hall" and e.status == ActionStatus.SUCCEEDED]

    def invalidate_stale_evidence(self, new_goal_revision: int, new_date: str | None) -> None:
        if not new_date:
            return
        for entry in self.entries.values():
            if entry.tool_name in ("book_hall", "add_calendar_event") and entry.status == ActionStatus.SUCCEEDED:
                if entry.normalized_args.get("date") != new_date:
                    entry.verified = False
