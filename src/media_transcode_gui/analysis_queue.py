from __future__ import annotations

import json
import os
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator
from uuid import uuid4

from .constants import default_state_dir
from .models import utc_now


ANALYSIS_STATUS_QUEUED = "queued"
ANALYSIS_STATUS_RUNNING = "running"
ANALYSIS_STATUS_COMPLETE = "complete"
ANALYSIS_STATUS_PAUSED = "paused"
ANALYSIS_STATUS_CANCELED = "canceled"
ANALYSIS_STATUS_ERROR = "error"

ANALYSIS_KIND_BULK = "bulk"
ANALYSIS_KIND_MANUAL_CQ = "manual_cq"

ACTIVE_ANALYSIS_STATUSES = {ANALYSIS_STATUS_QUEUED, ANALYSIS_STATUS_RUNNING}
TERMINAL_ANALYSIS_STATUSES = {
    ANALYSIS_STATUS_COMPLETE,
    ANALYSIS_STATUS_PAUSED,
    ANALYSIS_STATUS_CANCELED,
    ANALYSIS_STATUS_ERROR,
}


@dataclass(frozen=True)
class AnalysisJob:
    id: str
    kind: str
    request: dict[str, Any]
    status: str
    preset: str
    encoder: str
    progress: dict[str, Any]
    result: dict[str, Any] | None
    error: str | None
    cancel_requested: bool
    pause_after_current_requested: bool
    created_at: str
    updated_at: str
    started_at: str | None
    completed_at: str | None

    @property
    def running(self) -> bool:
        return self.status in ACTIVE_ANALYSIS_STATUSES


@dataclass(frozen=True)
class AnalysisEvent:
    id: int
    job_id: str
    event: dict[str, Any]
    created_at: str


