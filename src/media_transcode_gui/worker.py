from __future__ import annotations

import fcntl
import os
import signal
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Callable, Iterator

from .constants import default_state_dir
from .history import HistoryStore
from .models import PlanJob, RunJobRecord, RunRecord, utc_now
from .presets import ENCODER_AV1_NVENC
from .queue_store import (
    COMMAND_CANCEL,
    COMMAND_PAUSE,
    COMMAND_PAUSE_AFTER_CURRENT,
    COMMAND_RESUME,
    WorkerCommand,
    WorkerQueueStore,
)
from .run import (
    ExecutionResult,
    ExecutorFn,
    ProgressUpdate,
    RunControl,
    _dedupe_job_output,
    _remove_failed_partial_output,
    execute_ffmpeg_job,
    run_job_from_plan_job,
)
from .validation import cleanup_state_for_validation, validate_output, verify_plan_source


POLL_INTERVAL_SECONDS = 0.5


class TranscodeWorker:
    def __init__(
        self,
        *,
        history: HistoryStore | None = None,
        queue_store: WorkerQueueStore | None = None,
        state_dir: str | Path | None = None,
        executor: ExecutorFn | None = None,
        probe=None,
        poll_interval: float = POLL_INTERVAL_SECONDS,
    ) -> None:
        self.state_dir = Path(state_dir).expanduser() if state_dir else default_state_dir()
        self.history = history or HistoryStore(self.state_dir / "history.json")
        self.queue_store = queue_store or WorkerQueueStore(self.state_dir / "worker-queue.sqlite3")
        self.executor = executor or execute_ffmpeg_job
        self.probe = probe
        self.poll_interval = poll_interval
        self.stop_requested = threading.Event()
        self._active_control: RunControl | None = None

    def run_forever(self) -> None:
        self.queue_store.set_worker_state(
            pid=os.getpid(),
            status="starting",
            active_run_id=None,
            started_at=utc_now(),
            heartbeat_at=utc_now(),
        )
        self.recover_interrupted_runs()
        while not self.stop_requested.is_set():
            run = self._next_active_run()
            if run is None:
                self.queue_store.heartbeat(status="idle", active_run_id=None)
                self.stop_requested.wait(self.poll_interval)
                continue
            self._run_queue(run.id)
        self.queue_store.heartbeat(status="stopped", active_run_id=None)

    def stop(self) -> None:
        self.stop_requested.set()
        if self._active_control:
            self._active_control.cancel()

    def recover_interrupted_runs(self) -> None:
        for run in self.history.list_runs():
            if not self.queue_store.has_plan(run.id):
                continue
            if run.status == "canceling":
                _cancel_unfinished_jobs(run)
                run.status = "canceled"
                run.completed_at = utc_now()
                run.active_job_id = None
                run.pause_after_current = False
                _update_progress(run)
                self.history.upsert_run(run)
                continue
            if run.status != "running":
                continue
            interrupted = False
            for job in run.jobs:
                if job.status == "running":
                    _remove_failed_partial_output(
                        Path(job.output_path),
                        source_path=Path(job.source_path),
                    )
                    job.status = "failed"
                    job.reason = "Worker restarted before job completed"
                    job.ended_at = utc_now()
                    interrupted = True
            if interrupted:
                run.status = "paused" if any(job.status == "queued" for job in run.jobs) else _terminal_status(run)
                run.active_job_id = None
                run.pause_after_current = False
                _update_progress(run)
                self.history.upsert_run(run)

    def _run_queue(self, run_id: str) -> None:
        while not self.stop_requested.is_set():
            stored = self.queue_store.load_plan(run_id)
            if stored is None:
                return
            plan, encoder = stored
            run = self.history.get_run(run_id)
            if run is None or run.status not in {"queued", "running", "paused", "canceling"}:
                return
            run, reconciled = _reconcile_run_jobs_from_plan(run, plan.jobs)
            if reconciled:
                self.history.upsert_run(run)

            run = self._apply_commands(run.id) or run
            if run.status == "canceling":
                _cancel_unfinished_jobs(run)
                run.status = "canceled"
                run.completed_at = utc_now()
                run.active_job_id = None
                run.pause_after_current = False
                _update_progress(run)
                self.history.upsert_run(run)
                self.queue_store.heartbeat(status="idle", active_run_id=None)
                return

            if run.status == "paused":
                self.queue_store.heartbeat(status="paused", active_run_id=run.id)
                self.stop_requested.wait(self.poll_interval)
                continue

            if run.status == "queued":
                run.status = "running"
                self.history.upsert_run(run)

            job = next((item for item in run.jobs if item.status == "queued"), None)
            if job is None:
                run.status = _terminal_status(run)
                run.completed_at = utc_now()
                run.active_job_id = None
                run.pause_after_current = False
                _update_progress(run)
                self.history.upsert_run(run)
                self.queue_store.heartbeat(status="idle", active_run_id=None)
                return

            plan_job = _find_plan_job(plan.jobs, job)
            if plan_job is None:
                job.status = "failed"
                job.reason = "Worker queue plan is missing this job"
                job.ended_at = utc_now()
                _update_progress(run)
                self.history.upsert_run(run)
                continue

            self._execute_job(run, job, plan_job, encoder)

    def _execute_job(
        self,
        run: RunRecord,
        job: RunJobRecord,
        plan_job: PlanJob,
        encoder: str,
    ) -> None:
        reserved_outputs: set[Path] = set()
        for item in run.jobs:
            if item.job_id == job.job_id:
                break
            reserved_outputs.add(Path(item.output_path))
        effective_job = _dedupe_job_output(plan_job, reserved_outputs)
        if effective_job.output_path != plan_job.output_path:
            self._replace_plan_job(run.id, effective_job, encoder)

        # Pre-encode gate only — never touches a job already mid-ffmpeg.
        source_check = verify_plan_source(effective_job)
        if not source_check.ok:
            job.status = "failed"
            job.reason = source_check.reason
            job.ended_at = utc_now()
            job.cleanup_state = "validation_failed"
            job.validation_status = "invalid"
            _update_progress(run)
            self.history.upsert_run(run)
            return

        control = RunControl()
        self._active_control = control
        job.output_path = effective_job.output_path
        job.log_path = str(self.state_dir / "logs" / f"{run.id}-{job.job_id}.log")
        job.started_at = utc_now()
        job.status = "running"
        job.reason = "Running"
        run.status = "running"
        run.active_job_id = job.job_id
        run.pause_after_current = False
        _update_progress(run)
        self.history.upsert_run(run)
        self.queue_store.heartbeat(status="running", active_run_id=run.id)
        output_existed_before = Path(effective_job.output_path).exists()

        stop_polling = threading.Event()
        command_thread = threading.Thread(
            target=self._poll_commands_for_active_job,
            args=(run.id, control, stop_polling),
            daemon=True,
        )
        command_thread.start()
        try:
            result = self.executor(
                effective_job,
                Path(job.log_path),
                control,
                lambda percent: self._set_job_progress(
                    run.id,
                    job.job_id,
                    job.source_path,
                    percent,
                ),
                effective_job.encoder or encoder or ENCODER_AV1_NVENC,
            )
        finally:
            stop_polling.set()
            command_thread.join(timeout=2)
            self._active_control = None

        current = self.history.get_run(run.id)
        if current is None:
            return
        current_job = _find_job(current, job.job_id, source_path=job.source_path)
        if current_job is None:
            return
        if control.cancel_requested or result.reason == "Canceled":
            _remove_failed_partial_output(
                Path(current_job.output_path),
                source_path=Path(current_job.source_path),
                existed_before=output_existed_before,
            )
            current_job.status = "canceled"
            current_job.reason = "Canceled"
            current.status = "canceled"
            current.completed_at = utc_now()
            current.active_job_id = None
            current.pause_after_current = False
            _cancel_unfinished_jobs(current)
            _update_progress(current)
            self.history.upsert_run(current)
            return
        if result.returncode != 0:
            _remove_failed_partial_output(
                Path(current_job.output_path),
                source_path=Path(current_job.source_path),
                existed_before=output_existed_before,
            )
            current_job.status = "failed"
            current_job.reason = result.reason
            current_job.ended_at = utc_now()
            _update_progress(current)
            self.history.upsert_run(current)
            self._pause_if_requested_after_current(current, control)
            return

        validation = validate_output(
            effective_job.source_path,
            effective_job.output_path,
            original_size_bytes=effective_job.original_size_bytes,
            probe=self.probe,
        )
        current_job.output_size_bytes = validation.output_size_bytes
        current_job.savings_bytes = validation.savings_bytes
        current_job.savings_ratio = validation.savings_ratio
        current_job.validation_status = "valid" if validation.valid else "invalid"
        current_job.cleanup_state = cleanup_state_for_validation(validation)
        current_job.ended_at = utc_now()
        if validation.valid:
            current_job.status = "success"
            current_job.reason = validation.reason
            current_job.progress_percent = 100.0
        else:
            current_job.status = "failed"
            current_job.reason = validation.reason
        _update_progress(current)
        self.history.upsert_run(current)
        self._pause_if_requested_after_current(current, control)

    def _pause_if_requested_after_current(self, run: RunRecord, control: RunControl) -> None:
        if any(job.status == "queued" for job in run.jobs) and control.activate_pause_after_current():
            run.status = "paused"
            run.active_job_id = None
            run.pause_after_current = False
            self.history.upsert_run(run)

    def _replace_plan_job(self, run_id: str, job: PlanJob, encoder: str) -> None:
        stored = self.queue_store.load_plan(run_id)
        if stored is None:
            return
        plan, _stored_encoder = stored
        plan.jobs[:] = [job if item.id == job.id else item for item in plan.jobs]
        self.queue_store.save_plan(run_id, plan, encoder=encoder)

    def _set_job_progress(
        self,
        run_id: str,
        job_id: str,
        source_path: str,
        update: ProgressUpdate,
    ) -> None:
        run = self.history.get_run(run_id)
        if run is None:
            return
        job = _find_job(run, job_id, source_path=source_path)
        if job is None:
            return
        if isinstance(update, dict):
            if "percent" in update and update["percent"] is not None:
                job.progress_percent = float(update["percent"])
            if "speed" in update:
                job.progress_speed = _optional_float(update["speed"])
            if "eta_seconds" in update:
                job.progress_eta_seconds = _optional_int(update["eta_seconds"])
            if "indeterminate" in update:
                job.progress_indeterminate = bool(update["indeterminate"])
        else:
            job.progress_percent = float(update)
            job.progress_indeterminate = False
        _update_progress(run)
        self.history.upsert_run(run)

    def _poll_commands_for_active_job(
        self,
        run_id: str,
        control: RunControl,
        stop_polling: threading.Event,
    ) -> None:
        while not stop_polling.is_set() and not self.stop_requested.is_set():
            self._apply_commands(run_id, control=control)
            stop_polling.wait(self.poll_interval)

    def _apply_commands(self, run_id: str, control: RunControl | None = None) -> RunRecord | None:
        commands = self.queue_store.pending_commands(run_id)
        run = self.history.get_run(run_id)
        if run is None:
            for command in commands:
                self.queue_store.mark_command_handled(command.id)
            return None
        for command in commands:
            run = self._apply_command(run, command, control=control)
            self.queue_store.mark_command_handled(command.id)
        return run

    def _apply_command(
        self,
        run: RunRecord,
        command: WorkerCommand,
        *,
        control: RunControl | None = None,
    ) -> RunRecord:
        if command.command == COMMAND_CANCEL:
            if control is not None:
                control.cancel()
            if run.status in {"queued", "running", "paused"}:
                run.status = "canceling"
                run.pause_after_current = False
                self.history.upsert_run(run)
        elif command.command == COMMAND_PAUSE:
            if control is not None:
                control.pause()
            if run.status in {"queued", "running"}:
                run.status = "paused"
                run.pause_after_current = False
                self.history.upsert_run(run)
        elif command.command == COMMAND_PAUSE_AFTER_CURRENT:
            running_job = any(job.status == "running" for job in run.jobs)
            if control is not None and running_job:
                control.pause_after_current()
                run.pause_after_current = True
            elif run.status in {"queued", "running"}:
                if control is not None:
                    control.pause()
                run.status = "paused"
                run.pause_after_current = False
            self.history.upsert_run(run)
        elif command.command == COMMAND_RESUME:
            if control is not None:
                control.resume()
            if run.status in {"queued", "running", "paused"}:
                run.status = "running"
                run.pause_after_current = False
                self.history.upsert_run(run)
        return run

    def _next_active_run(self) -> RunRecord | None:
        return next(
            (
                run
                for run in self.history.list_runs()
                if run.status in {"queued", "running", "paused", "canceling"}
                and self.queue_store.has_plan(run.id)
            ),
            None,
        )


