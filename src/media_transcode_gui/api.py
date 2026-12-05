from __future__ import annotations

import json
import mimetypes
import queue
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse

from .analysis import ANALYSIS_STATUS_NOT_WORTH, AV1_ADAPTIVE_MAX_CQ, AV1_ADAPTIVE_MIN_CQ, SampleWindow, analyze_manual_cq, analyze_scan
from .analysis_decisions import AnalysisDecisionStore, identity_for_item
from .analysis_results import (
    analysis_result_from_recommendations,
    has_analysis_rows,
    merge_analysis_results,
)
from .analysis_queue import (
    ANALYSIS_KIND_BULK,
    ANALYSIS_KIND_MANUAL_CQ,
    ACTIVE_ANALYSIS_STATUSES,
    TERMINAL_ANALYSIS_STATUSES,
    AnalysisJob,
    AnalysisQueueStore,
)
from .cleanup import (
    cleanup_actions_for_job,
    cleanup_candidates,
    cleanup_original,
    delete_generated_output,
)
from .compare_preview import (
    COMPARE_MODE_AB_LOOP,
    COMPARE_MODE_SIDE_BY_SIDE,
    COMPARE_PREVIEW_MODES,
    ComparePreviewError,
    build_compare_preview,
)
from . import __version__ as APP_VERSION
from .constants import default_state_dir
from .dialogs import DialogError, directory_for_selection, pick_files, pick_folder
from .history import HistoryStore
from .inventory import normalize_path_identity
from .models import PlanJob, PlanResult, PlanSettings, RunRecord, ScanResult
from .open_actions import KnownPathRegistry, OpenActionError, open_known_path
from .operator_copy import annotate_job_payload
from .path_safety import cleanup_path_refusal
from .plan import PlanValidationError, build_plan
from .presets import ENCODER_AV1_NVENC, ENCODER_LIBX265, ENCODER_NVENC, ENCODERS
from .presets import available_encoders
from .probe import probe_file
from .scan import ScanCanceled
from .scan_cache import ScanCacheStore
from .scan_filters import ScanFilters
from .session import SessionStore
from .worker_queue import WorkerQueueManager


@dataclass
class AppState:
    history: HistoryStore = field(default_factory=HistoryStore)
    session: SessionStore = field(default_factory=SessionStore)
    analysis_decisions: AnalysisDecisionStore = field(default_factory=AnalysisDecisionStore)
    scan_cache: ScanCacheStore = field(default_factory=ScanCacheStore)
    analysis_queue: AnalysisQueueStore = field(default_factory=AnalysisQueueStore)
    scan_result: ScanResult | None = None
    preview_scan_result: ScanResult | None = None
    plan_result: PlanResult | None = None
    analysis_result: dict[str, Any] | None = None
    registry: KnownPathRegistry = field(default_factory=KnownPathRegistry)
    run_manager: WorkerQueueManager | None = None
    last_dialog_dir: str | None = None
    compare_preview_paths: set[str] = field(default_factory=set)
    scan_cancel_event: threading.Event | None = None
    scan_cancel_lock: threading.Lock = field(default_factory=threading.Lock)

    def __post_init__(self) -> None:
        self.run_manager = WorkerQueueManager(history=self.history)
        self._history_registry_paths: set[Path] | None = None
        self._history_registry_mtime_ns: int | None = None
        self.refresh_registry()

    def _history_known_paths(self) -> set[Path]:
        """Cached path set from history — avoid Path.resolve thrash on media mounts."""
        history_path = self.history.path
        try:
            mtime_ns = history_path.stat().st_mtime_ns if history_path.exists() else None
        except OSError:
            mtime_ns = None
        if (
            self._history_registry_paths is not None
            and mtime_ns is not None
            and self._history_registry_mtime_ns == mtime_ns
        ):
            return self._history_registry_paths
        registry = KnownPathRegistry()
        registry.add_history(self.history.list_runs())
        self._history_registry_paths = set(registry.paths)
        self._history_registry_mtime_ns = mtime_ns
        return self._history_registry_paths

    def refresh_registry(self) -> None:
        self.registry = KnownPathRegistry()
        self.registry.add_scan(self.scan_result)
        self.registry.add_scan(self.preview_scan_result)
        self.registry.add_plan(self.plan_result)
        self.registry.paths.update(self._history_known_paths())
        if self.run_manager and self.run_manager.current_run:
            self.registry.add_history([self.run_manager.current_run])
        self.registry.add_many(self.compare_preview_paths)

    def register_plan_paths(self, plan: PlanResult | None) -> None:
        """Hot-path registration after plan/run without rebuilding full history set."""
        if plan is None:
            return
        self.registry.add_plan(plan)
        if self.run_manager and self.run_manager.current_run:
            self.registry.add_history([self.run_manager.current_run])


