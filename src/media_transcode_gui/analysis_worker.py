from __future__ import annotations

import fcntl
import signal
import sys
import time
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .analysis import (
    AV1_ADAPTIVE_MAX_CQ,
    AV1_ADAPTIVE_MIN_CQ,
    AnalysisCanceled,
    SampleWindow,
    analyze_manual_cq,
    analyze_scan,
)
from .analysis_decisions import AnalysisDecisionStore
from .analysis_results import (
    analysis_result_from_recommendations,
    has_analysis_rows,
    merge_analysis_recommendation,
)
from .analysis_queue import (
    ANALYSIS_KIND_BULK,
    ANALYSIS_KIND_MANUAL_CQ,
    ANALYSIS_STATUS_CANCELED,
    ANALYSIS_STATUS_COMPLETE,
    ANALYSIS_STATUS_ERROR,
    ANALYSIS_STATUS_PAUSED,
    AnalysisJob,
    AnalysisQueueStore,
)
from .constants import default_state_dir
from .history import HistoryStore
from .models import ScanItem, ScanResult, utc_now
from .presets import ENCODER_AV1_NVENC
from .session import SessionStore


POLL_INTERVAL_SECONDS = 0.5


class AnalysisPauseAfterCurrent(Exception):
    pass


class AnalysisWorker:
    def __init__(
        self,
        *,
        history: HistoryStore | None = None,
        decisions: AnalysisDecisionStore | None = None,
        session: SessionStore | None = None,
        queue_store: AnalysisQueueStore | None = None,
        state_dir: str | Path | None = None,
        analyze_scan_fn=None,
        analyze_manual_cq_fn=None,
        poll_interval: float = POLL_INTERVAL_SECONDS,
    ) -> None:
        self.state_dir = Path(state_dir).expanduser() if state_dir else default_state_dir()
        self.history = history or HistoryStore(self.state_dir / "history.json")
        self.decisions = decisions or AnalysisDecisionStore(self.state_dir / "analysis-decisions.json")
        self.session = session or SessionStore(self.state_dir / "session.json")
        self.queue_store = queue_store or AnalysisQueueStore(self.state_dir / "analysis-queue.sqlite3")
        self.analyze_scan_fn = analyze_scan_fn or analyze_scan
        self.analyze_manual_cq_fn = analyze_manual_cq_fn or analyze_manual_cq
        self.poll_interval = poll_interval
        self._stop = False

    def run_forever(self) -> None:
        self.queue_store.set_worker_state(
            pid=os.getpid(),
            status="starting",
            active_job_id=None,
            started_at=utc_now(),
            heartbeat_at=utc_now(),
        )
        self.queue_store.recover_interrupted_jobs()
        self.queue_store.set_worker_state(pid=os.getpid(), status="idle", active_job_id=None)
        while not self._stop:
            job = self.queue_store.claim_next_job()
            if job is None:
                self.queue_store.heartbeat(status="idle", active_job_id=None)
                time.sleep(self.poll_interval)
                continue
            self.queue_store.heartbeat(status="running", active_job_id=job.id)
            self._run_job(job)
        self.queue_store.heartbeat(status="stopped", active_job_id=None)

    def stop(self) -> None:
        self._stop = True

    def _run_job(self, job: AnalysisJob) -> None:
        try:
            if job.kind == ANALYSIS_KIND_MANUAL_CQ:
                self._run_manual_cq(job)
            else:
                self._run_bulk(job)
        finally:
            self.queue_store.heartbeat(status="idle", active_job_id=None)

    def _run_bulk(self, job: AnalysisJob) -> None:
        scan = ScanResult.from_dict(job.request["scan_result"])
        preset = str(job.request.get("preset") or job.preset or "efficient")
        encoder = str(job.request.get("encoder") or job.encoder or ENCODER_AV1_NVENC)
        recommendations_by_source: dict[str, dict[str, Any]] = {}
        progress = {
            "running": True,
            "canceling": False,
            "pause_after_current": False,
            "preset": preset,
            "encoder": encoder,
            "progress": {},
        }
        self.queue_store.update_progress(job.id, progress)

        def should_cancel() -> bool:
            current = self.queue_store.get_job(job.id)
            return bool(current and current.cancel_requested)

        def progress_callback(event: dict[str, Any]) -> None:
            nonlocal progress, recommendations_by_source
            event = dict(event)
            current = self.queue_store.get_job(job.id)
            if current and current.cancel_requested:
                raise AnalysisCanceled("Analysis canceled")
            progress = _update_progress_payload(
                progress,
                event,
                preset=preset,
                encoder=encoder,
            )
            recommendation = event.get("recommendation")
            result_payload = None
            if event.get("type") == "item_complete" and isinstance(recommendation, dict):
                recommendation = _stamp_recommendation(recommendation)
                event["recommendation"] = recommendation
                source_path = str(recommendation.get("source_path") or event.get("source_path") or "")
                if source_path:
                    recommendations_by_source[source_path] = dict(recommendation)
                    self._record_single_recommendation(
                        scan,
                        recommendation,
                        preset=preset,
                        encoder=encoder,
                    )
                    result_payload = analysis_result_from_recommendations(
                        recommendations_by_source,
                        preset=preset,
                    )
                    self._persist_result(result_payload)
            if result_payload is not None:
                self.queue_store.update_job(job.id, progress=progress, result=result_payload)
            else:
                self.queue_store.update_progress(job.id, progress)
            self.queue_store.add_event(job.id, event)
            current = self.queue_store.get_job(job.id)
            if (
                event.get("type") == "item_complete"
                and current
                and current.pause_after_current_requested
            ):
                raise AnalysisPauseAfterCurrent("Analysis paused after current file")

        try:
            result = self.analyze_scan_fn(
                scan,
                preset=preset,
                encoder=encoder,
                history_runs=self.history.list_runs(),
                progress_callback=progress_callback,
                should_cancel=should_cancel,
            )
        except AnalysisPauseAfterCurrent as exc:
            partial = analysis_result_from_recommendations(recommendations_by_source, preset=preset)
            final_progress = _finish_progress(progress, status=ANALYSIS_STATUS_PAUSED, result=partial)
            self.queue_store.update_job(
                job.id,
                status=ANALYSIS_STATUS_PAUSED,
                progress=final_progress,
                result=partial,
                error=str(exc),
                cancel_requested=False,
                pause_after_current_requested=False,
                completed=True,
            )
            self.queue_store.add_event(
                job.id,
                {"type": "complete", "paused": True, "detail": str(exc), "result": partial},
            )
            self._persist_result(partial)
        except AnalysisCanceled as exc:
            partial = analysis_result_from_recommendations(recommendations_by_source, preset=preset)
            final_progress = _finish_progress(progress, status=ANALYSIS_STATUS_CANCELED, result=partial)
            self.queue_store.update_job(
                job.id,
                status=ANALYSIS_STATUS_CANCELED,
                progress=final_progress,
                result=partial,
                error=str(exc),
                cancel_requested=False,
                pause_after_current_requested=False,
                completed=True,
            )
            self.queue_store.add_event(job.id, {"type": "canceled", "detail": str(exc), "result": partial})
            self._persist_result(partial)
        except Exception as exc:
            partial = analysis_result_from_recommendations(recommendations_by_source, preset=preset)
            final_progress = _finish_progress(progress, status=ANALYSIS_STATUS_ERROR, result=partial)
            self.queue_store.update_job(
                job.id,
                status=ANALYSIS_STATUS_ERROR,
                progress=final_progress,
                result=partial,
                error=f"Analysis failed: {exc}",
                cancel_requested=False,
                pause_after_current_requested=False,
                completed=True,
            )
            self.queue_store.add_event(job.id, {"type": "error", "detail": f"Analysis failed: {exc}"})
        else:
            payload = _stamp_analysis_result(result.to_dict(), recommendations_by_source)
            self.decisions.record_recommendations(
                {item.path: item for item in scan.items},
                payload.get("by_source") or {},
                preset=preset,
                encoder=encoder,
            )
            final_progress = _finish_progress(progress, status=ANALYSIS_STATUS_COMPLETE, result=payload)
            self.queue_store.update_job(
                job.id,
                status=ANALYSIS_STATUS_COMPLETE,
                progress=final_progress,
                result=payload,
                cancel_requested=False,
                pause_after_current_requested=False,
                completed=True,
            )
            self.queue_store.add_event(job.id, {"type": "complete", "result": payload})
            self._persist_result(payload)

    def _run_manual_cq(self, job: AnalysisJob) -> None:
        request = job.request
        scan = ScanResult.from_dict(request["scan_result"])
        source_path = str(request.get("source_path") or "")
        quality_value = _optional_int(request.get("quality_value"))
        preset = str(request.get("preset") or job.preset or "efficient")
        encoder = str(request.get("encoder") or job.encoder or ENCODER_AV1_NVENC)
        if not source_path or quality_value is None:
            self._finish_manual_error(job, "source_path and quality_value are required")
            return
        if quality_value < AV1_ADAPTIVE_MIN_CQ or quality_value > AV1_ADAPTIVE_MAX_CQ:
            self._finish_manual_error(
                job,
                f"CQ must be between {AV1_ADAPTIVE_MIN_CQ} and {AV1_ADAPTIVE_MAX_CQ}",
            )
            return
        item = next((candidate for candidate in scan.items if candidate.path == source_path), None)
        if item is None:
            self._finish_manual_error(job, "Source file is not in the current scan")
            return
        existing = request.get("recommendation") if isinstance(request.get("recommendation"), dict) else None

        def should_cancel() -> bool:
            current = self.queue_store.get_job(job.id)
            return bool(current and current.cancel_requested)

        try:
            recommendation = self.analyze_manual_cq_fn(
                item,
                preset=preset,
                quality_value=quality_value,
                encoder=encoder,
                windows=_analysis_windows(existing) or None,
                size_windows=_analysis_size_windows(existing) or None,
                should_cancel=should_cancel,
            ).to_dict()
        except AnalysisCanceled as exc:
            self._finish_manual_canceled(job, str(exc))
            return
        except Exception as exc:
            self._finish_manual_error(job, str(exc))
            return
        recommendation = _stamp_recommendation(recommendation)
        recommendation["manual_selected"] = True
        if existing:
            recommendation = _merge_analysis_candidate(existing, recommendation)
        result = merge_analysis_recommendation(
            request.get("analysis_result") if isinstance(request.get("analysis_result"), dict) else None,
            recommendation,
            preset=preset,
        )
        self._record_single_recommendation(scan, recommendation, preset=preset, encoder=encoder)
        self._persist_result(result)
        payload = {"recommendation": recommendation, "result": result}
        progress = _finish_progress(job.progress, status=ANALYSIS_STATUS_COMPLETE, result=result)
        self.queue_store.update_job(
            job.id,
            status=ANALYSIS_STATUS_COMPLETE,
            progress=progress,
            result=payload,
            cancel_requested=False,
            pause_after_current_requested=False,
            completed=True,
        )
        self.queue_store.add_event(job.id, {"type": "complete", "result": payload})

    def _finish_manual_canceled(self, job: AnalysisJob, detail: str) -> None:
        progress = _finish_progress(job.progress, status=ANALYSIS_STATUS_CANCELED, result=None)
        self.queue_store.update_job(
            job.id,
            status=ANALYSIS_STATUS_CANCELED,
            progress=progress,
            error=detail,
            cancel_requested=False,
            pause_after_current_requested=False,
            completed=True,
        )
        self.queue_store.add_event(job.id, {"type": "canceled", "detail": detail})

    def _finish_manual_error(self, job: AnalysisJob, detail: str) -> None:
        progress = _finish_progress(job.progress, status=ANALYSIS_STATUS_ERROR, result=None)
        self.queue_store.update_job(
            job.id,
            status=ANALYSIS_STATUS_ERROR,
            progress=progress,
            error=detail,
            cancel_requested=False,
            pause_after_current_requested=False,
            completed=True,
        )
        self.queue_store.add_event(job.id, {"type": "error", "detail": detail})

    def _record_single_recommendation(
        self,
        scan: ScanResult,
        recommendation: dict[str, Any],
        *,
        preset: str,
        encoder: str,
    ) -> None:
        source_path = str(recommendation.get("source_path") or "")
        by_path = {item.path: item for item in scan.items}
        item = by_path.get(source_path)
        if item is None:
            return
        self.decisions.record_recommendation(item, recommendation, preset=preset, encoder=encoder)

    def _persist_result(self, result: dict[str, Any]) -> None:
        if not has_analysis_rows(result):
            return
        # Keep preserve_manual True: bulk jobs re-persist partial results after every
        # file, and must not override a CQ the user selected after a not_worth row.
        # Explicit re-analyze still wins via the UI session save (preserve_manual=False).
        self.session.merge_analysis_result(result, preserve_manual=True)


