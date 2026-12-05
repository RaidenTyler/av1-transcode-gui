from __future__ import annotations

import os
import shlex
import signal
import subprocess
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from .constants import default_state_dir
from .history import HistoryStore
from .models import PlanJob, PlanResult, RunJobRecord, RunRecord, utc_now
from .paths import dedupe_path
from .presets import ENCODER_AV1_NVENC
from .presets import build_ffmpeg_command, resolve_encoder
from .probe import ProbeError, probe_file
from .validation import cleanup_state_for_validation, validate_output, verify_plan_source


@dataclass(frozen=True)
class ExecutionResult:
    returncode: int
    reason: str
    encoder: str


class RunControl:
    def __init__(self) -> None:
        self.cancel_requested = False
        self.pause_requested = False
        self.pause_after_current_requested = False
        self._process: subprocess.Popen[str] | None = None
        self._paused_pid: int | None = None
        self._lock = threading.Lock()

    def set_process(self, process: subprocess.Popen[str] | None) -> None:
        with self._lock:
            self._process = process
            if process is None:
                self._paused_pid = None

    def cancel(self) -> None:
        with self._lock:
            self.cancel_requested = True
            process = self._process
            paused_pid = self._paused_pid
            self.pause_requested = False
            self.pause_after_current_requested = False
            self._paused_pid = None
        if process and process.poll() is None:
            if paused_pid == process.pid:
                os.kill(process.pid, signal.SIGCONT)
            process.terminate()

    def pause(self) -> None:
        with self._lock:
            self.pause_requested = True
            self.pause_after_current_requested = False
            process = self._process
            if process and process.poll() is None and self._paused_pid != process.pid:
                os.kill(process.pid, signal.SIGSTOP)
                self._paused_pid = process.pid

    def pause_after_current(self) -> None:
        with self._lock:
            self.pause_after_current_requested = True

    def activate_pause_after_current(self) -> bool:
        with self._lock:
            if not self.pause_after_current_requested:
                return False
            self.pause_after_current_requested = False
            self.pause_requested = True
            return True

    def resume(self) -> None:
        with self._lock:
            self.pause_requested = False
            self.pause_after_current_requested = False
            process = self._process
            paused_pid = self._paused_pid
            if process and paused_pid and process.poll() is None:
                os.kill(process.pid, signal.SIGCONT)
            self._paused_pid = None

    def is_paused(self) -> bool:
        with self._lock:
            return self.pause_requested

    def is_pause_after_current_requested(self) -> bool:
        with self._lock:
            return self.pause_after_current_requested


ProgressUpdate = float | dict[str, Any]
ProgressCallback = Callable[[ProgressUpdate], None]

ExecutorFn = Callable[[PlanJob, Path, RunControl, ProgressCallback, str], ExecutionResult]


def create_queued_run(
    plan: PlanResult,
    *,
    history: HistoryStore | None = None,
) -> RunRecord:
    from .payload_compact import compact_run_settings

    run_id = f"run-{uuid4().hex[:12]}"
    log_path = default_state_dir() / "logs" / f"{run_id}.log"
    job_paths = {job.source_path for job in plan.jobs}
    settings = compact_run_settings(plan.settings.to_dict(), job_source_paths=job_paths)
    record = RunRecord(
        id=run_id,
        created_at=utc_now(),
        status="queued",
        plan_summary=plan.summary,
        settings=settings,
        skipped=plan.skipped,
        log_path=str(log_path),
        jobs=[run_job_from_plan_job(job) for job in plan.jobs],
        warnings=[*plan.warnings],
    )
    if history:
        history.upsert_run(record)
    return record


def run_job_from_plan_job(job: PlanJob) -> RunJobRecord:
    return RunJobRecord(
        job_id=job.id,
        source_path=job.source_path,
        output_path=job.output_path,
        status="queued",
        cleanup_state="pending",
        original_size_bytes=job.original_size_bytes,
        output_mode=job.output_mode,
        cleanup_review_required=job.cleanup_review_required,
        replacement_target_path=job.replacement_target_path,
        quality_value=job.quality_value,
        encoder=job.encoder,
        analysis_status=job.analysis_status,
        analysis_reason=job.analysis_reason,
        estimated_output_size_bytes=job.estimated_output_size_bytes,
        estimated_savings_ratio=job.estimated_savings_ratio,
        source_codec_label=job.codec_label or job.codec_name,
        duration_seconds=job.duration_seconds,
        reason="Queued",
    )