def main() -> int:
    state_dir = default_state_dir()
    state_dir.mkdir(parents=True, exist_ok=True)
    with _worker_lock(state_dir):
        worker = TranscodeWorker(state_dir=state_dir)

        def handle_stop(_signum, _frame) -> None:
            worker.stop()

        signal.signal(signal.SIGINT, handle_stop)
        signal.signal(signal.SIGTERM, handle_stop)
        worker.run_forever()
    return 0


@contextmanager
def _worker_lock(state_dir: Path) -> Iterator[None]:
    lock_path = state_dir / "worker.lock"
    with lock_path.open("w", encoding="utf-8") as handle:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise SystemExit("media-transcode worker is already running") from exc
        handle.write(str(os.getpid()))
        handle.flush()
        yield


def _find_plan_job(jobs: list[PlanJob], job: RunJobRecord) -> PlanJob | None:
    exact = next(
        (
            item
            for item in jobs
            if item.id == job.job_id and item.source_path == job.source_path
        ),
        None,
    )
    if exact is not None:
        return exact
    return next((item for item in jobs if item.source_path == job.source_path), None)


def _reconcile_run_jobs_from_plan(
    run: RunRecord,
    plan_jobs: list[PlanJob],
) -> tuple[RunRecord, bool]:
    existing_sources = {job.source_path for job in run.jobs}
    plan_id_counts = _plan_id_counts(plan_jobs)
    missing = [
        run_job_from_plan_job(job)
        for job in plan_jobs
        if job.source_path not in existing_sources and plan_id_counts.get(job.id, 0) == 1
    ]
    if not missing:
        return run, False
    run.jobs.extend(missing)
    run.plan_summary = {**run.plan_summary, "jobs": len(run.jobs)}
    _update_progress(run)
    return run, True


def _plan_id_counts(plan_jobs: list[PlanJob]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for job in plan_jobs:
        counts[job.id] = counts.get(job.id, 0) + 1
    return counts


def _find_job(
    run: RunRecord,
    job_id: str,
    *,
    source_path: str | None = None,
) -> RunJobRecord | None:
    return next(
        (
            job
            for job in run.jobs
            if job.job_id == job_id and (source_path is None or job.source_path == source_path)
        ),
        None,
    )


def _update_progress(run: RunRecord) -> None:
    if not run.jobs:
        run.progress_percent = 100.0
        return
    run.progress_percent = sum(job.progress_percent for job in run.jobs) / len(run.jobs)


def _optional_float(value) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _optional_int(value) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _cancel_unfinished_jobs(run: RunRecord) -> None:
    for job in run.jobs:
        if job.status in {"queued", "running"}:
            job.status = "canceled"
            job.reason = "Canceled"
            job.ended_at = utc_now()


def _terminal_status(run: RunRecord) -> str:
    if not run.jobs:
        return "canceled"
    if all(job.status == "success" for job in run.jobs):
        return "success"
    if any(job.status == "canceled" for job in run.jobs):
        return "canceled"
    return "failed"


if __name__ == "__main__":
    raise SystemExit(main())
