from __future__ import annotations

import json
import os
import sqlite3
from dataclasses import dataclass
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .constants import default_state_dir
from .models import PlanResult, utc_now


COMMAND_CANCEL = "cancel"
COMMAND_PAUSE = "pause"
COMMAND_PAUSE_AFTER_CURRENT = "pause_after_current"
COMMAND_RESUME = "resume"


@dataclass(frozen=True)
class WorkerCommand:
    id: int
    command: str
    run_id: str | None
    job_id: str | None
    payload: dict[str, Any]
    created_at: str


class WorkerQueueStore:
    def __init__(self, path: str | Path | None = None) -> None:
        if path is None:
            path = default_state_dir() / "worker-queue.sqlite3"
        self.path = Path(path).expanduser()

    def save_plan(self, run_id: str, plan: PlanResult, *, encoder: str) -> None:
        _validate_plan(plan)
        now = utc_now()
        self._init_schema()
        with self._connect() as db:
            db.execute(
                """
                insert into run_plans(run_id, plan_json, encoder, created_at, updated_at)
                values(?, ?, ?, ?, ?)
                on conflict(run_id) do update set
                    plan_json=excluded.plan_json,
                    encoder=excluded.encoder,
                    updated_at=excluded.updated_at
                """,
                (run_id, json.dumps(plan.to_dict()), encoder, now, now),
            )

    def validate_plan(self, plan: PlanResult) -> None:
        _validate_plan(plan)

    def load_plan(self, run_id: str) -> tuple[PlanResult, str] | None:
        if not self.path.exists():
            return None
        with self._connect() as db:
            row = db.execute(
                "select plan_json, encoder from run_plans where run_id = ?",
                (run_id,),
            ).fetchone()
        if row is None:
            return None
        return PlanResult.from_dict(json.loads(str(row["plan_json"]))), str(row["encoder"])

    def has_plan(self, run_id: str) -> bool:
        if not self.path.exists():
            return False
        with self._connect() as db:
            row = db.execute(
                "select 1 from run_plans where run_id = ?",
                (run_id,),
            ).fetchone()
        return row is not None

    def delete_plan(self, run_id: str) -> None:
        if not self.path.exists():
            return
        with self._connect() as db:
            db.execute("delete from run_plans where run_id = ?", (run_id,))

    def enqueue_command(
        self,
        command: str,
        *,
        run_id: str | None = None,
        job_id: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> WorkerCommand:
        self._init_schema()
        with self._connect() as db:
            cursor = db.execute(
                """
                insert into commands(command, run_id, job_id, payload_json, created_at)
                values(?, ?, ?, ?, ?)
                """,
                (
                    command,
                    run_id,
                    job_id,
                    json.dumps(payload or {}),
                    utc_now(),
                ),
            )
            command_id = int(cursor.lastrowid)
            row = db.execute(
                "select * from commands where id = ?",
                (command_id,),
            ).fetchone()
        assert row is not None
        return _command_from_row(row)

    def pending_commands(self, run_id: str | None = None) -> list[WorkerCommand]:
        if not self.path.exists():
            return []
        with self._connect() as db:
            if run_id is None:
                rows = db.execute(
                    "select * from commands where handled_at is null order by id"
                ).fetchall()
            else:
                rows = db.execute(
                    """
                    select * from commands
                    where handled_at is null and (run_id is null or run_id = ?)
                    order by id
                    """,
                    (run_id,),
                ).fetchall()
        return [_command_from_row(row) for row in rows]

    def mark_command_handled(self, command_id: int) -> None:
        if not self.path.exists():
            return
        with self._connect() as db:
            db.execute(
                "update commands set handled_at = ? where id = ?",
                (utc_now(), command_id),
            )

    def set_worker_state(self, **values: str | int | float | bool | None) -> None:
        now = utc_now()
        self._init_schema()
        with self._connect() as db:
            for key, value in values.items():
                db.execute(
                    """
                    insert into worker_state(key, value, updated_at)
                    values(?, ?, ?)
                    on conflict(key) do update set
                        value=excluded.value,
                        updated_at=excluded.updated_at
                    """,
                    (key, "" if value is None else str(value), now),
                )

    def worker_state(self) -> dict[str, str]:
        if not self.path.exists():
            return {}
        with self._connect() as db:
            rows = db.execute("select key, value from worker_state").fetchall()
        return {str(row["key"]): str(row["value"]) for row in rows}

    def worker_status(self) -> dict[str, Any]:
        state = self.worker_state()
        pid = _optional_int(state.get("pid"))
        alive = _pid_alive(pid)
        return {
            "pid": pid,
            "alive": alive,
            "status": state.get("status") or "unknown",
            "active_run_id": state.get("active_run_id") or None,
            "heartbeat_at": state.get("heartbeat_at") or None,
            "started_at": state.get("started_at") or None,
            "safe_to_restart_api": True,
        }

    def heartbeat(self, *, status: str, active_run_id: str | None = None) -> None:
        self.set_worker_state(
            pid=os.getpid(),
            status=status,
            active_run_id=active_run_id,
            heartbeat_at=utc_now(),
        )

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("pragma journal_mode = wal")
        db.execute("pragma foreign_keys = on")
        try:
            yield db
            db.commit()
        finally:
            db.close()

    def _init_schema(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute(
                """
                create table if not exists run_plans (
                    run_id text primary key,
                    plan_json text not null,
                    encoder text not null,
                    created_at text not null,
                    updated_at text not null
                )
                """
            )
            db.execute(
                """
                create table if not exists commands (
                    id integer primary key autoincrement,
                    command text not null,
                    run_id text,
                    job_id text,
                    payload_json text not null default '{}',
                    created_at text not null,
                    handled_at text
                )
                """
            )
            db.execute(
                """
                create table if not exists worker_state (
                    key text primary key,
                    value text not null,
                    updated_at text not null
                )
                """
            )


def _command_from_row(row: sqlite3.Row) -> WorkerCommand:
    return WorkerCommand(
        id=int(row["id"]),
        command=str(row["command"]),
        run_id=row["run_id"],
        job_id=row["job_id"],
        payload=json.loads(str(row["payload_json"] or "{}")),
        created_at=str(row["created_at"]),
    )


def _validate_plan(plan: PlanResult) -> None:
    _reject_duplicate_plan_field(plan, "id")
    _reject_duplicate_plan_field(plan, "source_path")


def _reject_duplicate_plan_field(plan: PlanResult, field_name: str) -> None:
    seen: set[str] = set()
    for job in plan.jobs:
        value = str(getattr(job, field_name))
        if value in seen:
            raise ValueError(f"Worker queue plan contains duplicate {field_name}: {value}")
        seen.add(value)


def _optional_int(value: str | None) -> int | None:
    try:
        return int(value) if value else None
    except ValueError:
        return None


def _pid_alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True
