from __future__ import annotations

import threading
from dataclasses import replace
from pathlib import Path

from .constants import default_state_dir
from .history import HistoryStore
from .models import PlanJob, PlanResult, RunJobRecord, RunRecord, utc_now
from .presets import ENCODER_AV1_NVENC
from .queue_store import (
    COMMAND_CANCEL,
    COMMAND_PAUSE,
    COMMAND_PAUSE_AFTER_CURRENT,
    COMMAND_RESUME,
    WorkerQueueStore,
)
from .run import create_queued_run, run_job_from_plan_job


ACTIVE_RUN_STATUSES = {"queued", "running", "paused", "canceling"}


class WorkerQueueManager:
    def __init__(
        self,
        *,
        history: HistoryStore,
        queue_store: WorkerQueueStore | None = None,
        state_dir: str | Path | None = None,
    ) -> None:
        self.history = history
        self.state_dir = Path(state_dir).expanduser() if state_dir else default_state_dir()
        self.queue_store = queue_store or WorkerQueueStore(self.state_dir / "worker-queue.sqlite3")
        self._lock = threading.RLock()

    @property
    def current_run(self) -> RunRecord | None:
        return self.active_run()

    def start(self, plan: PlanResult, *, encoder: str = ENCODER_AV1_NVENC) -> RunRecord:
        with self._lock:
            active = self.active_run()
            if active is not None:
                raise RuntimeError("A queue is already active")
            queued = create_queued_run(plan, history=self.history)
            self.queue_store.save_plan(queued.id, plan, encoder=encoder)
            return queued

    def append(self, run_id: str, plan: PlanResult) -> RunRecord:
        with self._lock:
            stored = self.queue_store.load_plan(run_id)
            if stored is None:
                raise RuntimeError("Run is not managed by the worker queue")
            stored_plan, encoder = stored
            run = self.history.get_run(run_id)
            if run is None:
                raise RuntimeError("Run was not found")
            if run.status not in ACTIVE_RUN_STATUSES:
                raise RuntimeError("Queue is no longer accepting jobs")
            run = self._sync_run_from_saved_plan(run)

            updated_plan = PlanResult.from_dict(stored_plan.to_dict())
            updated_run = RunRecord.from_dict(run.to_dict())
            appended_jobs: list[PlanJob] = []
            next_index = max(
                _next_job_index(updated_run.jobs),
                _next_plan_job_index(updated_plan.jobs),
            )
            for offset, job in enumerate(plan.jobs):
                queued_job = replace(job, id=f"job-{next_index + offset:04d}")
                appended_jobs.append(queued_job)
                updated_run.jobs.append(run_job_from_plan_job(queued_job))
            if not appended_jobs:
                raise RuntimeError("No jobs to append")

            updated_plan.jobs.extend(appended_jobs)
            self.queue_store.validate_plan(updated_plan)
            updated_run.plan_summary = {
                **updated_run.plan_summary,
                "jobs": len(updated_run.jobs),
            }
            updated_run.warnings.extend(plan.warnings)
            _update_progress(updated_run)
            self.queue_store.save_plan(updated_run.id, updated_plan, encoder=encoder)
            self.history.upsert_run(updated_run)
            return updated_run

    def remove_job(self, run_id: str, job_id: str) -> RunRecord:
        with self._lock:
            stored = self.queue_store.load_plan(run_id)
            if stored is None:
                raise RuntimeError("Run is not managed by the worker queue")
            plan, encoder = stored
            run = self.history.get_run(run_id)
            if run is None:
                raise RuntimeError("Run was not found")
            if run.status not in ACTIVE_RUN_STATUSES:
                raise RuntimeError("Queue is no longer active")
            run = self._sync_run_from_saved_plan(run)

            job_index = next(
                (index for index, job in enumerate(run.jobs) if job.job_id == job_id),
                None,
            )
            if job_index is None:
                raise RuntimeError("Job is not in the active queue")
            job = run.jobs[job_index]
            if job.status != "queued":
                raise RuntimeError("Only waiting jobs can be removed from the queue")

            del run.jobs[job_index]
            plan.jobs[:] = [plan_job for plan_job in plan.jobs if plan_job.id != job_id]
            run.plan_summary = {
                **run.plan_summary,
                "jobs": len(run.jobs),
            }
            if not run.jobs:
                run.status = "canceled"
                run.completed_at = utc_now()
            _update_progress(run)
            self.history.upsert_run(run, preserve_new_queued_jobs=False)
            self.queue_store.save_plan(run.id, plan, encoder=encoder)
            return run

    def get(self, run_id: str) -> RunRecord | None:
        run = self.history.get_run(run_id)
        if run is None or not self.queue_store.has_plan(run_id):
            return run
        return self._sync_run_from_saved_plan(run)

    def is_running(self) -> bool:
        return self.active_run() is not None

    def is_managed(self, run_id: str) -> bool:
        return self.queue_store.has_plan(run_id)

    def worker_status(self) -> dict[str, object]:
        return self.queue_store.worker_status()

    def active_run(self) -> RunRecord | None:
        run = next(
            (
                run
                for run in self.history.list_runs()
                if run.status in ACTIVE_RUN_STATUSES and self.queue_store.has_plan(run.id)
            ),
            None,
        )
        if run is None:
            return None
        return self._sync_run_from_saved_plan(run)

    def cancel(self, run_id: str) -> RunRecord:
        with self._lock:
            run = self._active_run_for_control(run_id)
            self.queue_store.enqueue_command(COMMAND_CANCEL, run_id=run.id)
            if run.status in {"queued", "running", "paused"}:
                run.status = "canceling"
                run.pause_after_current = False
                self.history.upsert_run(run)
            return run

    def pause(self, run_id: str) -> RunRecord:
        with self._lock:
            run = self._active_run_for_control(run_id)
            self.queue_store.enqueue_command(COMMAND_PAUSE, run_id=run.id)
            if run.status in {"queued", "running"}:
                run.status = "paused"
                run.pause_after_current = False
                self.history.upsert_run(run)
            return run

    def pause_after_current(self, run_id: str) -> RunRecord:
        with self._lock:
            run = self._active_run_for_control(run_id)
            self.queue_store.enqueue_command(COMMAND_PAUSE_AFTER_CURRENT, run_id=run.id)
            running_job = any(job.status == "running" for job in run.jobs)
            if running_job:
                run.pause_after_current = True
            elif run.status in {"queued", "running"}:
                run.status = "paused"
                run.pause_after_current = False
            self.history.upsert_run(run)
            return run

    def resume(self, run_id: str) -> RunRecord:
        with self._lock:
            run = self._active_run_for_control(run_id)
            self.queue_store.enqueue_command(COMMAND_RESUME, run_id=run.id)
            if run.status in {"queued", "running", "paused"}:
                run.status = "running"
                run.pause_after_current = False
                self.history.upsert_run(run)
            return run

    def apply_cleanup_result(self, result) -> RunRecord | None:
        return self.history.get_run(result.run_id)

    def _active_run_for_control(self, run_id: str) -> RunRecord:
        active = self.active_run()
        if active is None:
            raise RuntimeError("No active queue")
        if active.id != run_id:
            raise RuntimeError("Run is not the active queue")
        return active

    def _sync_run_from_saved_plan(self, run: RunRecord) -> RunRecord:
        stored = self.queue_store.load_plan(run.id)
        if stored is None:
            return run
        plan, _encoder = stored
        existing_sources = {job.source_path for job in run.jobs}
        plan_id_counts = _plan_id_counts(plan.jobs)
        missing = [
            run_job_from_plan_job(job)
            for job in plan.jobs
            if job.source_path not in existing_sources and plan_id_counts.get(job.id, 0) == 1
        ]
        if not missing and run.plan_summary.get("jobs") == len(run.jobs):
            return run
        synced = RunRecord.from_dict(run.to_dict())
        synced.jobs.extend(missing)
        synced.plan_summary = {**synced.plan_summary, "jobs": len(synced.jobs)}
        _update_progress(synced)
        self.history.upsert_run(synced)
        return synced


def _update_progress(run: RunRecord) -> None:
    if not run.jobs:
        run.progress_percent = 100.0
        return
    run.progress_percent = sum(job.progress_percent for job in run.jobs) / len(run.jobs)


def _plan_id_counts(jobs: list[PlanJob]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for job in jobs:
        counts[job.id] = counts.get(job.id, 0) + 1
    return counts


def _next_job_index(jobs: list[RunJobRecord]) -> int:
    return max((_job_index(job.job_id) for job in jobs), default=0) + 1


def _next_plan_job_index(jobs: list[PlanJob]) -> int:
    return max((_job_index(job.id) for job in jobs), default=0) + 1


def _job_index(job_id: str) -> int:
    prefix = "job-"
    if not job_id.startswith(prefix):
        return 0
    try:
        return int(job_id.removeprefix(prefix))
    except ValueError:
        return 0
