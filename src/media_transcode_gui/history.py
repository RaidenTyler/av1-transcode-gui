from __future__ import annotations

import fcntl
import json
import tempfile
import threading
from contextlib import contextmanager
from datetime import UTC, datetime
from json import JSONDecodeError
from pathlib import Path
from typing import Iterator

from .constants import default_state_dir
from .models import RunRecord

_WARNINGS_BY_PATH: dict[Path, str] = {}
TERMINAL_JOB_STATUSES = {"success", "failed", "canceled"}
TERMINAL_RUN_STATUSES = {"success", "failed", "canceled"}


class HistoryStore:
    def __init__(self, path: str | Path | None = None) -> None:
        if path is None:
            path = default_state_dir() / "history.json"
        self.path = Path(path).expanduser()
        self._lock = threading.RLock()
        self.last_warning: str | None = _WARNINGS_BY_PATH.get(self.path)
        self._runs_cache: list[RunRecord] | None = None
        self._runs_cache_mtime_ns: int | None = None

    def list_runs(self) -> list[RunRecord]:
        with self._locked():
            return self._list_runs_unlocked()

    def _list_runs_unlocked(self) -> list[RunRecord]:
        if not self.path.exists():
            self.last_warning = self.last_warning or _WARNINGS_BY_PATH.get(self.path)
            self._runs_cache = []
            self._runs_cache_mtime_ns = None
            return []
        try:
            mtime_ns = self.path.stat().st_mtime_ns
        except OSError:
            mtime_ns = None
        if (
            self._runs_cache is not None
            and mtime_ns is not None
            and self._runs_cache_mtime_ns == mtime_ns
        ):
            # Return copies so callers cannot mutate the shared cache in place.
            return [RunRecord.from_dict(run.to_dict()) for run in self._runs_cache]
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except JSONDecodeError as exc:
            self._preserve_corrupt_file(f"History file was corrupt: {exc.msg}")
            self._runs_cache = []
            self._runs_cache_mtime_ns = None
            return []
        except OSError:
            return []
        if not isinstance(payload, dict):
            self._preserve_corrupt_file("History file was not a JSON object")
            self._runs_cache = []
            self._runs_cache_mtime_ns = None
            return []
        runs = [RunRecord.from_dict(item) for item in payload.get("runs", [])]
        # One-shot / opportunistic rewrite: drop multi‑MB analysis blobs from disk.
        if any(_run_settings_need_compact(run) for run in runs):
            runs = [_compact_run_record(run) for run in runs]
            try:
                self._write_runs_unlocked(runs)
            except OSError:
                # Read path must stay available even if rewrite fails.
                pass
        else:
            self._runs_cache = [RunRecord.from_dict(run.to_dict()) for run in runs]
            self._runs_cache_mtime_ns = mtime_ns
        return [RunRecord.from_dict(run.to_dict()) for run in runs]

    def _preserve_corrupt_file(self, reason: str) -> None:
        timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        backup = self.path.with_name(f"{self.path.name}.corrupt-{timestamp}")
        try:
            self.path.replace(backup)
        except OSError:
            self.last_warning = f"{reason}; could not preserve corrupt history file"
            _WARNINGS_BY_PATH[self.path] = self.last_warning
            return
        self.last_warning = f"{reason}; preserved as {backup}"
        _WARNINGS_BY_PATH[self.path] = self.last_warning

    def append_run(self, record: RunRecord) -> None:
        with self._locked():
            runs = self._list_runs_unlocked()
            runs.append(record)
            self._write_runs_unlocked(runs)

    def get_run(self, run_id: str) -> RunRecord | None:
        with self._locked():
            return next((run for run in self._list_runs_unlocked() if run.id == run_id), None)

    def upsert_run(self, record: RunRecord, *, preserve_new_queued_jobs: bool = True) -> None:
        with self._locked():
            runs = self._list_runs_unlocked()
            compact_record = _compact_run_record(record)
            for index, existing in enumerate(runs):
                if existing.id == record.id:
                    runs[index] = _preserve_terminal_cleanup(
                        existing,
                        compact_record,
                        preserve_new_queued_jobs=preserve_new_queued_jobs,
                    )
                    self._write_runs_unlocked(runs)
                    return
            runs.append(compact_record)
            self._write_runs_unlocked(runs)

    def remove_job(
        self,
        run_id: str,
        job_id: str,
        *,
        source_path: str | None = None,
        output_path: str | None = None,
    ) -> bool:
        with self._locked():
            runs = self._list_runs_unlocked()
            changed = False
            next_runs: list[RunRecord] = []
            for run in runs:
                if run.id != run_id:
                    next_runs.append(run)
                    continue
                next_jobs = []
                removed = False
                for job in run.jobs:
                    if not removed and _job_matches(
                        job,
                        job_id,
                        source_path=source_path,
                        output_path=output_path,
                    ):
                        removed = True
                        continue
                    next_jobs.append(job)
                if not removed:
                    next_runs.append(run)
                    continue
                changed = True
                run.jobs = next_jobs
                if run.jobs:
                    next_runs.append(run)
            if changed:
                self._write_runs_unlocked(next_runs)
            return changed

    def write_runs(self, runs: list[RunRecord]) -> None:
        with self._locked():
            self._write_runs_unlocked(runs)

    def _write_runs_unlocked(self, runs: list[RunRecord]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"runs": [run.to_dict() for run in runs]}
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=self.path.parent,
            prefix=f"{self.path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            json.dump(payload, handle, indent=2)
            temp_path = Path(handle.name)
        temp_path.replace(self.path)
        try:
            self._runs_cache = [RunRecord.from_dict(run.to_dict()) for run in runs]
            self._runs_cache_mtime_ns = self.path.stat().st_mtime_ns
        except OSError:
            self._runs_cache = [RunRecord.from_dict(run.to_dict()) for run in runs]
            self._runs_cache_mtime_ns = None

    def clear(self) -> None:
        with self._locked():
            runs = self._list_runs_unlocked()
            for run in runs:
                for job in run.jobs:
                    if _job_is_history_visible(job):
                        job.hidden_from_history = True
            self._write_runs_unlocked(runs)

    def clear_except(self, run_id: str) -> None:
        with self._locked():
            runs = self._list_runs_unlocked()
            for run in runs:
                if run.id == run_id:
                    continue
                for job in run.jobs:
                    if _job_is_history_visible(job):
                        job.hidden_from_history = True
            self._write_runs_unlocked(runs)

    def clear_except_active_pending(self, run_id: str) -> None:
        with self._locked():
            runs = self._list_runs_unlocked()
            for run in runs:
                if run.id != run_id:
                    for job in run.jobs:
                        if _job_is_history_visible(job):
                            job.hidden_from_history = True
                    continue
                for job in run.jobs:
                    if _job_has_terminal_cleanup(job):
                        job.hidden_from_history = True
            self._write_runs_unlocked(runs)

    def select_runs(
        self,
        *,
        limit: int | None = None,
        protect_run_id: str | None = None,
        include_hidden_jobs: bool = True,
    ) -> list[RunRecord]:
        """Return newest-first runs for API payloads.

        Always includes ``protect_run_id`` (active queue) even when outside the
        limit window. Does not mutate disk.
        """
        runs = self.list_runs()
        if not include_hidden_jobs:
            for run in runs:
                run.jobs = [job for job in run.jobs if not getattr(job, "hidden_from_history", False)]
            runs = [run for run in runs if run.jobs]
        ordered = sorted(runs, key=lambda run: str(run.created_at or ""), reverse=True)
        if limit is None or limit <= 0 or len(ordered) <= limit:
            return ordered
        selected = ordered[:limit]
        selected_ids = {run.id for run in selected}
        if protect_run_id and protect_run_id not in selected_ids:
            protected = next((run for run in ordered if run.id == protect_run_id), None)
            if protected is not None:
                selected = [protected, *selected[: max(0, limit - 1)]]
        return selected

    def hide_settled_jobs(
        self,
        *,
        older_than_days: int = 30,
        protect_run_id: str | None = None,
    ) -> int:
        """Soft-hide settled jobs older than cutoff. Never deletes files or runs."""
        if older_than_days < 1:
            return 0
        cutoff = datetime.now(UTC).timestamp() - (older_than_days * 86400)
        hidden = 0
        with self._locked():
            runs = self._list_runs_unlocked()
            for run in runs:
                if protect_run_id and run.id == protect_run_id:
                    continue
                for job in run.jobs:
                    if getattr(job, "hidden_from_history", False):
                        continue
                    if not _job_is_settled_for_archive(job):
                        continue
                    stamp = job.ended_at or job.started_at or run.completed_at or run.created_at
                    if not stamp or _parse_iso_timestamp(stamp) > cutoff:
                        continue
                    job.hidden_from_history = True
                    hidden += 1
            if hidden:
                self._write_runs_unlocked(runs)
        return hidden

    @contextmanager
    def _locked(self) -> Iterator[None]:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            lock_path = self.path.with_name(f"{self.path.name}.lock")
            with lock_path.open("a", encoding="utf-8") as handle:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _job_matches(
    job,
    job_id: str,
    *,
    source_path: str | None = None,
    output_path: str | None = None,
) -> bool:
    if job.job_id != job_id:
        return False
    if source_path is not None and job.source_path != source_path:
        return False
    if output_path is not None and job.output_path != output_path:
        return False
    return True


