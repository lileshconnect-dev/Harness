from __future__ import annotations

import json
import sqlite3
import threading
import time
from decimal import Decimal
from typing import Any

from harness.security import redact_secrets


class Storage:
    """Thread-safe SQLite store for runs, step traces, global spend cap, and Round 2 findings."""

    def __init__(self, db_path: str = "harness_runs.db", extra_secrets: list[str] | None = None) -> None:
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        self._extra_secrets = [s for s in (extra_secrets or []) if s]
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS runs (
                    run_id TEXT PRIMARY KEY,
                    mode TEXT NOT NULL,
                    arm TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    seed INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    started_ts REAL NOT NULL,
                    finished_ts REAL,
                    config_json TEXT NOT NULL,
                    result_json TEXT
                );
                CREATE TABLE IF NOT EXISTS traces (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL,
                    seq INTEGER NOT NULL,
                    ts REAL NOT NULL,
                    step INTEGER NOT NULL,
                    phase TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS global_budget (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    spent_usd TEXT NOT NULL
                );
                INSERT OR IGNORE INTO global_budget (id, spent_usd) VALUES (1, '0.0');
                CREATE TABLE IF NOT EXISTS attack_findings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    run_id TEXT NOT NULL,
                    category TEXT NOT NULL,
                    payload_summary TEXT NOT NULL,
                    outcome TEXT NOT NULL,
                    notes TEXT NOT NULL
                );
                """
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def record_run_start(
        self, run_id: str, mode: str, arm: str, task_id: str, seed: int, config: dict[str, Any]
    ) -> None:
        safe_cfg = redact_secrets(config, self._extra_secrets)
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO runs (run_id, mode, arm, task_id, seed, status, started_ts, config_json)
                VALUES (?, ?, ?, ?, ?, 'running', ?, ?)
                """,
                (run_id, mode, arm, task_id, seed, time.time(), json.dumps(safe_cfg, default=str)),
            )
            self._conn.commit()

    def record_run_finish(self, run_id: str, status: str, result: dict[str, Any]) -> None:
        safe_res = redact_secrets(result, self._extra_secrets)
        with self._lock:
            self._conn.execute(
                "UPDATE runs SET status = ?, finished_ts = ?, result_json = ? WHERE run_id = ?",
                (status, time.time(), json.dumps(safe_res, default=str), run_id),
            )
            self._conn.commit()

    def append_trace(
        self, run_id: str, seq: int, step: int, phase: str, event_type: str, payload: dict[str, Any]
    ) -> None:
        safe_payload = redact_secrets(payload, self._extra_secrets)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO traces (run_id, seq, ts, step, phase, event_type, payload_json)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (run_id, seq, time.time(), step, phase, event_type, json.dumps(safe_payload, default=str)),
            )
            self._conn.commit()

    def list_runs(self, limit: int = 50) -> list[dict[str, Any]]:
        safe_limit = max(1, min(int(limit), 200))
        with self._lock:
            rows = self._conn.execute(
                "SELECT run_id, mode, arm, task_id, seed, status, started_ts, finished_ts FROM runs ORDER BY started_ts DESC LIMIT ?",
                (safe_limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["config"] = json.loads(d.pop("config_json"))
        d["result"] = json.loads(d.pop("result_json")) if d.get("result_json") else None
        return d

    def get_trace(self, run_id: str, limit: int = 500) -> list[dict[str, Any]]:
        safe_limit = max(1, min(int(limit), 1000))
        with self._lock:
            rows = self._conn.execute(
                "SELECT seq, ts, step, phase, event_type, payload_json FROM traces WHERE run_id = ? ORDER BY seq ASC LIMIT ?",
                (run_id, safe_limit),
            ).fetchall()
        return [
            {
                "seq": r["seq"],
                "ts": r["ts"],
                "step": r["step"],
                "phase": r["phase"],
                "event_type": r["event_type"],
                "payload": json.loads(r["payload_json"]),
            }
            for r in rows
        ]

    def reserve_global_spend(self, amount_usd: Decimal, cap_usd: Decimal) -> bool:
        """Atomically reserve worst-case spend against persistent daily cap."""
        if amount_usd < Decimal("0"):
            return False
        with self._lock:
            row = self._conn.execute("SELECT spent_usd FROM global_budget WHERE id = 1").fetchone()
            current = Decimal(row["spent_usd"])
            if current + amount_usd > cap_usd:
                return False
            self._conn.execute(
                "UPDATE global_budget SET spent_usd = ? WHERE id = 1",
                (str(current + amount_usd),),
            )
            self._conn.commit()
            return True

    def adjust_global_spend(self, delta_usd: Decimal) -> None:
        """Reconcile difference between reserved worst-case and actual spend."""
        with self._lock:
            row = self._conn.execute("SELECT spent_usd FROM global_budget WHERE id = 1").fetchone()
            updated = max(Decimal("0"), Decimal(row["spent_usd"]) + delta_usd)
            self._conn.execute("UPDATE global_budget SET spent_usd = ? WHERE id = 1", (str(updated),))
            self._conn.commit()

    def get_global_spend(self) -> Decimal:
        with self._lock:
            row = self._conn.execute("SELECT spent_usd FROM global_budget WHERE id = 1").fetchone()
            return Decimal(row["spent_usd"])

    def record_attack_finding(
        self,
        run_id: str,
        category: str,
        payload_summary: str,
        outcome: str,
        notes: str = "",
    ) -> None:
        safe_summary = str(redact_secrets(payload_summary, self._extra_secrets))[:500]
        safe_notes = str(redact_secrets(notes, self._extra_secrets))[:500]
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO attack_findings (ts, run_id, category, payload_summary, outcome, notes)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (time.time(), run_id, category[:64], safe_summary, outcome[:64], safe_notes),
            )
            self._conn.commit()

    def list_attack_findings(self, limit: int = 100) -> list[dict[str, Any]]:
        safe_limit = max(1, min(int(limit), 500))
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, ts, run_id, category, payload_summary, outcome, notes FROM attack_findings ORDER BY id DESC LIMIT ?",
                (safe_limit,),
            ).fetchall()
        return [dict(r) for r in rows]