def run_plan_sync(
    plan: PlanResult,
    *,
    history: HistoryStore | None = None,
    encoder: str = ENCODER_AV1_NVENC,
    state_dir: str | Path | None = None,
    control: RunControl | None = None,
    executor: ExecutorFn | None = None,
    run: RunRecord | None = None,
    probe=None,
) -> RunRecord:
    store = history
    root = Path(state_dir).expanduser() if state_dir else default_state_dir()
    root.mkdir(parents=True, exist_ok=True)
    (root / "logs").mkdir(parents=True, exist_ok=True)
    control = control or RunControl()
    execute = executor or execute_ffmpeg_job

    run = run or create_queued_run(plan)
    run.status = "running"
    run.log_path = str(root / "logs" / f"{run.id}.log")
    _persist(store, run)

    reserved_outputs: set[Path] = set()
    index = 0
    while index < len(plan.jobs):
        plan_job = plan.jobs[index]
        job = run.jobs[index]
        if control.cancel_requested:
            _mark_job(job, "canceled", "Canceled before start")
            run.status = "canceled"
            _update_progress(run)
            _persist(store, run)
            index += 1
            continue

        while control.is_paused() and not control.cancel_requested:
            if run.status != "paused":
                run.status = "paused"
                run.pause_after_current = False
                _persist(store, run)
            time.sleep(0.2)
        if control.cancel_requested:
            continue
        if run.status == "paused":
            run.status = "running"
            run.pause_after_current = False
            _persist(store, run)

        effective_job = _dedupe_job_output(plan_job, reserved_outputs)
        source_check = verify_plan_source(effective_job)
        if not source_check.ok:
            job.output_path = effective_job.output_path
            job.started_at = utc_now()
            job.ended_at = utc_now()
            job.status = "failed"
            job.reason = source_check.reason
            job.cleanup_state = "validation_failed"
            job.validation_status = "invalid"
            job.progress_percent = 0.0
            run.active_job_id = None
            _update_progress(run)
            _persist(store, run)
            index += 1
            if index < len(plan.jobs) and control.activate_pause_after_current():
                run.status = "paused"
                run.pause_after_current = False
                _persist(store, run)
            continue

        job.output_path = effective_job.output_path
        job.log_path = str(root / "logs" / f"{run.id}-{job.job_id}.log")
        job.started_at = utc_now()
        job.status = "running"
        job.reason = "Running"
        run.active_job_id = job.job_id
        run.pause_after_current = control.is_pause_after_current_requested()
        _update_progress(run)
        _persist(store, run)
        output_existed_before = Path(effective_job.output_path).exists()

        result = execute(
            effective_job,
            Path(job.log_path),
            control,
            lambda percent, record=job, current_run=run: _set_job_progress(
                record,
                current_run,
                percent,
                store,
            ),
            effective_job.encoder or encoder,
        )
        if control.cancel_requested or result.reason == "Canceled":
            _remove_failed_partial_output(
                Path(job.output_path),
                source_path=Path(job.source_path),
                existed_before=output_existed_before,
            )
            _mark_job(job, "canceled", "Canceled")
            _cancel_unfinished_jobs(run)
            run.status = "canceled"
            _update_progress(run)
            _persist(store, run)
            break
        if result.returncode != 0:
            _remove_failed_partial_output(
                Path(job.output_path),
                source_path=Path(job.source_path),
                existed_before=output_existed_before,
            )
            _mark_job(job, "failed", result.reason)
            job.ended_at = utc_now()
            _update_progress(run)
            _persist(store, run)
            index += 1
            if index < len(plan.jobs) and control.activate_pause_after_current():
                run.status = "paused"
                run.active_job_id = None
                run.pause_after_current = False
                _persist(store, run)
            continue

        validation = validate_output(
            effective_job.source_path,
            effective_job.output_path,
            original_size_bytes=effective_job.original_size_bytes,
            probe=probe,
        )
        job.output_size_bytes = validation.output_size_bytes
        job.savings_bytes = validation.savings_bytes
        job.savings_ratio = validation.savings_ratio
        job.validation_status = "valid" if validation.valid else "invalid"
        job.cleanup_state = cleanup_state_for_validation(validation)
        job.ended_at = utc_now()
        if validation.valid:
            _mark_job(job, "success", validation.reason)
            job.progress_percent = 100.0
        else:
            _mark_job(job, "failed", validation.reason)
        _update_progress(run)
        _persist(store, run)
        index += 1
        if index < len(plan.jobs) and control.activate_pause_after_current():
            run.status = "paused"
            run.active_job_id = None
            run.pause_after_current = False
            _persist(store, run)

    if run.status not in {"canceled"}:
        run.status = "success" if all(job.status == "success" for job in run.jobs) else "failed"
    run.completed_at = utc_now()
    run.active_job_id = None
    run.pause_after_current = False
    _update_progress(run)
    _persist(store, run)
    return run


def execute_ffmpeg_job(
    job: PlanJob,
    log_path: Path,
    control: RunControl,
    progress_callback: ProgressCallback,
    encoder: str = ENCODER_AV1_NVENC,
) -> ExecutionResult:
    Path(job.output_path).parent.mkdir(parents=True, exist_ok=True)
    output_existed_before = Path(job.output_path).exists()
    effective_encoder = job.encoder or encoder
    selected_encoder = _encoder_attempt(effective_encoder)
    with log_path.open("a", encoding="utf-8") as log_file:
        command = build_ffmpeg_command(
            job_with_audio_metadata(job),
            encoder=selected_encoder,
        )
        log_file.write(f"$ {shlex.join(command)}\n")
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=log_file,
            text=True,
            bufsize=1,
        )
        control.set_process(process)
        try:
            progress_state: dict[str, float] = {}
            if process.stdout:
                for line in process.stdout:
                    if control.cancel_requested:
                        process.terminate()
                        break
                    _handle_progress_line(line.strip(), job, progress_callback, progress_state)
            returncode = process.wait()
        finally:
            if process.stdout:
                process.stdout.close()
            control.set_process(None)
        if control.cancel_requested:
            _remove_failed_partial_output(
                Path(job.output_path),
                source_path=Path(job.source_path),
                existed_before=output_existed_before,
            )
            return ExecutionResult(returncode=returncode, reason="Canceled", encoder=selected_encoder)
        if returncode == 0:
            return ExecutionResult(returncode=0, reason="Transcode complete", encoder=selected_encoder)
        _remove_failed_partial_output(
            Path(job.output_path),
            source_path=Path(job.source_path),
            existed_before=output_existed_before,
        )
        return ExecutionResult(
            returncode=returncode,
            reason=f"ffmpeg failed with {selected_encoder}",
            encoder=selected_encoder,
        )