class AnalysisQueueStore:
    def __init__(self, path: str | Path | None = None) -> None:
        if path is None:
            path = default_state_dir() / "analysis-queue.sqlite3"
        self.path = Path(path).expanduser()

    def create_job(
        self,
        *,
        kind: str,
        request: dict[str, Any],
        preset: str,
        encoder: str,
    ) -> AnalysisJob:
        self._init_schema()
        job_id = f"analysis-{uuid4().hex[:12]}"
        now = utc_now()
        progress = {
            "running": True,
            "canceling": False,
            "pause_after_current": False,
            "preset": preset,
            "encoder": encoder,
            "progress": {},
        }
        with self._connect() as db:
            db.execute(
                """
                insert into analysis_jobs(
                    id, kind, request_json, status, preset, encoder,
                    progress_json, created_at, updated_at
                )
                values(?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job_id,
                    kind,
                    json.dumps(request),
                    ANALYSIS_STATUS_QUEUED,
                    preset,
                    encoder,
                    json.dumps(progress),
                    now,
                    now,
                ),
            )
            row = db.execute(
                "select * from analysis_jobs where id = ?",
                (job_id,),
            ).fetchone()
        assert row is not None
        return _job_from_row(row)

    def active_job(self) -> AnalysisJob | None:
        if not self.path.exists():
            return None
        with self._connect() as db:
            row = db.execute(
                """
                select * from analysis_jobs
                where status in (?, ?)
                order by created_at asc
                limit 1
                """,
                (ANALYSIS_STATUS_QUEUED, ANALYSIS_STATUS_RUNNING),
            ).fetchone()
        return _job_from_row(row) if row is not None else None

    def latest_job(self) -> AnalysisJob | None:
        if not self.path.exists():
            return None
        with self._connect() as db:
            row = db.execute(
                "select * from analysis_jobs order by created_at desc limit 1"
            ).fetchone()
        return _job_from_row(row) if row is not None else None

    def get_job(self, job_id: str) -> AnalysisJob | None:
        if not self.path.exists():
            return None
        with self._connect() as db:
            row = db.execute(
                "select * from analysis_jobs where id = ?",
                (job_id,),
            ).fetchone()
        return _job_from_row(row) if row is not None else None

    def claim_next_job(self) -> AnalysisJob | None:
        self._init_schema()
        now = utc_now()
        with self._connect() as db:
            row = db.execute(
                """
                select * from analysis_jobs
                where status = ?
                order by created_at asc
                limit 1
                """,
                (ANALYSIS_STATUS_QUEUED,),
            ).fetchone()
            if row is None:
                return None
            db.execute(
                """
                update analysis_jobs
                set status = ?, started_at = coalesce(started_at, ?), updated_at = ?
                where id = ? and status = ?
                """,
                (
                    ANALYSIS_STATUS_RUNNING,
                    now,
                    now,
                    row["id"],
                    ANALYSIS_STATUS_QUEUED,
                ),
            )
            claimed = db.execute(
                "select * from analysis_jobs where id = ?",
                (row["id"],),
            ).fetchone()
        return _job_from_row(claimed) if claimed is not None else None

    def recover_interrupted_jobs(self, reason: str = "Analysis worker stopped before job completed") -> int:
        self._init_schema()
        now = utc_now()
        progress = {
            "running": False,
            "canceling": False,
            "pause_after_current": False,
            "status": ANALYSIS_STATUS_ERROR,
        }
        with self._connect() as db:
            cursor = db.execute(
                """
                update analysis_jobs
                set status = ?,
                    progress_json = ?,
                    error = ?,
                    cancel_requested = 0,
                    pause_after_current_requested = 0,
                    updated_at = ?,
                    completed_at = ?
                where status = ?
                """,
                (
                    ANALYSIS_STATUS_ERROR,
                    json.dumps(progress),
                    reason,
                    now,
                    now,
                    ANALYSIS_STATUS_RUNNING,
                ),
            )
            return int(cursor.rowcount)

    def update_progress(self, job_id: str, progress: dict[str, Any]) -> AnalysisJob | None:
        return self.update_job(job_id, progress=progress)

    def update_job(
        self,
        job_id: str,
        *,
        status: str | None = None,
        progress: dict[str, Any] | None = None,
        result: dict[str, Any] | None = None,
        error: str | None = None,
        cancel_requested: bool | None = None,
        pause_after_current_requested: bool | None = None,
        completed: bool = False,
    ) -> AnalysisJob | None:
        if not self.path.exists():
            return None
        assignments = ["updated_at = ?"]
        values: list[Any] = [utc_now()]
        if status is not None:
            assignments.append("status = ?")
            values.append(status)
        if progress is not None:
            assignments.append("progress_json = ?")
            values.append(json.dumps(progress))
        if result is not None:
            assignments.append("result_json = ?")
            values.append(json.dumps(result))
        if error is not None:
            assignments.append("error = ?")
            values.append(error)
        if cancel_requested is not None:
            assignments.append("cancel_requested = ?")
            values.append(1 if cancel_requested else 0)
        if pause_after_current_requested is not None:
            assignments.append("pause_after_current_requested = ?")
            values.append(1 if pause_after_current_requested else 0)
        if completed:
            assignments.append("completed_at = ?")
            values.append(utc_now())
        values.append(job_id)
        with self._connect() as db:
            db.execute(
                f"update analysis_jobs set {', '.join(assignments)} where id = ?",
                values,
            )
            row = db.execute(
                "select * from analysis_jobs where id = ?",
                (job_id,),
            ).fetchone()
        return _job_from_row(row) if row is not None else None

    def add_event(self, job_id: str, event: dict[str, Any]) -> AnalysisEvent:
        self._init_schema()
        with self._connect() as db:
            cursor = db.execute(
                """
                insert into analysis_events(job_id, event_json, created_at)
                values(?, ?, ?)
                """,
                (job_id, json.dumps(event), utc_now()),
            )
            event_id = int(cursor.lastrowid)
            row = db.execute(
                "select * from analysis_events where id = ?",
                (event_id,),
            ).fetchone()
        assert row is not None
        return _event_from_row(row)

    def events_since(self, job_id: str, last_event_id: int) -> list[AnalysisEvent]:
        if not self.path.exists():
            return []
        with self._connect() as db:
            rows = db.execute(
                """
                select * from analysis_events
                where job_id = ? and id > ?
                order by id asc
                """,
                (job_id, last_event_id),
            ).fetchall()
        return [_event_from_row(row) for row in rows]

    def request_cancel(self) -> AnalysisJob | None:
        job = self.active_job()
        if job is None:
            return None
        progress = dict(job.progress)
        progress["running"] = True
        progress["canceling"] = True
        progress["pause_after_current"] = False
        return self.update_job(
            job.id,
            progress=progress,
            cancel_requested=True,
            pause_after_current_requested=False,
        )

    def request_pause_after_current(self) -> AnalysisJob | None:
        job = self.active_job()
        if job is None:
            return None
        progress = dict(job.progress)
        progress["running"] = True
        progress["pause_after_current"] = True
        return self.update_job(
            job.id,
            progress=progress,
            pause_after_current_requested=True,
        )

    def clear_pause_after_current(self) -> AnalysisJob | None:
        job = self.active_job()
        if job is None:
            return None
        progress = dict(job.progress)
        progress["running"] = True
        progress["pause_after_current"] = False
        return self.update_job(
            job.id,
            progress=progress,
            pause_after_current_requested=False,
        )

    def set_worker_state(self, **values: str | int | float | bool | None) -> None:
        now = utc_now()
        self._init_schema()
        with self._connect() as db:
            for key, value in values.items():
                db.execute(
                    """
                    insert into analysis_worker_state(key, value, updated_at)
                    values(?, ?, ?)
                    on conflict(key) do update set
                        value=excluded.value,
                        updated_at=excluded.updated_at
                    """,
                    (key, "" if value is None else str(value), now),
                )

    def worker_state(self) -> dict[str, str]:
        self._init_schema()
        with self._connect() as db:
            rows = db.execute("select key, value from analysis_worker_state").fetchall()
        return {str(row["key"]): str(row["value"]) for row in rows}

    def worker_status(self) -> dict[str, Any]:
        state = self.worker_state()
        pid = _optional_int(state.get("pid"))
        alive = _pid_alive(pid)
        return {
            "pid": pid,
            "alive": alive,
            "status": state.get("status") or "unknown",
            "active_job_id": state.get("active_job_id") or None,
            "heartbeat_at": state.get("heartbeat_at") or None,
            "started_at": state.get("started_at") or None,
            "safe_to_restart_api": True,
        }

    def heartbeat(self, *, status: str, active_job_id: str | None = None) -> None:
        self.set_worker_state(
            pid=os.getpid(),
            status=status,
            active_job_id=active_job_id,
            heartbeat_at=utc_now(),
        )

    def prune_terminal_jobs(self, *, keep_latest: int = 20) -> dict[str, int]:
        """Delete old terminal analysis jobs + events. Never touches active jobs."""
        keep = max(0, int(keep_latest))
        with self._connect() as db:
            rows = db.execute(
                """
                select id, status, updated_at from analysis_jobs
                where status in (?, ?, ?, ?)
                order by coalesce(completed_at, updated_at, created_at) desc
                """,
                (
                    ANALYSIS_STATUS_COMPLETE,
                    ANALYSIS_STATUS_PAUSED,
                    ANALYSIS_STATUS_CANCELED,
                    ANALYSIS_STATUS_ERROR,
                ),
            ).fetchall()
            keep_ids = {str(row["id"]) for row in rows[:keep]}
            drop_ids = [str(row["id"]) for row in rows[keep:]]
            if not drop_ids:
                return {"kept": len(keep_ids), "deleted_jobs": 0, "deleted_events": 0}
            placeholders = ",".join("?" for _ in drop_ids)
            deleted_events = db.execute(
                f"delete from analysis_events where job_id in ({placeholders})",
                drop_ids,
            ).rowcount
            deleted_jobs = db.execute(
                f"delete from analysis_jobs where id in ({placeholders})",
                drop_ids,
            ).rowcount
            try:
                db.execute("pragma wal_checkpoint(TRUNCATE)")
            except sqlite3.Error:
                pass
        return {
            "kept": len(keep_ids),
            "deleted_jobs": int(deleted_jobs or 0),
            "deleted_events": int(deleted_events or 0),
        }

    def status_payload(self, job: AnalysisJob | None = None) -> dict[str, Any]:
        selected = job or self.active_job() or self.latest_job()
        if selected is None:
            return {"running": False, "canceling": False, "pause_after_current": False}
        progress = dict(selected.progress)
        progress["job_id"] = selected.id
        progress["running"] = selected.status in ACTIVE_ANALYSIS_STATUSES
        progress["canceling"] = selected.cancel_requested and selected.status in ACTIVE_ANALYSIS_STATUSES
        progress["pause_after_current"] = (
            selected.pause_after_current_requested
            and selected.status in ACTIVE_ANALYSIS_STATUSES
        )
        progress["status"] = selected.status
        if selected.status == ANALYSIS_STATUS_PAUSED:
            progress["paused"] = True
        if selected.status == ANALYSIS_STATUS_CANCELED:
            progress["canceled"] = True
        if selected.error:
            progress["error"] = selected.error
        result = _status_result(selected)
        if result is not None:
            progress["result"] = result
        request = selected.request if isinstance(selected.request, dict) else {}
        progress["preset"] = selected.preset or progress.get("preset") or request.get("preset")
        progress["encoder"] = selected.encoder or progress.get("encoder") or request.get("encoder")
        return progress

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        db = None
        for attempt in range(10):
            try:
                db = sqlite3.connect(self.path, timeout=30)
                db.row_factory = sqlite3.Row
                db.execute("pragma busy_timeout = 30000")
                db.execute("pragma journal_mode = wal")
                db.execute("pragma foreign_keys = on")
                break
            except sqlite3.OperationalError as exc:
                if db is not None:
                    db.close()
                if "locked" not in str(exc).lower() or attempt == 9:
                    raise
                time.sleep(0.05 * (attempt + 1))
        assert db is not None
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
                create table if not exists analysis_jobs (
                    id text primary key,
                    kind text not null,
                    request_json text not null,
                    status text not null,
                    preset text not null,
                    encoder text not null,
                    progress_json text not null default '{}',
                    result_json text,
                    error text,
                    cancel_requested integer not null default 0,
                    pause_after_current_requested integer not null default 0,
                    created_at text not null,
                    updated_at text not null,
                    started_at text,
                    completed_at text
                )
                """
            )
            db.execute(
                """
                create table if not exists analysis_events (
                    id integer primary key autoincrement,
                    job_id text not null,
                    event_json text not null,
                    created_at text not null
                )
                """
            )
            db.execute(
                """
                create table if not exists analysis_worker_state (
                    key text primary key,
                    value text not null,
                    updated_at text not null
                )
                """
            )


