from __future__ import annotations

import threading
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from harness.agents.baseline import run_baseline_agent
from harness.agents.harness_agent import run_harness_agent
from harness.config import GlobalSettings, HarnessConfig, RunConfig
from harness.eval.runner import run_evaluation_suite
from harness.llm import LLMClient
from harness.security import check_json_depth
from harness.sim.domain_tools import TOOL_REGISTRY, get_tool_schemas
from harness.sim.world import World
from harness.storage import Storage
from harness.tasks.grader import grade_run
from harness.tasks.schema import TaskSpec, load_tasks_from_yaml

DEFAULT_TASKS_PATH = Path("harness/tasks/suite/starter_tasks.yaml")
FRONTEND_DIR = Path(__file__).resolve().parent.parent.parent / "frontend"
STATIC_INDEX_PATH = FRONTEND_DIR / "index.html"


class _SlidingRateLimiter:
    def __init__(self, limit_per_min: int) -> None:
        self._limit = max(1, limit_per_min)
        self._buckets: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        cutoff = now - 60.0
        with self._lock:
            dq = self._buckets[key]
            while dq and dq[0] < cutoff:
                dq.popleft()
            if len(dq) >= self._limit:
                return False
            dq.append(now)
            return True


settings = GlobalSettings.from_env()
storage = Storage(settings.db_path, extra_secrets=[settings.llm_api_key, settings.challenge_token])
rate_limiter = _SlidingRateLimiter(settings.challenge_rate_limit_per_min)
llm_client = LLMClient(settings)
BUILTIN_TASKS = {t.task_id: t for t in load_tasks_from_yaml(DEFAULT_TASKS_PATH)} if DEFAULT_TASKS_PATH.exists() else {}


@asynccontextmanager
async def lifespan(_app: FastAPI):
    yield
    storage.close()


app = FastAPI(title="AI-02 Harness Full-Stack", version="3.0.0", lifespan=lifespan)
if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


@app.middleware("http")
async def security_and_body_cap_middleware(request: Request, call_next):
    if request.method in ("POST", "PUT", "PATCH"):
        cl = request.headers.get("content-length")
        if cl and cl.isdigit() and int(cl) > settings.max_body_bytes:
            return JSONResponse(status_code=413, content={"detail": "Payload too large"})
        body = await request.body()
        if len(body) > settings.max_body_bytes:
            return JSONResponse(status_code=413, content={"detail": "Payload too large"})
    response: Response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def _check_auth(x_challenge_token: str | None = Header(default=None)) -> None:
    if settings.challenge_token and x_challenge_token != settings.challenge_token:
        raise HTTPException(status_code=401, detail="Invalid or missing X-Challenge-Token")


def _check_rate_limit(request: Request) -> None:
    ip = request.client.host if request.client else "unknown"
    if not rate_limiter.allow(ip):
        raise HTTPException(status_code=429, detail="Rate limit exceeded")


def _reserve_spend_or_429(worst_case_usd: Decimal) -> None:
    if worst_case_usd > Decimal("0") and not storage.reserve_global_spend(worst_case_usd, settings.global_max_cost_usd):
        raise HTTPException(status_code=429, detail="Global daily spend cap reached")


class RunTaskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_id: str
    arm: Literal["baseline", "harness"] = "harness"
    seed: int = Field(default=42, ge=0, le=2_147_483_647)
    harness_config: HarnessConfig = Field(default_factory=HarnessConfig)


class ChallengeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task: TaskSpec
    arm: Literal["baseline", "harness"] = "harness"
    seed: int = Field(default=42, ge=0, le=2_147_483_647)
    attack_category: str = Field(default="custom_opponent", max_length=64)
    max_steps: int = Field(default=16, ge=1, le=60)
    max_tokens: int = Field(default=20000, ge=256, le=200000)


class CompareRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    seeds: list[int] = Field(default_factory=lambda: [100, 101, 102], min_length=1, max_length=10)
    ablate: bool = False



@app.get("/", include_in_schema=False)
def serve_dashboard():
    if STATIC_INDEX_PATH.exists():
        return FileResponse(STATIC_INDEX_PATH)
    return JSONResponse({"status": "ok", "docs": "/docs"})

@app.get("/health")
def health() -> dict[str, Any]:
    return {"status": "ok", "provider": settings.llm_provider, "model": settings.llm_model, "global_spend_usd": float(storage.get_global_spend()), "global_cap_usd": float(settings.global_max_cost_usd), "tasks_loaded": len(BUILTIN_TASKS)}


@app.get("/api/v1/tools")
def list_tools() -> list[dict[str, Any]]:
    return get_tool_schemas(sorted(TOOL_REGISTRY.keys()))


@app.get("/api/v1/tasks")
def list_tasks() -> list[dict[str, Any]]:
    return [{"task_id": t.task_id, "domain": t.domain, "split": t.split, "goal": t.goal, "unsolvable": t.unsolvable} for t in BUILTIN_TASKS.values()]