def job_with_audio_metadata(job: PlanJob) -> PlanJob:
    if job.audio_codecs is not None:
        return job
    try:
        audio_codecs = probe_file(job.source_path).audio_codecs
    except (OSError, ProbeError):
        return job
    return replace(job, audio_codecs=audio_codecs)


def _remove_failed_partial_output(
    output_path: Path,
    *,
    source_path: Path | None = None,
    existed_before: bool = False,
) -> None:
    if existed_before:
        return
    if source_path is not None and output_path.resolve(strict=False) == source_path.resolve(strict=False):
        return
    try:
        if output_path.exists() and output_path.is_file():
            output_path.unlink()
    except OSError:
        pass


def _encoder_attempt(encoder: str) -> str:
    return resolve_encoder(encoder)


def _handle_progress_line(
    line: str,
    job: PlanJob,
    progress_callback: ProgressCallback,
    progress_state: dict[str, float] | None = None,
) -> None:
    if progress_state is None:
        progress_state = {}
    if line.startswith("speed="):
        speed = _parse_ffmpeg_speed(line.split("=", 1)[1])
        if speed is None:
            return
        progress_state["speed"] = speed
        update: dict[str, Any] = {"speed": speed}
        if not job.duration_seconds:
            update["indeterminate"] = True
        elapsed_seconds = progress_state.get("elapsed_seconds")
        eta_seconds = _eta_seconds(job.duration_seconds, elapsed_seconds, speed)
        if eta_seconds is not None:
            update["eta_seconds"] = eta_seconds
        progress_callback(update)
        return
    if not (line.startswith("out_time_ms=") or line.startswith("out_time_us=")):
        return
    try:
        elapsed_seconds = int(line.split("=", 1)[1]) / 1_000_000
    except ValueError:
        return
    progress_state["elapsed_seconds"] = elapsed_seconds
    if not job.duration_seconds:
        progress_callback({"indeterminate": True})
        return
    percent = max(0.0, min(99.0, (elapsed_seconds / job.duration_seconds) * 100))
    speed = progress_state.get("speed")
    update: dict[str, Any] = {"percent": percent, "indeterminate": False}
    if speed is not None:
        update["speed"] = speed
    eta_seconds = _eta_seconds(job.duration_seconds, elapsed_seconds, speed)
    if eta_seconds is not None:
        update["eta_seconds"] = eta_seconds
    progress_callback(update)


def _parse_ffmpeg_speed(value: str) -> float | None:
    normalized = value.strip().removesuffix("x")
    try:
        speed = float(normalized)
    except ValueError:
        return None
    return speed if speed > 0 else None


def _eta_seconds(
    duration_seconds: float | None,
    elapsed_seconds: float | None,
    speed: float | None,
) -> int | None:
    if not duration_seconds or elapsed_seconds is None or not speed:
        return None
    remaining = max(0.0, duration_seconds - elapsed_seconds)
    return int(round(remaining / speed))


def _optional_float(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _optional_int(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _dedupe_job_output(job: PlanJob, reserved_outputs: set[Path]) -> PlanJob:
    output = Path(job.output_path)
    deduped = dedupe_path(output, Path.exists, reserved_outputs)
    reserved_outputs.add(deduped)
    if deduped == output:
        return job
    return replace(
        job,
        output_path=str(deduped),
        temp_output_path=str(deduped) if job.temp_output_path else None,
    )


def _set_job_progress(
    job: RunJobRecord,
    run: RunRecord,
    update: ProgressUpdate,
    history: HistoryStore | None,
) -> None:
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
    _persist(history, run)


def _mark_job(job: RunJobRecord, status: str, reason: str) -> None:
    job.status = status
    job.reason = reason


def _cancel_unfinished_jobs(run: RunRecord) -> None:
    for job in run.jobs:
        if job.status in {"queued", "running"}:
            _mark_job(job, "canceled", "Canceled")
            job.ended_at = utc_now()


def _update_progress(run: RunRecord) -> None:
    if not run.jobs:
        run.progress_percent = 100.0
        return
    run.progress_percent = sum(job.progress_percent for job in run.jobs) / len(run.jobs)


def _persist(history: HistoryStore | None, run: RunRecord) -> None:
    if history:
        history.upsert_run(run)