def main() -> int:
    state_dir = default_state_dir()
    state_dir.mkdir(parents=True, exist_ok=True)
    with _worker_lock(state_dir):
        worker = AnalysisWorker(state_dir=state_dir)

        def handle_stop(_signum, _frame) -> None:
            worker.stop()

        signal.signal(signal.SIGINT, handle_stop)
        signal.signal(signal.SIGTERM, handle_stop)
        worker.run_forever()
    return 0


@contextmanager
def _worker_lock(state_dir: Path) -> Iterator[None]:
    lock_path = state_dir / "analysis-worker.lock"
    with lock_path.open("w", encoding="utf-8") as handle:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise SystemExit("media-transcode analysis worker is already running") from exc
        handle.write(str(os.getpid()))
        handle.flush()
        yield


def _update_progress_payload(
    analysis_progress: dict[str, Any],
    event: dict[str, Any],
    *,
    preset: str,
    encoder: str,
) -> dict[str, Any]:
    source_path = str(event.get("source_path") or "")
    progress = dict(analysis_progress.get("progress") or {})
    if source_path:
        row = dict(progress.get(source_path) or {})
        if event.get("type") == "item_start":
            row.update(
                {
                    "done": 0,
                    "total": event.get("candidate_total") or row.get("total") or 0,
                    "qualityValue": None,
                    "encoder": None,
                    "fileIndex": event.get("file_index"),
                    "fileTotal": event.get("file_total"),
                    "active": True,
                    "complete": False,
                }
            )
        elif event.get("type") == "candidate_start":
            row.update(
                {
                    "done": max(0, int(event.get("candidate_index") or 1) - 1),
                    "total": event.get("candidate_total") or row.get("total") or 0,
                    "qualityValue": event.get("quality_value") or row.get("qualityValue"),
                    "encoder": event.get("encoder") or row.get("encoder"),
                    "candidateIndex": event.get("candidate_index") or row.get("candidateIndex"),
                    "phaseLabel": "Starting",
                    "phaseRatio": 0,
                    "active": True,
                }
            )
        elif event.get("type") == "candidate_progress":
            phase_total = float(event.get("phase_total") or 0)
            phase_done = float(event.get("phase_done") or 0)
            raw_phase_ratio = max(0.0, min(0.95, phase_done / phase_total)) if phase_total else 0
            row.update(
                {
                    "done": max(0, int(event.get("candidate_index") or 1) - 1),
                    "total": event.get("candidate_total") or row.get("total") or 0,
                    "qualityValue": event.get("quality_value") or row.get("qualityValue"),
                    "encoder": event.get("encoder") or row.get("encoder"),
                    "candidateIndex": event.get("candidate_index") or row.get("candidateIndex"),
                    "phaseLabel": event.get("phase_label") or row.get("phaseLabel"),
                    "phaseRatio": max(float(row.get("phaseRatio") or 0), raw_phase_ratio),
                    "active": True,
                }
            )
        elif event.get("type") == "candidate_complete":
            row.update(
                {
                    "done": event.get("candidate_index") or row.get("done") or 0,
                    "total": event.get("candidate_total") or row.get("total") or 0,
                    "qualityValue": event.get("quality_value") or row.get("qualityValue"),
                    "encoder": event.get("encoder") or row.get("encoder"),
                    "candidateIndex": event.get("candidate_index") or row.get("candidateIndex"),
                    "phaseLabel": "Candidate complete",
                    "phaseRatio": 0,
                    "active": True,
                }
            )
        elif event.get("type") == "item_complete":
            row.update(
                {
                    "done": row.get("total") or row.get("done") or 1,
                    "total": row.get("total") or row.get("done") or 1,
                    "complete": True,
                    "active": False,
                    "phaseRatio": 0,
                }
            )
        progress[source_path] = row
    return {
        **analysis_progress,
        "running": True,
        "preset": preset,
        "encoder": encoder,
        "progress": progress,
    }