def _compact_run_record(record: RunRecord) -> RunRecord:
    """Drop bulk analysis blobs from stored run settings (job paths only, slim fields)."""
    from .payload_compact import compact_run_settings

    paths = {job.source_path for job in record.jobs}
    record.settings = compact_run_settings(dict(record.settings or {}), job_source_paths=paths)
    return record


def _run_settings_need_compact(record: RunRecord) -> bool:
    settings = record.settings if isinstance(record.settings, dict) else {}
    recommendations = settings.get("analysis_recommendations")
    if not isinstance(recommendations, dict) or not recommendations:
        return False
    job_paths = {job.source_path for job in record.jobs}
    if any(path not in job_paths for path in recommendations):
        return True
    for recommendation in recommendations.values():
        if not isinstance(recommendation, dict):
            continue
        if any(
            key in recommendation
            for key in ("windows", "size_windows", "phase_timings", "matched_history")
        ):
            return True
        candidates = recommendation.get("candidates")
        if isinstance(candidates, list) and len(candidates) > 1:
            return True
        if isinstance(candidates, list):
            for candidate in candidates:
                if isinstance(candidate, dict) and (
                    "sample_vmaf_scores" in candidate
                    or "source_sample_size_bytes" in candidate
                ):
                    return True
    return False


def _preserve_terminal_cleanup(
    existing: RunRecord,
    incoming: RunRecord,
    *,
    preserve_new_queued_jobs: bool,
) -> RunRecord:
    if existing.status in TERMINAL_RUN_STATUSES and incoming.status not in TERMINAL_RUN_STATUSES:
        incoming.status = existing.status
        incoming.completed_at = existing.completed_at
        incoming.active_job_id = existing.active_job_id
        incoming.progress_percent = existing.progress_percent
        incoming.pause_after_current = existing.pause_after_current
    terminal_by_identity = {
        _job_identity(job): job
        for job in existing.jobs
        if _job_has_terminal_state(job)
    }
    for job in incoming.jobs:
        previous = terminal_by_identity.get(_job_identity(job))
        if previous is not None:
            _preserve_previous_job_state(job, previous)
            continue
        if _job_looks_already_replaced(job):
            job.cleanup_state = "cleaned"
            job.cleanup_result = "Original already replaced"
            job.reason = "Original already replaced"
            job.output_path = job.source_path
    if preserve_new_queued_jobs:
        _preserve_newly_queued_jobs(existing, incoming)
    return incoming