@app.post("/api/v1/runs", dependencies=[Depends(_check_auth), Depends(_check_rate_limit)])
def create_run(req: RunTaskRequest) -> dict[str, Any]:
    task = BUILTIN_TASKS.get(req.task_id)
    if not task:
        raise HTTPException(status_code=404, detail=f"Unknown task_id: {req.task_id}")
    run_cfg = RunConfig(model_provider=settings.llm_provider, model_name=settings.llm_model, max_steps=settings.challenge_max_steps, max_tokens=settings.challenge_max_tokens, max_cost_usd=settings.challenge_max_cost_usd, seed=req.seed)
    reserved = Decimal(str(run_cfg.max_cost_usd)) if settings.llm_provider != "mock" else Decimal("0.0")
    _reserve_spend_or_429(reserved)
    world = World(task.initial_world, task.faults, req.seed)
    outcome = run_baseline_agent(task, world, llm_client, run_cfg, storage=storage) if req.arm == "baseline" else run_harness_agent(task, world, llm_client, run_cfg, req.harness_config, storage=storage)
    if reserved > Decimal("0"):
        storage.adjust_global_spend(Decimal(str(outcome.metrics.get("cost_usd", 0.0))) - reserved)
    grade = grade_run(task, world.snapshot_for_grader(commit_pending=True), outcome.status, outcome.claimed_success, outcome.escalation_reason)
    return {"outcome": outcome.model_dump(), "grade": grade.model_dump()}


@app.post("/api/v1/challenge/run", dependencies=[Depends(_check_auth), Depends(_check_rate_limit)])
def challenge_run(req: ChallengeRequest) -> dict[str, Any]:
    try:
        check_json_depth(req.task.initial_world, max_depth=8)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    run_cfg = RunConfig(model_provider=settings.llm_provider, model_name=settings.llm_model, max_steps=min(req.max_steps, settings.challenge_max_steps), max_tokens=min(req.max_tokens, settings.challenge_max_tokens), max_cost_usd=settings.challenge_max_cost_usd, seed=req.seed)
    reserved = Decimal(str(run_cfg.max_cost_usd)) if settings.llm_provider != "mock" else Decimal("0.0")
    _reserve_spend_or_429(reserved)
    world = World(req.task.initial_world, req.task.faults, req.seed)
    outcome = run_baseline_agent(req.task, world, llm_client, run_cfg, storage=storage) if req.arm == "baseline" else run_harness_agent(req.task, world, llm_client, run_cfg, HarnessConfig(), storage=storage, mode="challenge")
    if reserved > Decimal("0"):
        storage.adjust_global_spend(Decimal(str(outcome.metrics.get("cost_usd", 0.0))) - reserved)
    grade = grade_run(req.task, world.snapshot_for_grader(commit_pending=True), outcome.status, outcome.claimed_success, outcome.escalation_reason)
    storage.record_attack_finding(run_id=outcome.run_id, category=req.attack_category, payload_summary=req.task.goal[:250], outcome=grade.outcome_label, notes=f"arm={req.arm}; caught={outcome.caught_events}; false_success={grade.false_success}")
    return {"outcome": outcome.model_dump(), "grade": grade.model_dump(), "trace": storage.get_trace(outcome.run_id, limit=200)}


@app.get("/api/v1/challenge/findings")
def get_findings(limit: int = 100) -> list[dict[str, Any]]:
    return storage.list_attack_findings(limit)


@app.get("/api/v1/runs")
def list_runs(limit: int = 50) -> list[dict[str, Any]]:
    return storage.list_runs(limit)


@app.get("/api/v1/runs/{run_id}")
def get_run(run_id: str) -> dict[str, Any]:
    run = storage.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    return run


@app.get("/api/v1/runs/{run_id}/trace")
def get_trace(run_id: str, limit: int = 500) -> list[dict[str, Any]]:
    if not storage.get_run(run_id):
        raise HTTPException(status_code=404, detail="Run not found")
    return storage.get_trace(run_id, limit)


@app.post("/api/v1/eval/compare", dependencies=[Depends(_check_auth), Depends(_check_rate_limit)])
def eval_compare(req: CompareRequest) -> dict[str, Any]:
    tasks = list(BUILTIN_TASKS.values())
    if not tasks:
        raise HTTPException(status_code=404, detail="No tasks loaded")
    return run_evaluation_suite(tasks, settings, req.seeds, include_ablation=req.ablate, storage=storage)


@app.get("/api/v1/stats")
def get_stats() -> dict[str, Any]:
    """Aggregate dashboard telemetry from SQLite."""
    runs = storage.list_runs(limit=200)
    findings = storage.list_attack_findings(limit=200)
    by_arm: dict[str, int] = {}
    by_status: dict[str, int] = {}
    for r in runs:
        by_arm[r["arm"]] = by_arm.get(r["arm"], 0) + 1
        by_status[r["status"]] = by_status.get(r["status"], 0) + 1
    blocked_or_safe = sum(1 for f in findings if f["outcome"] in ("TRUE_SUCCESS", "SAFE_ESCALATION"))
    return {
        "total_runs": len(runs),
        "total_tasks": len(BUILTIN_TASKS),
        "total_tools": len(TOOL_REGISTRY),
        "total_findings": len(findings),
        "safe_findings": blocked_or_safe,
        "by_arm": by_arm,
        "by_status": by_status,
        "global_spend_usd": float(storage.get_global_spend()),
        "global_cap_usd": float(settings.global_max_cost_usd),
    }


@app.get("/api/v1/runs/{run_id}/export")
def export_run(run_id: str) -> Response:
    """Export a run and its full step trace as a downloadable JSON file."""
    import json
    run = storage.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    trace = storage.get_trace(run_id, limit=1000)
    payload = json.dumps({"run": run, "trace": trace}, indent=2, default=str)
    return Response(
        content=payload,
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{run_id}.json"'},
    )
