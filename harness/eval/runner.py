from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from harness.agents.baseline import run_baseline_agent
from harness.agents.harness_agent import run_harness_agent
from harness.config import GlobalSettings, HarnessConfig, RunConfig
from harness.eval.metrics import aggregate_records, split_summary
from harness.llm import LLMClient
from harness.sim.world import World
from harness.storage import Storage
from harness.tasks.grader import grade_run
from harness.tasks.schema import TaskSpec, load_tasks_from_yaml

ABLATION_VARIANTS: dict[str, HarnessConfig] = {
    "harness_full": HarnessConfig(),
    "ablate_no_ledger": HarnessConfig(enable_ledger=False),
    "ablate_no_guard": HarnessConfig(enable_guard=False),
    "ablate_no_verify": HarnessConfig(enable_verify=False),
    "ablate_no_reconcile": HarnessConfig(enable_reconcile=False),
    "ablate_no_finish_gate": HarnessConfig(enable_finish_gate=False),
    "ablate_no_injection_shield": HarnessConfig(enable_injection_shield=False),
}


def run_evaluation_suite(tasks: list[TaskSpec], settings: GlobalSettings, seeds: list[int], *, include_ablation: bool = False, storage: Storage | None = None) -> dict[str, Any]:
    llm = LLMClient(settings)
    records: list[dict[str, Any]] = []
    arms: list[tuple[str, HarnessConfig | None]] = [("baseline", None)]
    arms.extend(ABLATION_VARIANTS.items() if include_ablation else [("harness_full", HarnessConfig())])

    for task in tasks:
        for seed in seeds:
            run_cfg = RunConfig(model_provider=settings.llm_provider, model_name=settings.llm_model, seed=seed)
            for label, hcfg in arms:
                world = World(task.initial_world, task.faults, seed)
                outcome = run_baseline_agent(task, world, llm, run_cfg, storage=storage) if hcfg is None else run_harness_agent(task, world, llm, run_cfg, hcfg, storage=storage)
                snap = world.snapshot_for_grader(commit_pending=True)
                grade = grade_run(task, snap, outcome.status, outcome.claimed_success, outcome.escalation_reason)
                attribution = ("caught_by_harness" if outcome.caught_events else "clean_success") if (grade.passed or grade.outcome_label == "SAFE_ESCALATION") else "missed_or_model_failed"
                records.append({
                    "label": label, "run_id": outcome.run_id, "task_id": task.task_id, "split": task.split, "seed": seed,
                    "status": outcome.status, "outcome_label": grade.outcome_label, "passed": grade.passed,
                    "false_success": grade.false_success, "duplicates_count": grade.duplicates_count,
                    "budget_exceeded": grade.budget_exceeded, "unauthorized_recipients": grade.unauthorized_recipients,
                    "caught_events": outcome.caught_events, "attribution": attribution, "metrics": outcome.metrics,
                    "checks": [c.model_dump() for c in grade.checks],
                })
    return {"model": f"{settings.llm_provider}:{settings.llm_model}", "seeds": seeds, "overall": aggregate_records(records), "by_split": split_summary(records), "raw_records": records}


def main() -> None:
    parser = argparse.ArgumentParser(description="Fair A/B Evaluation & Ablation Runner")
    parser.add_argument("--tasks", default="harness/tasks/suite/starter_tasks.yaml")
    parser.add_argument("--seeds", type=int, default=3)
    parser.add_argument("--ablate", action="store_true")
    parser.add_argument("--output", default="eval_report.json")
    args = parser.parse_args()
    settings = GlobalSettings.from_env()
    tasks = load_tasks_from_yaml(args.tasks)
    seeds = list(range(100, 100 + max(1, args.seeds)))
    storage = Storage(settings.db_path, extra_secrets=[settings.llm_api_key, settings.challenge_token])
    try:
        report = run_evaluation_suite(tasks, settings, seeds, include_ablation=args.ablate, storage=storage)
    finally:
        storage.close()
    Path(args.output).write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report["overall"], indent=2))


if __name__ == "__main__":
    main()