def _job_has_terminal_state(job) -> bool:
    return job.status in TERMINAL_JOB_STATUSES or _job_has_terminal_cleanup(job)


def _preserve_previous_job_state(job, previous) -> None:
    if previous.status in TERMINAL_JOB_STATUSES and job.status not in TERMINAL_JOB_STATUSES:
        job.status = previous.status
        job.validation_status = previous.validation_status
        job.output_size_bytes = previous.output_size_bytes
        job.savings_bytes = previous.savings_bytes
        job.savings_ratio = previous.savings_ratio
        job.progress_percent = previous.progress_percent
        job.progress_speed = previous.progress_speed
        job.progress_eta_seconds = previous.progress_eta_seconds
        job.progress_indeterminate = previous.progress_indeterminate
        job.started_at = previous.started_at
        job.ended_at = previous.ended_at
        job.log_path = previous.log_path
        job.cleanup_state = previous.cleanup_state
        job.cleanup_result = previous.cleanup_result
        job.reason = previous.reason
        job.output_path = previous.output_path
        job.hidden_from_history = previous.hidden_from_history
    if job.cleanup_state in {"cleaned", "output_deleted"}:
        return
    if _job_has_terminal_cleanup(previous):
        job.cleanup_state = previous.cleanup_state
        job.cleanup_result = previous.cleanup_result
        job.reason = previous.reason
        job.output_path = previous.output_path
        job.hidden_from_history = previous.hidden_from_history
        return
    if previous.status in TERMINAL_JOB_STATUSES and job.status == previous.status:
        job.reason = previous.reason