def _finish_progress(
    analysis_progress: dict[str, Any],
    *,
    status: str,
    result: dict[str, Any] | None,
) -> dict[str, Any]:
    progress = dict(analysis_progress.get("progress") or {})
    stopped: dict[str, Any] = {}
    for source_path, row_data in progress.items():
        row = dict(row_data) if isinstance(row_data, dict) else {}
        if row.get("active"):
            row["active"] = False
            row["phaseRatio"] = 0
        stopped[source_path] = row
    payload = {
        **analysis_progress,
        "running": False,
        "canceling": False,
        "pause_after_current": False,
        "status": status,
        "progress": stopped,
    }
    if status == ANALYSIS_STATUS_PAUSED:
        payload["paused"] = True
    if status == ANALYSIS_STATUS_CANCELED:
        payload["canceled"] = True
    if result is not None:
        payload["result"] = result
    return payload


def _analysis_windows(recommendation: dict[str, Any] | None) -> list[SampleWindow]:
    return _parse_windows((recommendation or {}).get("windows"))


def _analysis_size_windows(recommendation: dict[str, Any] | None) -> list[SampleWindow]:
    return _parse_windows((recommendation or {}).get("size_windows"))


def _parse_windows(windows: Any) -> list[SampleWindow]:
    if not isinstance(windows, list):
        return []
    parsed: list[SampleWindow] = []
    for window in windows:
        if not isinstance(window, dict):
            continue
        try:
            parsed.append(
                SampleWindow(
                    start_seconds=float(window["start_seconds"]),
                    duration_seconds=float(window["duration_seconds"]),
                )
            )
        except (KeyError, TypeError, ValueError):
            continue
    return parsed