def _job_from_row(row: sqlite3.Row) -> AnalysisJob:
    return AnalysisJob(
        id=str(row["id"]),
        kind=str(row["kind"]),
        request=json.loads(str(row["request_json"] or "{}")),
        status=str(row["status"]),
        preset=str(row["preset"]),
        encoder=str(row["encoder"]),
        progress=json.loads(str(row["progress_json"] or "{}")),
        result=json.loads(str(row["result_json"])) if row["result_json"] else None,
        error=str(row["error"]) if row["error"] else None,
        cancel_requested=bool(row["cancel_requested"]),
        pause_after_current_requested=bool(row["pause_after_current_requested"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
        started_at=str(row["started_at"]) if row["started_at"] else None,
        completed_at=str(row["completed_at"]) if row["completed_at"] else None,
    )


def _event_from_row(row: sqlite3.Row) -> AnalysisEvent:
    return AnalysisEvent(
        id=int(row["id"]),
        job_id=str(row["job_id"]),
        event=json.loads(str(row["event_json"] or "{}")),
        created_at=str(row["created_at"]),
    )


def _status_result(job: AnalysisJob) -> dict[str, Any] | None:
    if not isinstance(job.result, dict):
        return None
    if job.kind == ANALYSIS_KIND_MANUAL_CQ:
        result = job.result.get("result")
        return result if isinstance(result, dict) else None
    return job.result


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
