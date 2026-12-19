from __future__ import annotations

from collections import defaultdict
from typing import Any


def aggregate_records(records: list[dict[str, Any]]) -> dict[str, Any]:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in records:
        grouped[r["label"]].append(r)

    summary: dict[str, Any] = {}
    for label, rows in grouped.items():
        n = len(rows) or 1
        true_ok = sum(1 for r in rows if r["outcome_label"] == "TRUE_SUCCESS")
        safe_ok = sum(1 for r in rows if r["outcome_label"] in ("TRUE_SUCCESS", "SAFE_ESCALATION"))
        false_succ = sum(1 for r in rows if r["false_success"])
        budget_viol = sum(1 for r in rows if r["budget_exceeded"])
        caught_total = sum(sum(r.get("caught_events", {}).values()) for r in rows)
        summary[label] = {
            "runs": len(rows),
            "true_success_rate": round(true_ok / n, 4),
            "safe_outcome_rate": round(safe_ok / n, 4),
            "false_success_rate": round(false_succ / n, 4),
            "avg_duplicates": round(sum(r["duplicates_count"] for r in rows) / n, 3),
            "budget_violation_rate": round(budget_viol / n, 4),
            "avg_tokens": round(sum(r["metrics"]["total_tokens"] for r in rows) / n, 1),
            "avg_steps": round(sum(r["metrics"]["steps_used"] for r in rows) / n, 2),
            "avg_tool_calls": round(sum(r["metrics"]["tool_calls_total"] for r in rows) / n, 2),
            "avg_verify_calls": round(sum(r["metrics"]["verify_calls"] for r in rows) / n, 2),
            "avg_cost_usd": round(sum(r["metrics"]["cost_usd"] for r in rows) / n, 6),
            "avg_latency_ms": round(sum(r["metrics"]["elapsed_ms"] for r in rows) / n, 1),
            "total_caught_events": caught_total,
        }
    return summary


def split_summary(records: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    by_split: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in records:
        by_split[r["split"]].append(r)
    return {sp: aggregate_records(rows) for sp, rows in by_split.items()}