def _merge_analysis_candidate(existing: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    merged_candidates: dict[tuple[str, int], dict[str, Any]] = {}
    for candidate in existing.get("candidates") or []:
        if not isinstance(candidate, dict):
            continue
        quality_value = _optional_int(candidate.get("quality_value"))
        if quality_value is None:
            continue
        encoder = str(candidate.get("encoder") or ENCODER_AV1_NVENC)
        merged_candidates[(encoder, quality_value)] = candidate
    for candidate in incoming.get("candidates") or []:
        if not isinstance(candidate, dict):
            continue
        quality_value = _optional_int(candidate.get("quality_value"))
        if quality_value is None:
            continue
        encoder = str(candidate.get("encoder") or ENCODER_AV1_NVENC)
        merged_candidates[(encoder, quality_value)] = candidate
    candidates = sorted(
        merged_candidates.values(),
        key=lambda candidate: (
            0 if str(candidate.get("encoder") or ENCODER_AV1_NVENC) == ENCODER_AV1_NVENC else 1,
            -int(candidate.get("quality_value") or 0),
        ),
    )
    return {**existing, **incoming, "candidates": candidates, "manual_selected": True}


def _stamp_recommendation(
    recommendation: dict[str, Any],
    *,
    analyzed_at: str | None = None,
) -> dict[str, Any]:
    stamped = dict(recommendation)
    stamped["analyzed_at"] = analyzed_at or utc_now()
    stamped["manual_not_worth"] = False
    return stamped


def _stamp_analysis_result(
    result: dict[str, Any],
    completed_by_source: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    raw_by_source = result.get("by_source")
    if not isinstance(raw_by_source, dict):
        return result
    fallback_time = utc_now()
    stamped_by_source: dict[str, dict[str, Any]] = {}
    for raw_path, raw_recommendation in raw_by_source.items():
        if not isinstance(raw_recommendation, dict):
            continue
        path = str(raw_recommendation.get("source_path") or raw_path)
        completed = completed_by_source.get(path) or {}
        stamped_by_source[path] = _stamp_recommendation(
            raw_recommendation,
            analyzed_at=str(
                completed.get("analyzed_at")
                or raw_recommendation.get("analyzed_at")
                or fallback_time
            ),
        )
    stamped = dict(result)
    stamped.update(
        analysis_result_from_recommendations(
            stamped_by_source,
            preset=str(result.get("preset") or "efficient"),
        )
    )
    return stamped


def _optional_int(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


if __name__ == "__main__":
    raise SystemExit(main())