def _preserve_newly_queued_jobs(existing: RunRecord, incoming: RunRecord) -> None:
    if existing.status not in {"queued", "running", "paused", "canceling"}:
        return
    if incoming.status not in {"queued", "running", "paused", "canceling"}:
        return
    incoming_identities = {_job_identity(job) for job in incoming.jobs}
    preserved = [
        job
        for job in existing.jobs
        if job.status == "queued" and _job_identity(job) not in incoming_identities
    ]
    if not preserved:
        return
    incoming.jobs.extend(preserved)
    incoming.plan_summary = {
        **incoming.plan_summary,
        "jobs": len(incoming.jobs),
    }


def _job_identity(job) -> tuple[str, str]:
    return (job.job_id, job.source_path)


def _job_has_terminal_cleanup(job) -> bool:
    return job.cleanup_state in {
        "cleaned",
        "output_deleted",
        "not_enough_savings",
        "validation_failed",
    } or _job_looks_already_replaced(job)


def _job_is_history_visible(job) -> bool:
    return bool(job.status == "success" and job.output_size_bytes and not job.hidden_from_history)


def _job_is_settled_for_archive(job) -> bool:
    """Jobs safe to soft-hide: terminal cleanup or failed/canceled with no pending review."""
    if job.status not in TERMINAL_JOB_STATUSES:
        return False
    if job.cleanup_state == "review_pending":
        return False
    if job.status == "success":
        return job.cleanup_state in {
            "cleaned",
            "output_deleted",
            "not_enough_savings",
            "validation_failed",
            "pending",
        } or bool(job.hidden_from_history)
    return True


def _parse_iso_timestamp(value: str) -> float:
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text).timestamp()
    except ValueError:
        return 0.0


def _job_looks_already_replaced(job) -> bool:
    if job.status != "success":
        return False
    if not job.source_path or not job.output_path:
        return False
    if job.source_path == job.output_path:
        return job.cleanup_state == "cleaned"
    if job.output_mode != "replace_after_validation":
        return False
    if not job.output_size_bytes or not job.original_size_bytes:
        return False
    if job.output_size_bytes >= job.original_size_bytes:
        return False
    source = Path(job.source_path)
    output = Path(job.output_path)
    try:
        return (
            source.exists()
            and source.is_file()
            and source.stat().st_size == job.output_size_bytes
            and not output.exists()
        )
    except OSError:
        return False