def create_app() -> FastAPI:
    state = AppState()
    app = FastAPI(title="Media Transcode GUI", version=APP_VERSION)
    app.state.backend_state = state
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://127.0.0.1:5173",
            "http://localhost:5173",
        ],
        allow_origin_regex=r"^http://(127\.0\.0\.1|localhost):[0-9]+$",
        allow_methods=["GET", "POST", "PUT"],
        allow_headers=["*"],
    )

    @app.get("/health")
    def health() -> dict[str, Any]:
        worker = state.run_manager.worker_status() if state.run_manager else {}
        analysis_worker = state.analysis_queue.worker_status()
        active_run_id = worker.get("active_run_id") if isinstance(worker, dict) else None
        return {
            "status": "ok",
            "local_only": True,
            "version": APP_VERSION,
            "api_code": "hardening-slices-4-8",
            "safe_to_restart_api": True,
            "safe_to_restart_worker": not bool(active_run_id),
            "worker_restart_recommended_when_idle": True,
            "tools": {
                "ffmpeg": _tool_status("ffmpeg"),
                "ffprobe": _tool_status("ffprobe"),
            },
            "encoders": _encoder_status(),
            "worker": worker,
            "analysis_worker": analysis_worker,
        }

    @app.get("/worker/status")
    def worker_status_endpoint() -> dict[str, Any]:
        assert state.run_manager is not None
        return state.run_manager.worker_status()

    @app.get("/analysis/worker/status")
    def analysis_worker_status_endpoint() -> dict[str, Any]:
        return state.analysis_queue.worker_status()

    @app.post("/dialog/files")
    def dialog_files_endpoint() -> dict[str, Any]:
        try:
            paths = pick_files(state.last_dialog_dir)
        except DialogError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if paths:
            state.last_dialog_dir = str(directory_for_selection(paths[0]))
        state.registry.add_many(paths)
        return {"paths": paths, "canceled": not paths}

    @app.post("/dialog/folder")
    def dialog_folder_endpoint() -> dict[str, Any]:
        try:
            paths = pick_folder(state.last_dialog_dir)
        except DialogError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if paths:
            state.last_dialog_dir = str(directory_for_selection(paths[0]))
        state.registry.add_many(paths)
        return {"paths": paths, "canceled": not paths}

    @app.post("/scan")
    def scan_endpoint(request: dict[str, Any]) -> dict[str, Any]:
        result = _scan_from_request(request, state)
        return result.to_dict()

    @app.post("/scan/stream")
    def scan_stream_endpoint(request: dict[str, Any]) -> StreamingResponse:
        paths = request.get("paths") or []
        if not paths:
            raise HTTPException(status_code=400, detail="paths is required")

        def events():
            event_queue: queue.Queue[dict[str, Any] | None] = queue.Queue()
            cancel_event = threading.Event()

            def emit_progress(progress: dict[str, Any]) -> None:
                event_queue.put({"type": "progress", **progress})

            def run_scan() -> None:
                try:
                    result = _scan_from_request(
                        request,
                        state,
                        progress_callback=emit_progress,
                        should_cancel=cancel_event.is_set,
                    )
                except ScanCanceled:
                    event_queue.put({"type": "canceled", "detail": "Scan canceled"})
                except HTTPException as exc:
                    event_queue.put({"type": "error", "detail": exc.detail})
                except Exception as exc:
                    event_queue.put({"type": "error", "detail": str(exc)})
                else:
                    event_queue.put({"type": "complete", "result": result.to_dict()})
                finally:
                    event_queue.put(None)

            with state.scan_cancel_lock:
                if state.scan_cancel_event is not None:
                    state.scan_cancel_event.set()
                state.scan_cancel_event = cancel_event
            thread = threading.Thread(target=run_scan, daemon=True)
            thread.start()
            try:
                while True:
                    event = event_queue.get()
                    if event is None:
                        break
                    yield _json_line(event)
            finally:
                cancel_event.set()
                with state.scan_cancel_lock:
                    if state.scan_cancel_event is cancel_event:
                        state.scan_cancel_event = None
                thread.join(timeout=1)

        return StreamingResponse(events(), media_type="application/x-ndjson")

    @app.post("/scan/cancel")
    def scan_cancel_endpoint() -> dict[str, Any]:
        with state.scan_cancel_lock:
            cancel_event = state.scan_cancel_event
            if cancel_event is None:
                return {"cancel_requested": False, "running": False}
            cancel_event.set()
        return {"cancel_requested": True, "running": True}

    @app.post("/plan")
    def plan_endpoint(request: dict[str, Any]) -> dict[str, Any]:
        try:
            scan = (
                ScanResult.from_dict(request["scan_result"])
                if "scan_result" in request
                else state.scan_result
            )
            if scan is None:
                raise HTTPException(status_code=400, detail="No scan result available")
            settings = PlanSettings.from_dict(request["settings"])
            if not settings.analysis_recommendations and state.analysis_result:
                settings = replace(
                    settings,
                    analysis_recommendations=dict(
                        state.analysis_result.get("by_source") or {}
                    ),
                )
            result = build_plan(scan, settings)
        except KeyError as exc:
            raise HTTPException(status_code=400, detail=f"Missing field: {exc}") from exc
        except PlanValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        state.plan_result = result
        state.register_plan_paths(result)
        return result.to_dict()

    @app.post("/analyze")
    def analyze_endpoint(request: dict[str, Any]) -> dict[str, Any]:
        try:
            job = _start_analysis_job(state, request, kind=ANALYSIS_KIND_BULK)
            result = _wait_for_analysis_job(state, job.id)
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=400, detail=f"Missing field: {exc}") from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not isinstance(result, dict):
            raise HTTPException(status_code=500, detail="Analysis failed without a result")
        _refresh_analysis_result_from_session(state)
        return result

    @app.post("/analyze/stream")
    def analyze_stream_endpoint(request: dict[str, Any]) -> StreamingResponse:
        def events():
            try:
                job = _start_analysis_job(state, request, kind=ANALYSIS_KIND_BULK)
            except RuntimeError as exc:
                yield _json_line({"type": "error", "detail": str(exc)})
                return
            except KeyError as exc:
                yield _json_line({"type": "error", "detail": f"Missing field: {exc}"})
                return
            except ValueError as exc:
                yield _json_line({"type": "error", "detail": str(exc)})
                return
            yield from _stream_analysis_job(state, job.id)

        return StreamingResponse(events(), media_type="application/x-ndjson")

    @app.get("/analysis/status")
    def analysis_status_endpoint() -> dict[str, Any]:
        return state.analysis_queue.status_payload()

    @app.post("/analysis/cancel")
    def analysis_cancel_endpoint() -> dict[str, Any]:
        job = state.analysis_queue.request_cancel()
        if job is None:
            return {"cancel_requested": False, "running": False}
        return {"cancel_requested": True, "running": True, "job_id": job.id}

    @app.post("/analysis/pause-after-current")
    def analysis_pause_after_current_endpoint() -> dict[str, Any]:
        job = state.analysis_queue.request_pause_after_current()
        if job is None:
            return {"pause_requested": False, "running": False}
        return {"pause_requested": True, "running": True, "job_id": job.id}

    @app.post("/analysis/resume")
    def analysis_resume_endpoint() -> dict[str, Any]:
        job = state.analysis_queue.clear_pause_after_current()
        if job is None:
            return {"resume_requested": False, "running": False}
        return {"resume_requested": True, "running": True, "job_id": job.id}

    @app.post("/analyze/cq")
    def analyze_cq_endpoint(request: dict[str, Any]) -> dict[str, Any]:
        if state.scan_result is None:
            _restore_session_models(state, state.session.load())
            state.refresh_registry()
        source_path = str(request.get("source_path") or "")
        quality_value = _optional_int(request.get("quality_value"))
        preset = str(request.get("preset") or "efficient")
        encoder = str(request.get("encoder") or ENCODER_AV1_NVENC)
        if not source_path or quality_value is None:
            raise HTTPException(status_code=400, detail="source_path and quality_value are required")
        if quality_value < AV1_ADAPTIVE_MIN_CQ or quality_value > AV1_ADAPTIVE_MAX_CQ:
            raise HTTPException(
                status_code=400,
                detail=f"CQ must be between {AV1_ADAPTIVE_MIN_CQ} and {AV1_ADAPTIVE_MAX_CQ}",
            )
        item = _scan_item_for_path(state, source_path)
        if item is None:
            raise HTTPException(status_code=400, detail="Source file is not in the current scan")
        existing = (
            request.get("recommendation")
            if isinstance(request.get("recommendation"), dict)
            else _analysis_recommendation_for_path(state, source_path)
        )
        windows = _analysis_windows(existing) if isinstance(existing, dict) else []
        size_windows = _analysis_size_windows(existing) if isinstance(existing, dict) else []
        try:
            job = _start_analysis_job(
                state,
                {
                    "scan_result": (state.scan_result or state.preview_scan_result).to_dict(),
                    "source_path": source_path,
                    "quality_value": quality_value,
                    "preset": preset,
                    "encoder": encoder,
                    "recommendation": existing if isinstance(existing, dict) else None,
                    "analysis_result": state.analysis_result,
                },
                kind=ANALYSIS_KIND_MANUAL_CQ,
            )
            payload = _wait_for_analysis_job(state, job.id, raw=True)
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if not isinstance(payload, dict) or "recommendation" not in payload:
            raise HTTPException(status_code=500, detail="Manual CQ analysis failed without a result")
        _refresh_analysis_result_from_session(state)
        return payload

    @app.post("/analysis-cache/restore")
    def analysis_cache_restore_endpoint(request: dict[str, Any]) -> dict[str, Any]:
        scan = (
            ScanResult.from_dict(request["scan_result"])
            if "scan_result" in request
            else state.scan_result
        )
        if scan is None:
            raise HTTPException(status_code=400, detail="No scan result available")
        settings_payload = request.get("settings")
        settings = settings_payload if isinstance(settings_payload, dict) else {}
        preset = str(request.get("preset") or settings.get("preset") or "balanced")
        encoder = str(request.get("encoder") or ENCODER_AV1_NVENC)
        recommendations = state.analysis_decisions.cached_recommendations(
            scan.items,
            preset=preset,
            encoder=encoder,
        )
        result = analysis_result_from_recommendations(
            recommendations,
            preset=preset,
        )
        if has_analysis_rows(result):
            saved = state.session.merge_analysis_result(result)
            state.analysis_result = saved.get("analysis_result")
        return result

    @app.post("/analysis/compare-preview")
    def analysis_compare_preview_endpoint(request: dict[str, Any]) -> dict[str, Any]:
        if state.scan_result is None or not has_analysis_rows(state.analysis_result):
            _restore_session_models(state, state.session.load())
            state.refresh_registry()
        source_path = str(request.get("source_path") or "")
        quality_value = _optional_int(request.get("quality_value"))
        encoder = str(request.get("encoder") or ENCODER_AV1_NVENC)
        if not source_path or quality_value is None:
            raise HTTPException(status_code=400, detail="source_path and quality_value are required")
        item = _scan_item_for_path(state, source_path)
        if item is None:
            raise HTTPException(status_code=400, detail="Source file is not in the current scan")
        recommendation = _analysis_recommendation_for_path(state, source_path)
        if recommendation is None:
            raise HTTPException(status_code=400, detail="Analyze this file before comparing samples")
        if _analysis_candidate_for_quality(recommendation, quality_value, encoder) is None:
            raise HTTPException(status_code=400, detail="That CQ result is not available for this file")
        mode = str(request.get("mode") or COMPARE_MODE_AB_LOOP)
        if mode not in COMPARE_PREVIEW_MODES:
            raise HTTPException(status_code=400, detail=f"Unsupported compare preview mode: {mode}")
        if mode == COMPARE_MODE_SIDE_BY_SIDE:
            try:
                windows = [_compare_preview_window(request, item)]
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        else:
            windows = _analysis_windows_for_compare(
                state,
                item,
                recommendation,
                encoder=encoder,
            )[:4]
            if not windows:
                raise HTTPException(
                    status_code=400,
                    detail="Analysis windows are unavailable; re-run analysis",
                )
        try:
            result = build_compare_preview(
                item,
                windows=windows,
                quality_value=quality_value,
                encoder=encoder,
                mode=mode,
            )
        except ComparePreviewError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        for preview in result.previews:
            state.compare_preview_paths.add(preview.path)
        state.refresh_registry()
        return result.to_dict()

    @app.post("/run")
    def run_endpoint(request: dict[str, Any]) -> dict[str, Any]:
        try:
            plan = (
                _plan_from_dict(request["plan_result"])
                if "plan_result" in request
                else state.plan_result
            )
            if plan is None:
                raise HTTPException(status_code=400, detail="No plan available")
            encoder = str(request.get("encoder") or ENCODER_AV1_NVENC)
            if encoder not in ENCODERS:
                raise HTTPException(status_code=400, detail=f"Unsupported encoder: {encoder}")
            assert state.run_manager is not None
            run = state.run_manager.start(plan, encoder=encoder)
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except (KeyError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        state.register_plan_paths(plan)
        state.registry.add_history([run])
        return _run_to_dict(state, run)

    @app.post("/run/{run_id}/append")
    def run_append_endpoint(run_id: str, request: dict[str, Any]) -> dict[str, Any]:
        try:
            plan = _plan_from_dict(request["plan_result"])
            if not plan.jobs:
                raise HTTPException(status_code=400, detail="No jobs to append")
            assert state.run_manager is not None
            run = state.run_manager.append(run_id, plan)
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except (KeyError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        state.register_plan_paths(plan)
        state.registry.add_history([run])
        return _run_to_dict(state, run)

    @app.post("/run/{run_id}/jobs/{job_id}/remove")
    def run_remove_job_endpoint(run_id: str, job_id: str) -> dict[str, Any]:
        try:
            assert state.run_manager is not None
            run = state.run_manager.remove_job(run_id, job_id)
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        state.refresh_registry()
        return _run_to_dict(state, run)

    @app.get("/run/{run_id}")
    def run_status_endpoint(run_id: str) -> dict[str, Any]:
        assert state.run_manager is not None
        _auto_replace_history_outputs(state)
        run = state.run_manager.get(run_id)
        if not run:
            raise HTTPException(status_code=404, detail="Run not found")
        state.refresh_registry()
        return _run_to_dict(state, run)

    @app.post("/run/{run_id}/cancel")
    def cancel_endpoint(run_id: str) -> dict[str, Any]:
        assert state.run_manager is not None
        run = state.run_manager.get(run_id)
        if not run:
            raise HTTPException(status_code=404, detail="Run not found")
        try:
            updated = state.run_manager.cancel(run_id)
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return _run_to_dict(state, updated)

    @app.post("/run/{run_id}/pause")
    def pause_endpoint(run_id: str) -> dict[str, Any]:
        assert state.run_manager is not None
        run = state.run_manager.get(run_id)
        if not run:
            raise HTTPException(status_code=404, detail="Run not found")
        try:
            updated = state.run_manager.pause(run_id)
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return _run_to_dict(state, updated)

    @app.post("/run/{run_id}/pause-after-current")
    def pause_after_current_endpoint(run_id: str) -> dict[str, Any]:
        assert state.run_manager is not None
        run = state.run_manager.get(run_id)
        if not run:
            raise HTTPException(status_code=404, detail="Run not found")
        try:
            updated = state.run_manager.pause_after_current(run_id)
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return _run_to_dict(state, updated)

    @app.post("/run/{run_id}/resume")
    def resume_endpoint(run_id: str) -> dict[str, Any]:
        assert state.run_manager is not None
        run = state.run_manager.get(run_id)
        if not run:
            raise HTTPException(status_code=404, detail="Run not found")
        try:
            updated = state.run_manager.resume(run_id)
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return _run_to_dict(state, updated)

    @app.get("/history")
    def history_endpoint(
        limit: int | None = Query(default=40, ge=1, le=500),
        all_runs: bool = Query(default=False),
    ) -> dict[str, Any]:
        # Do not rebuild the full known-path registry on poll — that was multi-second
        # on large history + media mounts and blocked concurrent Start/append.
        _auto_replace_history_outputs(state)
        all_listed = state.history.list_runs()
        active_run_id = _active_run_id(state)
        if all_runs:
            runs = sorted(all_listed, key=lambda run: str(run.created_at or ""), reverse=True)
        else:
            runs = state.history.select_runs(limit=limit, protect_run_id=active_run_id)
        meta = _history_meta(state)
        meta.update(
            {
                "total_runs": len(all_listed),
                "returned_runs": len(runs),
                "limit": None if all_runs else limit,
                "truncated": (not all_runs) and len(all_listed) > len(runs),
            }
        )
        return {"runs": _runs_to_dict(state, runs), "meta": meta}

    @app.post("/history/archive")
    def archive_history_endpoint(request: dict[str, Any] | None = None) -> dict[str, Any]:
        """Soft-hide settled history jobs older than N days (no file deletes)."""
        body = request or {}
        days = _optional_int(body.get("older_than_days"))
        if days is None:
            days = 30
        if days < 1:
            raise HTTPException(status_code=400, detail="older_than_days must be >= 1")
        active_run_id = _active_run_id(state)
        hidden = state.history.hide_settled_jobs(
            older_than_days=days,
            protect_run_id=active_run_id,
        )
        runs = state.history.select_runs(limit=40, protect_run_id=active_run_id)
        state.refresh_registry()
        return {
            "hidden_jobs": hidden,
            "older_than_days": days,
            "runs": _runs_to_dict(state, runs),
            "meta": _history_meta(state),
        }

    @app.post("/maintenance/prune")
    def maintenance_prune_endpoint(request: dict[str, Any] | None = None) -> dict[str, Any]:
        """Prune analysis queue terminal rows and decisions. Never restarts workers."""
        body = request or {}
        analysis_status = state.analysis_queue.worker_status()
        if analysis_status.get("status") in {"running"} or analysis_status.get("active_job_id"):
            raise HTTPException(
                status_code=409,
                detail="Analysis worker is busy; prune analysis queue when idle",
            )
        keep_latest = _optional_int(body.get("analysis_keep_latest"))
        if keep_latest is None:
            keep_latest = 20
        max_decisions = _optional_int(body.get("decisions_max_entries"))
        if max_decisions is None:
            max_decisions = 5000
        drop_missing = body.get("drop_missing_paths")
        if drop_missing is None:
            drop_missing = True
        queue_result = state.analysis_queue.prune_terminal_jobs(keep_latest=keep_latest)
        decisions_result = state.analysis_decisions.prune(
            max_entries=max_decisions,
            drop_missing_paths=bool(drop_missing),
        )
        return {
            "analysis_queue": queue_result,
            "analysis_decisions": decisions_result,
            "worker_untouched": True,
        }

    @app.post("/history/clear")
    def clear_history_endpoint() -> dict[str, Any]:
        assert state.run_manager is not None
        active_run_id = (
            state.run_manager.current_run.id
            if state.run_manager.is_running() and state.run_manager.current_run
            else None
        )
        if active_run_id:
            state.history.clear_except_active_pending(active_run_id)
        else:
            state.history.clear()
        runs = state.history.list_runs()
        state.refresh_registry()
        return {"runs": _runs_to_dict(state, runs), "meta": _history_meta(state)}

    @app.post("/history/remove")
    def remove_history_endpoint(request: dict[str, Any]) -> dict[str, Any]:
        assert state.run_manager is not None
        run_id = str(request.get("run_id") or "")
        job_id = str(request.get("job_id") or "")
        if not run_id or not job_id:
            raise HTTPException(status_code=400, detail="run_id and job_id are required")
        if (
            state.run_manager.is_running()
            and state.run_manager.current_run
            and state.run_manager.current_run.id == run_id
        ):
            raise HTTPException(status_code=409, detail="Cannot remove active queue history while it is running")
        if not state.history.remove_job(
            run_id,
            job_id,
            source_path=_optional_path_match(request.get("source_path")),
            output_path=_optional_path_match(request.get("output_path")),
        ):
            raise HTTPException(status_code=404, detail="History entry was not found")
        runs = state.history.list_runs()
        state.refresh_registry()
        return {"runs": _runs_to_dict(state, runs), "meta": _history_meta(state)}

    @app.get("/analysis-decisions")
    def analysis_decisions_endpoint() -> dict[str, Any]:
        return {"decisions": state.analysis_decisions.list_decisions()}

    @app.post("/analysis-decisions/forget")
    def forget_analysis_decision_endpoint(request: dict[str, Any]) -> dict[str, Any]:
        path = str(request.get("path") or "")
        if not path:
            raise HTTPException(status_code=400, detail="path is required")
        removed = state.analysis_decisions.forget_path(path)
        return {"removed": removed, "decisions": state.analysis_decisions.list_decisions()}

    @app.post("/analysis-decisions/record")
    def record_analysis_decision_endpoint(request: dict[str, Any]) -> dict[str, Any]:
        scan = (
            ScanResult.from_dict(request["scan_result"])
            if "scan_result" in request
            else state.scan_result
        )
        if scan is None:
            raise HTTPException(status_code=400, detail="No scan result available")
        recommendation = request.get("recommendation")
        if not isinstance(recommendation, dict):
            raise HTTPException(status_code=400, detail="recommendation is required")
        preset = str(request.get("preset") or recommendation.get("preset") or "balanced")
        encoder = str(request.get("encoder") or recommendation.get("recommended_encoder") or ENCODER_AV1_NVENC)
        _record_single_analysis_recommendation(
            state,
            scan,
            recommendation,
            preset=preset,
            encoder=encoder,
        )
        return {"recommendation": recommendation, "decisions": state.analysis_decisions.list_decisions()}

    @app.post("/analysis-decisions/not-worth")
    def mark_not_worth_endpoint(request: dict[str, Any]) -> dict[str, Any]:
        path = str(request.get("path") or "")
        if not path:
            raise HTTPException(status_code=400, detail="path is required")
        item = _scan_item_for_path(state, path)
        if item is None:
            raise HTTPException(status_code=404, detail="Path is not in the current scan preview")
        preset = str(request.get("preset") or "efficient")
        encoder = str(request.get("encoder") or ENCODER_AV1_NVENC)
        existing = _analysis_recommendation_for_path(state, item.path) or {}
        recommendation = {
            **existing,
            "source_path": item.path,
            "status": ANALYSIS_STATUS_NOT_WORTH,
            "reason": str(request.get("reason") or "Manually marked not worth"),
            "preset": preset,
            "recommended_cq": None,
            "recommended_encoder": str(existing.get("recommended_encoder") or encoder),
            "manual_selected": False,
            "manual_not_worth": True,
            "candidates": list(existing.get("candidates") or []),
        }
        inventory_scan = state.scan_result
        if inventory_scan and any(candidate.path == item.path for candidate in inventory_scan.items):
            _record_single_analysis_recommendation(
                state,
                inventory_scan,
                recommendation,
                preset=preset,
                encoder=encoder,
                preserve_manual=False,
            )
        else:
            state.analysis_decisions.record_recommendation(
                item,
                recommendation,
                preset=preset,
                encoder=encoder,
            )
        decision = state.analysis_decisions.matching_decision(
            item,
            preset=preset,
            encoder=encoder,
            status=ANALYSIS_STATUS_NOT_WORTH,
        )
        marker = _scan_analysis_decision_marker(decision)
        if state.preview_scan_result:
            state.preview_scan_result = _apply_analysis_decisions(
                state.preview_scan_result,
                state,
                preset=preset,
                encoder=encoder,
            )
        if state.scan_result:
            state.scan_result = _apply_analysis_decisions(
                state.scan_result,
                state,
                preset=preset,
                encoder=encoder,
            )
        state.refresh_registry()
        return {
            "path": item.path,
            "decision": marker,
            "recommendation": recommendation,
            "decisions": state.analysis_decisions.list_decisions(),
        }

    @app.get("/session")
    def get_session_endpoint() -> dict[str, Any]:
        session = state.session.load()
        _restore_session_models(state, session)
        state.refresh_registry()
        if state.session.last_warning:
            session["warning"] = state.session.last_warning
        return session

    @app.put("/session")
    def put_session_endpoint(request: dict[str, Any]) -> dict[str, Any]:
        session = state.session.save(request)
        _restore_session_models(state, session)
        _auto_replace_history_outputs(state)
        state.refresh_registry()
        return session

    @app.get("/cleanup/candidates")
    def cleanup_candidates_endpoint() -> dict[str, Any]:
        return {"candidates": cleanup_candidates(state.history)}

    @app.post("/cleanup")
    def cleanup_endpoint(request: dict[str, Any]) -> dict[str, Any]:
        run_id = str(request.get("run_id") or "")
        job_id = str(request.get("job_id") or "")
        if not run_id or not job_id:
            raise HTTPException(status_code=400, detail="run_id and job_id are required")
        result = cleanup_original(
            run_id,
            job_id,
            history=state.history,
            source_path=_optional_path_match(request.get("source_path")),
            output_path=_optional_path_match(request.get("output_path")),
        )
        assert state.run_manager is not None
        state.run_manager.apply_cleanup_result(result)
        state.refresh_registry()
        return result.to_dict()

    @app.post("/cleanup/delete-output")
    def delete_output_endpoint(request: dict[str, Any]) -> dict[str, Any]:
        run_id = str(request.get("run_id") or "")
        job_id = str(request.get("job_id") or "")
        if not run_id or not job_id:
            raise HTTPException(status_code=400, detail="run_id and job_id are required")
        result = delete_generated_output(
            run_id,
            job_id,
            history=state.history,
            source_path=_optional_path_match(request.get("source_path")),
            output_path=_optional_path_match(request.get("output_path")),
            analysis_decisions=state.analysis_decisions,
        )
        assert state.run_manager is not None
        state.run_manager.apply_cleanup_result(result)
        if result.marked_not_worth:
            # Keep scan markers in sync so the file shows as not worth immediately.
            if state.preview_scan_result:
                state.preview_scan_result = _apply_analysis_decisions(
                    state.preview_scan_result,
                    state,
                )
            if state.scan_result:
                state.scan_result = _apply_analysis_decisions(
                    state.scan_result,
                    state,
                )
        state.refresh_registry()
        return result.to_dict()

    @app.post("/log")
    def log_endpoint(request: dict[str, Any]) -> dict[str, Any]:
        path = str(request.get("path") or "")
        if not path:
            raise HTTPException(status_code=400, detail="path is required")
        state.refresh_registry()
        if not state.registry.contains(path):
            _restore_session_models(state, state.session.load())
            state.refresh_registry()
        if not state.registry.contains(path):
            raise HTTPException(status_code=400, detail="Path is not known from scan, plan, or history")
        try:
            return _read_log_file(path)
        except OSError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/open")
    def open_endpoint(request: dict[str, Any]) -> dict[str, Any]:
        action = str(request.get("action") or "")
        path = str(request.get("path") or "")
        if not action or not path:
            raise HTTPException(status_code=400, detail="action and path are required")
        state.refresh_registry()
        if not state.registry.contains(path):
            _restore_session_models(state, state.session.load())
            state.refresh_registry()
        try:
            return open_known_path(action=action, path=path, registry=state.registry)
        except OpenActionError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/media-file")
    def media_file_endpoint(path: str) -> FileResponse:
        state.refresh_registry()
        if not state.registry.contains(path):
            _restore_session_models(state, state.session.load())
            state.refresh_registry()
        if not state.registry.contains(path):
            raise HTTPException(status_code=400, detail="Path is not known from scan, plan, or history")
        target = Path(path).expanduser().resolve(strict=False)
        if not target.exists() or not target.is_file():
            raise HTTPException(status_code=404, detail="File does not exist")
        media_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        return FileResponse(
            target,
            media_type=media_type,
            filename=target.name,
            content_disposition_type="inline",
        )

    return app


def _tool_status(name: str) -> dict[str, Any]:
    path = shutil.which(name)
    if not path:
        return {"available": False, "path": None, "version": None}
    version = None
    try:
        completed = subprocess.run(
            [path, "-version"],
            check=False,
            capture_output=True,
            text=True,
            timeout=4,
        )
        if completed.returncode == 0 and completed.stdout:
            version = completed.stdout.splitlines()[0]
    except (OSError, subprocess.TimeoutExpired):
        version = None
    return {"available": True, "path": path, "version": version}


def _encoder_status() -> dict[str, Any]:
    if not shutil.which("ffmpeg"):
        available: set[str] = set()
    else:
        try:
            available = available_encoders()
        except OSError:
            available = set()
    return {
        ENCODER_AV1_NVENC: {
            "available": ENCODER_AV1_NVENC in available,
            "usable": _encoder_probe(ENCODER_AV1_NVENC) if ENCODER_AV1_NVENC in available else False,
            "label": "AV1/NVENC",
        },
        ENCODER_NVENC: {
            "available": ENCODER_NVENC in available,
            "usable": _encoder_probe(ENCODER_NVENC) if ENCODER_NVENC in available else False,
            "label": "HEVC/NVENC",
        },
        ENCODER_LIBX265: {
            "available": ENCODER_LIBX265 in available,
            "usable": _encoder_probe(ENCODER_LIBX265) if ENCODER_LIBX265 in available else False,
            "label": "x265 CPU",
        },
    }


def _encoder_probe(encoder: str) -> bool:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return False
    try:
        completed = subprocess.run(
            [
                ffmpeg,
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "testsrc2=size=320x180:rate=1",
                "-frames:v",
                "1",
                "-c:v",
                encoder,
                "-f",
                "null",
                "-",
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=8,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return completed.returncode == 0


def _scan_from_request(
    request: dict[str, Any],
    state: AppState,
    *,
    progress_callback=None,
    should_cancel=None,
) -> ScanResult:
    paths = request.get("paths") or []
    if not paths:
        raise HTTPException(status_code=400, detail="paths is required")
    result = state.scan_cache.scan(
        paths,
        include_subfolders=bool(request.get("include_subfolders", False)),
        skip_hevc=bool(request.get("skip_hevc", True)),
        skip_av1=bool(request.get("skip_av1", True)),
        filters=ScanFilters.from_dict(request.get("filters")),
        probe=probe_file,
        progress_callback=progress_callback,
        should_cancel=should_cancel,
    )
    preset = str(request.get("preset") or "balanced")
    encoder = str(request.get("encoder") or ENCODER_AV1_NVENC)
    if progress_callback:
        progress_callback({"phase": "finalizing", "done": 0, "total": 1})
    result = _apply_analysis_decisions(result, state, preset=preset, encoder=encoder)
    if progress_callback:
        progress_callback({"phase": "finalizing", "done": 1, "total": 1})
    if request.get("preview"):
        state.preview_scan_result = result
    else:
        state.scan_result = result
        state.preview_scan_result = result
        state.plan_result = None
        state.analysis_result = None
        session = state.session.load()
        ui = dict(session.get("ui") or {})
        ui["paths"] = [normalize_path_identity(path) for path in paths]
        session["ui"] = ui
        session["scan_result"] = result.to_dict()
        session["plan_result"] = None
        saved = state.session.save(session)
        state.analysis_result = (
            saved.get("analysis_result")
            if isinstance(saved.get("analysis_result"), dict)
            else None
        )
    state.refresh_registry()
    return result


def _start_analysis_job(
    state: AppState,
    request: dict[str, Any],
    *,
    kind: str,
) -> AnalysisJob:
    active = state.analysis_queue.active_job()
    if active is not None:
        raise RuntimeError("Analysis is already running")
    worker_status = state.analysis_queue.worker_status()
    if not worker_status.get("alive"):
        raise RuntimeError("Analysis worker is not running")
    scan = (
        ScanResult.from_dict(request["scan_result"])
        if "scan_result" in request
        else state.scan_result
    )
    if scan is None:
        raise ValueError("No scan result available")
    settings_payload = request.get("settings")
    settings = settings_payload if isinstance(settings_payload, dict) else {}
    preset = str(request.get("preset") or settings.get("preset") or "balanced")
    encoder = str(request.get("encoder") or ENCODER_AV1_NVENC)
    payload = dict(request)
    payload["scan_result"] = scan.to_dict()
    payload["preset"] = preset
    payload["encoder"] = encoder
    return state.analysis_queue.create_job(
        kind=kind,
        request=payload,
        preset=preset,
        encoder=encoder,
    )


def _wait_for_analysis_job(
    state: AppState,
    job_id: str,
    *,
    raw: bool = False,
    timeout_seconds: float = 12 * 60 * 60,
) -> dict[str, Any] | None:
    started_at = time.monotonic()
    while True:
        job = state.analysis_queue.get_job(job_id)
        if job is None:
            raise RuntimeError("Analysis job disappeared")
        if job.status in TERMINAL_ANALYSIS_STATUSES:
            if job.status == "error":
                raise RuntimeError(job.error or "Analysis failed")
            if job.status == "canceled":
                raise RuntimeError(job.error or "Analysis canceled")
            if raw:
                _refresh_analysis_result_from_session(state)
                return job.result
            result = _analysis_job_result(job)
            _refresh_analysis_result_from_session(state)
            return result
        if time.monotonic() - started_at > timeout_seconds:
            raise RuntimeError("Analysis timed out")
        time.sleep(0.5)


def _stream_analysis_job(state: AppState, job_id: str):
    last_event_id = 0
    while True:
        try:
            events = state.analysis_queue.events_since(job_id, last_event_id)
            job = state.analysis_queue.get_job(job_id)
        except Exception as exc:
            yield _json_line({"type": "error", "detail": f"Analysis stream failed: {exc}"})
            return
        for stored_event in events:
            last_event_id = stored_event.id
            event = dict(stored_event.event)
            if event.get("type") == "complete":
                _refresh_analysis_result_from_session(state)
            yield _json_line(event)
            if event.get("type") in {"complete", "error", "canceled"}:
                return
        if job is None:
            yield _json_line({"type": "error", "detail": "Analysis job disappeared"})
            return
        if job.status in TERMINAL_ANALYSIS_STATUSES:
            if job.status == "error":
                yield _json_line({"type": "error", "detail": job.error or "Analysis failed"})
                return
            if job.status == "canceled":
                yield _json_line({"type": "canceled", "detail": job.error or "Analysis canceled"})
                return
            result = _analysis_job_result(job)
            _refresh_analysis_result_from_session(state)
            yield _json_line(
                {
                    "type": "complete",
                    "paused": job.status == "paused",
                    "result": result or analysis_result_from_recommendations({}, preset=job.preset),
                }
            )
            return
        time.sleep(0.5)


def _analysis_job_result(job: AnalysisJob) -> dict[str, Any] | None:
    if not isinstance(job.result, dict):
        return None
    if job.kind == ANALYSIS_KIND_MANUAL_CQ:
        result = job.result.get("result")
        return result if isinstance(result, dict) else None
    return job.result


def _apply_analysis_decisions(
    scan: ScanResult,
    state: AppState,
    *,
    preset: str | None = None,
    encoder: str | None = None,
) -> ScanResult:
    # Index once: reloading analysis-decisions.json for every scan item made
    # previews of large libraries very slow. Decisions are keyed by path+size, so
    # only files whose size changed (for example a re-download) lose their prior
    # not-worth marker.
    decisions_by_identity = state.analysis_decisions.decisions_by_identity(
        preset=preset,
        encoder=encoder,
        status=ANALYSIS_STATUS_NOT_WORTH,
    )
    if not decisions_by_identity:
        return scan

    items = []
    changed = False
    for item in scan.items:
        identity = identity_for_item(item)
        decision = decisions_by_identity.get(identity.key) if identity else None
        marker = _scan_analysis_decision_marker(decision)
        if marker:
            items.append(replace(item, analysis_decision=marker))
            changed = True
        else:
            items.append(item)
    return replace(scan, items=items) if changed else scan


def _scan_analysis_decision_marker(decision: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(decision, dict):
        return None
    recommendation = decision.get("recommendation")
    recommendation = recommendation if isinstance(recommendation, dict) else {}
    status = str(decision.get("status") or recommendation.get("status") or "")
    if status != ANALYSIS_STATUS_NOT_WORTH:
        return None
    marker: dict[str, Any] = {
        "status": status,
        "preset": str(decision.get("preset") or ""),
        "encoder": str(decision.get("encoder") or ""),
        "reason": str(
            decision.get("reason")
            or recommendation.get("reason")
            or "Previously analyzed as not worth transcoding"
        ),
    }
    if recommendation.get("estimated_savings_ratio") is not None:
        marker["estimated_savings_ratio"] = recommendation.get("estimated_savings_ratio")
    return marker


def _record_analysis_decisions(
    state: AppState,
    scan: ScanResult,
    analysis_result: dict[str, Any],
    *,
    preset: str,
    encoder: str,
) -> None:
    recommendations = analysis_result.get("by_source")
    if not isinstance(recommendations, dict):
        return
    by_path = {item.path: item for item in scan.items}
    state.analysis_decisions.record_recommendations(
        by_path,
        recommendations,
        preset=preset,
        encoder=encoder,
    )


def _record_single_analysis_recommendation(
    state: AppState,
    scan: ScanResult,
    recommendation: dict[str, Any],
    *,
    preset: str,
    encoder: str,
    preserve_manual: bool = True,
) -> None:
    source_path = str(recommendation.get("source_path") or "")
    if not source_path:
        return
    by_path = {item.path: item for item in scan.items}
    item = by_path.get(source_path)
    if not item:
        return
    state.analysis_decisions.record_recommendation(
        item,
        recommendation,
        preset=preset,
        encoder=encoder,
    )
    incoming = analysis_result_from_recommendations(
        {source_path: dict(recommendation)},
        preset=preset,
    )
    existing = state.analysis_result if isinstance(state.analysis_result, dict) else None
    state.analysis_result = merge_analysis_results(
        existing,
        incoming,
        allowed_paths=[item.path for item in scan.items],
        preserve_manual=preserve_manual,
    )
    _persist_analysis_result_to_session(state, preserve_manual=preserve_manual)


def _persist_analysis_result_to_session(
    state: AppState,
    *,
    preserve_manual: bool = True,
) -> None:
    if not has_analysis_rows(state.analysis_result):
        return
    saved = state.session.merge_analysis_result(
        state.analysis_result,
        preserve_manual=preserve_manual,
    )
    state.analysis_result = saved.get("analysis_result")


def _refresh_analysis_result_from_session(state: AppState) -> None:
    session = state.session.load()
    state.analysis_result = (
        session.get("analysis_result")
        if isinstance(session.get("analysis_result"), dict)
        else None
    )


def _scan_item_for_path(state: AppState, path: str) -> Any:
    for scan in (state.scan_result, state.preview_scan_result):
        if not scan:
            continue
        for item in scan.items:
            if item.path == path:
                return item
    return None


def _analysis_recommendation_for_path(state: AppState, path: str) -> dict[str, Any] | None:
    result = state.analysis_result if isinstance(state.analysis_result, dict) else None
    by_source = result.get("by_source") if result else None
    if not isinstance(by_source, dict):
        return None
    recommendation = by_source.get(path)
    return recommendation if isinstance(recommendation, dict) else None


def _analysis_candidate_for_quality(
    recommendation: dict[str, Any],
    quality_value: int,
    encoder: str,
) -> dict[str, Any] | None:
    candidates = recommendation.get("candidates")
    if not isinstance(candidates, list):
        return None
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        if (
            _optional_int(candidate.get("quality_value")) == quality_value
            and str(candidate.get("encoder") or ENCODER_AV1_NVENC) == encoder
        ):
            return candidate
    return None


def _analysis_windows(recommendation: dict[str, Any]) -> list[SampleWindow]:
    windows = recommendation.get("windows")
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


def _analysis_windows_for_compare(
    state: AppState,
    item: ScanItem,
    recommendation: dict[str, Any],
    *,
    encoder: str,
) -> list[SampleWindow]:
    windows = _analysis_windows(recommendation)
    if windows:
        return windows
    result = state.analysis_result if isinstance(state.analysis_result, dict) else {}
    preset = str(recommendation.get("preset") or result.get("preset") or "efficient")
    decision = state.analysis_decisions.matching_decision(
        item,
        preset=preset,
        encoder=encoder,
    )
    cached = decision.get("recommendation") if isinstance(decision, dict) else None
    return _analysis_windows(cached) if isinstance(cached, dict) else []


def _analysis_size_windows(recommendation: dict[str, Any]) -> list[SampleWindow]:
    windows = recommendation.get("size_windows")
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


def _compare_preview_window(request: dict[str, Any], item: Any) -> SampleWindow:
    window = request.get("window") if isinstance(request.get("window"), dict) else request
    start_seconds = _optional_float(window.get("start_seconds"))
    duration_seconds = _optional_float(window.get("duration_seconds"))
    if start_seconds is None or duration_seconds is None:
        raise ValueError("Timestamp and duration are required for side-by-side samples")
    if start_seconds < 0:
        raise ValueError("Timestamp cannot be negative")
    if duration_seconds <= 0:
        raise ValueError("Duration must be greater than zero")
    if duration_seconds > 120:
        raise ValueError("Side-by-side samples are limited to 120 seconds")

    source_duration = _optional_float(getattr(item, "duration_seconds", None))
    if source_duration and start_seconds >= source_duration:
        raise ValueError("Timestamp is past the end of this file")
    if source_duration and start_seconds + duration_seconds > source_duration:
        duration_seconds = source_duration - start_seconds

    return SampleWindow(round(start_seconds, 3), round(duration_seconds, 3))


def _merge_analysis_candidate(
    existing: dict[str, Any],
    incoming: dict[str, Any],
) -> dict[str, Any]:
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
    return {
        **existing,
        **incoming,
        "candidates": candidates,
        "manual_selected": True,
    }


def _read_log_file(path: str, *, max_bytes: int = 400_000) -> dict[str, Any]:
    log_path = Path(path).expanduser().resolve(strict=False)
    if log_path.suffix.lower() != ".log":
        raise OSError("Only log files can be viewed here")
    if not log_path.exists() or not log_path.is_file():
        raise OSError("Log file does not exist")
    size = log_path.stat().st_size
    truncated = size > max_bytes
    with log_path.open("rb") as handle:
        if truncated:
            handle.seek(max(0, size - max_bytes))
        raw = handle.read(max_bytes)
    return {
        "path": str(log_path),
        "name": log_path.name,
        "size_bytes": size,
        "truncated": truncated,
        "content": raw.decode("utf-8", errors="replace"),
    }


def _plan_from_dict(data: dict[str, Any]) -> PlanResult:
    settings = PlanSettings.from_dict(data["settings"])
    jobs = [
        PlanJob(
            id=job["id"],
            source_path=job["source_path"],
            output_path=job["output_path"],
            temp_output_path=job.get("temp_output_path"),
            replacement_target_path=job.get("replacement_target_path"),
            preset=job["preset"],
            output_mode=job["output_mode"],
            original_size_bytes=int(job["original_size_bytes"]),
            width=job.get("width"),
            height=job.get("height"),
            codec_name=job.get("codec_name"),
            codec_label=job.get("codec_label"),
            reason=job["reason"],
            cleanup_review_required=bool(job["cleanup_review_required"]),
            duration_seconds=job.get("duration_seconds"),
            quality_value=_optional_int(job.get("quality_value")),
            encoder=job.get("encoder"),
            analysis_status=job.get("analysis_status"),
            analysis_reason=job.get("analysis_reason"),
            estimated_output_size_bytes=_optional_int(
                job.get("estimated_output_size_bytes")
            ),
            estimated_savings_ratio=_optional_float(job.get("estimated_savings_ratio")),
        )
        for job in data.get("jobs", [])
    ]
    return PlanResult(
        settings=settings,
        jobs=jobs,
        skipped=list(data.get("skipped") or []),
        warnings=list(data.get("warnings") or []),
        created_at=str(data.get("created_at") or ""),
    )


def _restore_session_models(state: AppState, session: dict[str, Any]) -> None:
    state.scan_result = _safe_scan_from_dict(session.get("scan_result"))
    preview_scan = _session_preview_scan(session)
    if preview_scan is not None:
        state.preview_scan_result = preview_scan
    state.plan_result = _safe_plan_from_dict(session.get("plan_result"))
    state.analysis_result = (
        session.get("analysis_result")
        if isinstance(session.get("analysis_result"), dict)
        else None
    )


def _safe_scan_from_dict(data: Any) -> ScanResult | None:
    if not isinstance(data, dict):
        return None
    try:
        return ScanResult.from_dict(data)
    except (KeyError, TypeError, ValueError):
        return None


def _session_preview_scan(session: dict[str, Any]) -> ScanResult | None:
    ui = session.get("ui")
    if not isinstance(ui, dict):
        return None
    advanced = ui.get("advanced")
    if not isinstance(advanced, dict):
        return None
    return _safe_scan_from_dict(advanced.get("preview"))


def _safe_plan_from_dict(data: Any) -> PlanResult | None:
    if not isinstance(data, dict):
        return None
    try:
        return _plan_from_dict(data)
    except (KeyError, TypeError, ValueError):
        return None


def _history_meta(state: AppState) -> dict[str, str]:
    state_dir = default_state_dir()
    meta = {
        "state_dir": str(state_dir),
        "history_path": str(state.history.path),
        "logs_dir": str(state_dir / "logs"),
    }
    if state.history.last_warning:
        meta["warning"] = state.history.last_warning
    return meta


def _auto_replace_history_outputs(state: AppState) -> None:
    session = state.session.load()
    ui = session.get("ui") if isinstance(session, dict) else None
    if not isinstance(ui, dict) or ui.get("auto_replace_history") is not True:
        return
    for candidate in cleanup_candidates(state.history):
        cleanup_original(
            str(candidate["run_id"]),
            str(candidate["job_id"]),
            history=state.history,
            source_path=str(candidate["source_path"]),
            output_path=str(candidate["output_path"]),
        )


def _active_run_id(state: AppState) -> str | None:
    manager = state.run_manager
    if not manager:
        return None
    worker = manager.worker_status() if hasattr(manager, "worker_status") else {}
    if isinstance(worker, dict) and worker.get("active_run_id"):
        return str(worker.get("active_run_id"))
    current = getattr(manager, "current_run", None)
    if current is not None and getattr(current, "id", None):
        if getattr(manager, "is_running", lambda: False)():
            return str(current.id)
    return None


def _runs_to_dict(state: AppState, runs: list[RunRecord]) -> list[dict[str, Any]]:
    return [_run_to_dict(state, run) for run in runs]


def _run_to_dict(state: AppState, run: RunRecord) -> dict[str, Any]:
    from .payload_compact import compact_run_dict

    payload = compact_run_dict(run.to_dict())
    jobs_payload = payload.get("jobs") if isinstance(payload.get("jobs"), list) else []
    for job_payload, job in zip(jobs_payload, run.jobs):
        if isinstance(job_payload, dict):
            job_payload.update(cleanup_actions_for_job(run.settings, job))
            annotated = annotate_job_payload(job_payload)
            job_payload.clear()
            job_payload.update(annotated)
    is_managed = getattr(state.run_manager, "is_managed", None)
    managed = bool(is_managed and is_managed(run.id))
    payload["worker_managed"] = managed
    worker_status = getattr(state.run_manager, "worker_status", None)
    if managed and worker_status:
        payload["worker"] = worker_status()
    return payload


def _json_line(payload: dict[str, Any]) -> str:
    return f"{json.dumps(payload)}\n"


def _optional_int(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _optional_float(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _optional_path_match(value: Any) -> str | None:
    if value is None:
        return None
    path = str(value)
    return path or None


app = create_app()
