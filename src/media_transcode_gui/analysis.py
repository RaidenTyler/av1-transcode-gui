from __future__ import annotations

import json
import math
import os
import shutil
import signal
import subprocess
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from uuid import uuid4

from .constants import PRESET_EFFICIENT, default_state_dir
from .models import JsonObject, RunRecord, ScanItem, ScanResult
from .presets import (
    ENCODER_AV1_NVENC,
    ENCODER_LIBX265,
    ENCODER_NVENC,
    resolve_encoder,
    video_encoder_args,
)
from .presets import preset_for_job

ANALYSIS_STATUS_RECOMMENDED = "recommended"
ANALYSIS_STATUS_NOT_WORTH = "not_worth"
ANALYSIS_STATUS_ERROR = "error"
ANALYSIS_STATUS_ALREADY_TRIED = "already_tried"

AV1_ADAPTIVE_BOUND_WIDTH = 4
AV1_ADAPTIVE_MIN_CQ = 20
AV1_ADAPTIVE_MAX_CQ = 50
# Full four-window encode/VMAF candidates are the expensive part. Use cheap
# calibration to model the file, then fully analyze a perceptually spaced curve.
AV1_TOTAL_MAX_PROBES = 5
AV1_SCREENING_MAX_PROBES = 3
AV1_SCREENING_WINDOW_COUNT = 2
OPERATOR_VMAF_EDGE_TARGET = 88.5
OPERATOR_VMAF_CURVE_TARGETS = (94.0, 92.0, 90.0, OPERATOR_VMAF_EDGE_TARGET)
OPERATOR_VMAF_CALIBRATION_TARGET = 94.0
OPERATOR_VMAF_TARGET_TOLERANCE = 0.6
DEFAULT_SAMPLE_SECONDS = 8.0
SOURCE_SAMPLE_LIGHT_RATIO = 0.90
# Calibration for the current measurement stack: NEG model, per-window
# frame p5, then the average across hard/dark scout windows. This is a suggested
# range. Scores below 88 are outside the usable quality range and are
# not offered as transcode choices. The worst-window score remains advisory.
TARGET_VMAF_MIN = 88.0
TARGET_VMAF_MAX = 90.0
VMAF_MODEL_NEG = "vmaf_v0.6.1neg"
VMAF_MODEL_4K_NEG = "vmaf_4k_v0.6.1neg"
VMAF_SCREENING_WINDOWS = 1
VMAF_SCREENING_SUBSAMPLE = 5
VMAF_FULL_SUBSAMPLE = 1
SAMPLE_POSITIONS = (0.30, 0.60, 0.90)
SOURCE_SCOUT_FPS = 12
SOURCE_SCOUT_WIDTH = 320
SOURCE_SCOUT_STEP_SECONDS = 1.0
SOURCE_SCOUT_SAMPLE_WINDOW_COUNT = 4
BROAD_SAMPLE_WINDOW_COUNT = 4
SOURCE_SCOUT_EDGE_EXCLUSION_SECONDS = 60.0
SOURCE_SCOUT_SCENE_CUT_THRESHOLD = 10.0
AV1_ANALYSIS_ANCHOR_BY_HEIGHT = {
    "low": 36,
    "hd": 40,
    "uhd": 40,
}


class AnalysisCanceled(Exception):
    pass


# Bounded multi-file analysis: same quality work, better hardware overlap.
# Defaults keep NVENC + VMAF from fighting themselves on a 16-thread CPU / single GPU.
DEFAULT_ANALYSIS_FILE_CONCURRENCY = 2
DEFAULT_ANALYSIS_NVENC_SLOTS = 2
DEFAULT_ANALYSIS_SCOUT_SLOTS = 1
MAX_ANALYSIS_FILE_CONCURRENCY = 4


class AnalysisPhaseTimings:
    """Wall-clock seconds spent in each analysis phase for one file."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.scout_seconds = 0.0
        self.encode_seconds = 0.0
        self.vmaf_seconds = 0.0
        self.total_seconds = 0.0

    def add(self, phase: str, seconds: float) -> None:
        if seconds <= 0:
            return
        with self._lock:
            if phase == "scout":
                self.scout_seconds += seconds
            elif phase == "encode":
                self.encode_seconds += seconds
            elif phase == "vmaf":
                self.vmaf_seconds += seconds

    def to_dict(self) -> JsonObject:
        with self._lock:
            return {
                "scout_seconds": round(self.scout_seconds, 3),
                "encode_seconds": round(self.encode_seconds, 3),
                "vmaf_seconds": round(self.vmaf_seconds, 3),
                "total_seconds": round(self.total_seconds, 3),
            }


@dataclass(frozen=True)
class AnalysisResources:
    """Shared gates for concurrent file analysis."""

    file_concurrency: int
    nvenc_slots: int
    scout_slots: int
    vmaf_threads: int
    nvenc_semaphore: threading.Semaphore = field(repr=False)
    scout_semaphore: threading.Semaphore = field(repr=False)

    @classmethod
    def create(
        cls,
        *,
        file_concurrency: int | None = None,
        nvenc_slots: int | None = None,
        scout_slots: int | None = None,
    ) -> "AnalysisResources":
        concurrency = resolve_analysis_file_concurrency(file_concurrency)
        nvenc = resolve_positive_int(
            nvenc_slots,
            env_name="MEDIA_TRANSCODE_ANALYSIS_NVENC_SLOTS",
            default=DEFAULT_ANALYSIS_NVENC_SLOTS,
            maximum=MAX_ANALYSIS_FILE_CONCURRENCY,
        )
        scout = resolve_positive_int(
            scout_slots,
            env_name="MEDIA_TRANSCODE_ANALYSIS_SCOUT_SLOTS",
            default=DEFAULT_ANALYSIS_SCOUT_SLOTS,
            maximum=MAX_ANALYSIS_FILE_CONCURRENCY,
        )
        return cls(
            file_concurrency=concurrency,
            nvenc_slots=nvenc,
            scout_slots=scout,
            vmaf_threads=vmaf_threads_for_concurrency(concurrency),
            nvenc_semaphore=threading.Semaphore(nvenc),
            scout_semaphore=threading.Semaphore(scout),
        )


_analysis_resources: ContextVar[AnalysisResources | None] = ContextVar(
    "analysis_resources",
    default=None,
)
_analysis_phase_timings: ContextVar[AnalysisPhaseTimings | None] = ContextVar(
    "analysis_phase_timings",
    default=None,
)


def resolve_analysis_file_concurrency(value: int | None = None) -> int:
    return resolve_positive_int(
        value,
        env_name="MEDIA_TRANSCODE_ANALYSIS_FILE_CONCURRENCY",
        default=DEFAULT_ANALYSIS_FILE_CONCURRENCY,
        maximum=MAX_ANALYSIS_FILE_CONCURRENCY,
    )


def resolve_positive_int(
    value: int | None,
    *,
    env_name: str,
    default: int,
    maximum: int,
) -> int:
    if value is None:
        raw = os.environ.get(env_name)
        if raw is None or not str(raw).strip():
            value = default
        else:
            try:
                value = int(raw)
            except ValueError:
                value = default
    return max(1, min(maximum, int(value)))


def vmaf_threads_for_concurrency(file_concurrency: int) -> int:
    cpus = os.cpu_count() or 4
    return max(1, cpus // max(1, file_concurrency))


def current_vmaf_threads() -> int:
    resources = _analysis_resources.get()
    if resources is not None:
        return resources.vmaf_threads
    return os.cpu_count() or 4


@contextmanager
def timed_analysis_phase(phase: str):
    timings = _analysis_phase_timings.get()
    started = time.perf_counter()
    try:
        yield
    finally:
        if timings is not None:
            timings.add(phase, time.perf_counter() - started)


@contextmanager
def analysis_nvenc_slot():
    resources = _analysis_resources.get()
    if resources is None:
        yield
        return
    resources.nvenc_semaphore.acquire()
    try:
        yield
    finally:
        resources.nvenc_semaphore.release()


@contextmanager
def analysis_scout_slot():
    resources = _analysis_resources.get()
    if resources is None:
        yield
        return
    resources.scout_semaphore.acquire()
    try:
        yield
    finally:
        resources.scout_semaphore.release()


def check_analysis_cancelled(should_cancel=None) -> None:
    if should_cancel and should_cancel():
        raise AnalysisCanceled("Analysis canceled")


def subprocess_failure_detail(completed: subprocess.CompletedProcess) -> str:
    """Human-readable reason for a non-zero analysis subprocess exit.

    Killed workers (systemd restart, OOM, cancel) often exit with a signal code
    and empty stderr — report that clearly instead of "ffmpeg exited 255: no stderr".
    """
    code = completed.returncode
    if code is None:
        return "process ended without an exit code"
    # Popen returns negative signal numbers (-9 SIGKILL, -15 SIGTERM).
    if code < 0:
        try:
            signal_name = signal.Signals(-code).name
        except (ValueError, AttributeError):
            signal_name = f"signal {-code}"
        return f"interrupted ({signal_name})"
    # Some wrappers map SIGKILL to 137 (128+9) or 255.
    if code in {137, 255} and not (completed.stderr or "").strip():
        return "interrupted (process killed; often a worker restart or cancel)"
    stderr = (completed.stderr or "").strip()
    if stderr:
        return f"exited {code}: {stderr.splitlines()[-1]}"
    return f"exited {code}: no stderr"


def run_analysis_subprocess(
    command: list[str],
    *,
    should_cancel=None,
    check: bool = False,
    capture_output: bool = False,
    text: bool = False,
    stdout=None,
    stderr=None,
    timeout: float | None = None,
) -> subprocess.CompletedProcess:
    check_analysis_cancelled(should_cancel)
    if capture_output:
        stdout = subprocess.PIPE if stdout is None else stdout
        stderr = subprocess.PIPE if stderr is None else stderr
    started_at = time.monotonic()
    process = subprocess.Popen(
        command,
        stdout=stdout,
        stderr=stderr,
        text=text,
    )
    try:
        while True:
            check_analysis_cancelled(should_cancel)
            if timeout is not None and time.monotonic() - started_at > timeout:
                process.kill()
                process.communicate()
                raise subprocess.TimeoutExpired(command, timeout)
            try:
                output, errors = process.communicate(timeout=0.2)
                completed = subprocess.CompletedProcess(command, process.returncode, output, errors)
                if check and completed.returncode != 0:
                    raise subprocess.CalledProcessError(
                        completed.returncode,
                        command,
                        output=completed.stdout,
                        stderr=completed.stderr,
                    )
                return completed
            except subprocess.TimeoutExpired:
                continue
    except AnalysisCanceled:
        process.kill()
        process.communicate()
        raise


@dataclass(frozen=True)
class SampleWindow:
    start_seconds: float
    duration_seconds: float

    def to_dict(self) -> JsonObject:
        return asdict(self)


@dataclass(frozen=True)
class SampleEncodeResult:
    output_size_bytes: int
    duration_seconds: float
    vmaf_score: float | None = None
    vmaf_scores: list[float] = field(default_factory=list)
    source_sample_size_bytes: int | None = None


@dataclass(frozen=True)
class SourceScoutWindow:
    start_seconds: float
    duration_seconds: float
    bitrate_mbps: float = 0.0
    motion_score: float = 0.0
    scene_score: float = 0.0
    scene_cut_count: float = 0.0
    luma_avg: float = 0.0
    combined_score: float = 0.0


@dataclass(frozen=True)
class AnalysisCandidate:
    quality_value: int
    estimated_output_size_bytes: int
    estimated_savings_bytes: int
    estimated_savings_ratio: float
    sample_output_size_bytes: int
    sample_duration_seconds: float
    encoder: str = ENCODER_AV1_NVENC
    vmaf_score: float | None = None
    vmaf_min_score: float | None = None
    sample_vmaf_scores: list[float] = field(default_factory=list)
    source_sample_size_bytes: int | None = None
    source_sample_bitrate_ratio: float | None = None

    def to_dict(self) -> JsonObject:
        return asdict(self)


@dataclass(frozen=True)
class AnalysisRecommendation:
    source_path: str
    status: str
    preset: str
    target_savings_min: float
    target_savings_max: float
    windows: list[SampleWindow]
    size_windows: list[SampleWindow] = field(default_factory=list)
    candidates: list[AnalysisCandidate] = field(default_factory=list)
    recommended_cq: int | None = None
    recommended_encoder: str | None = None
    estimated_output_size_bytes: int | None = None
    estimated_savings_bytes: int | None = None
    estimated_savings_ratio: float | None = None
    matched_history: JsonObject | None = None
    reason: str = ""
    phase_timings: JsonObject | None = None

    def to_dict(self) -> JsonObject:
        payload = asdict(self)
        payload["windows"] = [window.to_dict() for window in self.windows]
        payload["size_windows"] = [window.to_dict() for window in self.size_windows]
        payload["candidates"] = [candidate.to_dict() for candidate in self.candidates]
        if self.phase_timings is None:
            payload.pop("phase_timings", None)
        return payload


@dataclass(frozen=True)
class AnalysisResult:
    preset: str
    recommendations: list[AnalysisRecommendation]

    @property
    def summary(self) -> JsonObject:
        return {
            "total": len(self.recommendations),
            "recommended": sum(
                1
                for recommendation in self.recommendations
                if recommendation.status == ANALYSIS_STATUS_RECOMMENDED
            ),
            "not_worth": sum(
                1
                for recommendation in self.recommendations
                if recommendation.status == ANALYSIS_STATUS_NOT_WORTH
            ),
            "already_tried": sum(
                1
                for recommendation in self.recommendations
                if recommendation.status == ANALYSIS_STATUS_ALREADY_TRIED
            ),
            "error": sum(
                1
                for recommendation in self.recommendations
                if recommendation.status == ANALYSIS_STATUS_ERROR
            ),
        }

    @property
    def by_source(self) -> dict[str, JsonObject]:
        return {
            recommendation.source_path: recommendation.to_dict()
            for recommendation in self.recommendations
        }

    def to_dict(self) -> JsonObject:
        return {
            "preset": self.preset,
            "summary": self.summary,
            "recommendations": [
                recommendation.to_dict() for recommendation in self.recommendations
            ],
            "by_source": self.by_source,
        }


def analyze_scan(
    scan: ScanResult,
    *,
    preset: str,
    encoder: str = ENCODER_AV1_NVENC,
    history_runs: list[RunRecord] | None = None,
    state_dir: str | Path | None = None,
    sample_encoder=None,
    progress_callback=None,
    should_cancel=None,
    file_concurrency: int | None = None,
) -> AnalysisResult:
    targets = [item for item in scan.items if item.action == "convert"]

    root = Path(state_dir).expanduser() if state_dir else default_state_dir()
    analysis_dir = root / "analysis" / f"analysis-{uuid4().hex[:12]}"
    analysis_dir.mkdir(parents=True, exist_ok=True)
    resources = AnalysisResources.create(file_concurrency=file_concurrency)
    progress_lock = threading.Lock()

    def emit_progress(event: dict) -> None:
        if not progress_callback:
            return
        with progress_lock:
            progress_callback(event)

    recommendations: list[AnalysisRecommendation | None] = [None] * len(targets)
    try:
        if resources.file_concurrency <= 1 or len(targets) <= 1:
            for index, item in enumerate(targets, start=1):
                check_analysis_cancelled(should_cancel)
                emit_progress(
                    {
                        "type": "item_start",
                        "source_path": item.path,
                        "file_index": index,
                        "file_total": len(targets),
                        "candidate_total": AV1_TOTAL_MAX_PROBES,
                        "file_concurrency": resources.file_concurrency,
                        "vmaf_threads": resources.vmaf_threads,
                    }
                )
                recommendation = _analyze_scan_item(
                    item,
                    preset=preset,
                    encoder=encoder,
                    history_runs=history_runs or [],
                    analysis_dir=analysis_dir / f"item-{index:04d}",
                    sample_encoder=sample_encoder,
                    progress_callback=emit_progress,
                    should_cancel=should_cancel,
                    resources=resources,
                )
                recommendations[index - 1] = recommendation
                emit_progress(
                    {
                        "type": "item_complete",
                        "source_path": item.path,
                        "file_index": index,
                        "file_total": len(targets),
                        "recommendation": recommendation.to_dict(),
                        "phase_timings": recommendation.phase_timings,
                    }
                )
        else:
            _analyze_scan_concurrent(
                targets,
                recommendations=recommendations,
                preset=preset,
                encoder=encoder,
                history_runs=history_runs or [],
                analysis_dir=analysis_dir,
                sample_encoder=sample_encoder,
                progress_callback=emit_progress,
                should_cancel=should_cancel,
                resources=resources,
            )
    finally:
        shutil.rmtree(analysis_dir, ignore_errors=True)
    return AnalysisResult(
        preset=preset,
        recommendations=[item for item in recommendations if item is not None],
    )


def _analyze_scan_item(
    item: ScanItem,
    *,
    preset: str,
    encoder: str,
    history_runs: list[RunRecord],
    analysis_dir: Path,
    sample_encoder,
    progress_callback,
    should_cancel,
    resources: AnalysisResources,
) -> AnalysisRecommendation:
    resources_token = _analysis_resources.set(resources)
    timings = AnalysisPhaseTimings()
    timings_token = _analysis_phase_timings.set(timings)
    started = time.perf_counter()
    try:
        analysis_dir.mkdir(parents=True, exist_ok=True)
        recommendation = analyze_item(
            item,
            preset=preset,
            encoder=encoder,
            history_runs=history_runs,
            analysis_dir=analysis_dir,
            sample_encoder=sample_encoder,
            progress_callback=progress_callback,
            should_cancel=should_cancel,
        )
        timings.total_seconds = time.perf_counter() - started
        return replace(recommendation, phase_timings=timings.to_dict())
    finally:
        _analysis_resources.reset(resources_token)
        _analysis_phase_timings.reset(timings_token)


def _analyze_scan_concurrent(
    targets: list[ScanItem],
    *,
    recommendations: list[AnalysisRecommendation | None],
    preset: str,
    encoder: str,
    history_runs: list[RunRecord],
    analysis_dir: Path,
    sample_encoder,
    progress_callback,
    should_cancel,
    resources: AnalysisResources,
) -> None:
    """Run up to N files at once; stop starting new files on cancel/pause."""
    next_index = 0
    in_flight: dict = {}
    stop_submitting = False

    def submit_available(executor: ThreadPoolExecutor) -> None:
        nonlocal next_index
        while (
            not stop_submitting
            and next_index < len(targets)
            and len(in_flight) < resources.file_concurrency
        ):
            check_analysis_cancelled(should_cancel)
            index = next_index
            next_index += 1
            item = targets[index]
            if progress_callback:
                progress_callback(
                    {
                        "type": "item_start",
                        "source_path": item.path,
                        "file_index": index + 1,
                        "file_total": len(targets),
                        "candidate_total": AV1_TOTAL_MAX_PROBES,
                        "file_concurrency": resources.file_concurrency,
                        "vmaf_threads": resources.vmaf_threads,
                    }
                )
            future = executor.submit(
                _analyze_scan_item,
                item,
                preset=preset,
                encoder=encoder,
                history_runs=history_runs,
                analysis_dir=analysis_dir / f"item-{index + 1:04d}",
                sample_encoder=sample_encoder,
                progress_callback=progress_callback,
                should_cancel=should_cancel,
                resources=resources,
            )
            in_flight[future] = index

    def drain_in_flight() -> None:
        while in_flight:
            done, _ = wait(tuple(in_flight.keys()), return_when=FIRST_COMPLETED)
            for future in done:
                index = in_flight.pop(future, None)
                if index is None:
                    continue
                try:
                    recommendation = future.result()
                except Exception:
                    continue
                recommendations[index] = recommendation
                if progress_callback:
                    try:
                        progress_callback(
                            {
                                "type": "item_complete",
                                "source_path": targets[index].path,
                                "file_index": index + 1,
                                "file_total": len(targets),
                                "recommendation": recommendation.to_dict(),
                                "phase_timings": recommendation.phase_timings,
                            }
                        )
                    except Exception:
                        pass

    with ThreadPoolExecutor(max_workers=resources.file_concurrency) as executor:
        submit_available(executor)
        while in_flight:
            done, _ = wait(tuple(in_flight.keys()), return_when=FIRST_COMPLETED)
            for future in done:
                index = in_flight.pop(future)
                try:
                    recommendation = future.result()
                except AnalysisCanceled:
                    stop_submitting = True
                    drain_in_flight()
                    raise
                recommendations[index] = recommendation
                if progress_callback:
                    try:
                        # item_complete may raise pause-after-current from the worker.
                        progress_callback(
                            {
                                "type": "item_complete",
                                "source_path": targets[index].path,
                                "file_index": index + 1,
                                "file_total": len(targets),
                                "recommendation": recommendation.to_dict(),
                                "phase_timings": recommendation.phase_timings,
                            }
                        )
                    except Exception:
                        # Cancel/pause control-flow: keep finished results, drain peers.
                        stop_submitting = True
                        drain_in_flight()
                        raise
            if stop_submitting:
                break
            try:
                submit_available(executor)
            except AnalysisCanceled:
                stop_submitting = True
                drain_in_flight()
                raise


def analyze_item(
    item: ScanItem,
    *,
    preset: str,
    encoder: str,
    history_runs: list[RunRecord],
    analysis_dir: Path,
    sample_encoder,
    progress_callback=None,
    should_cancel=None,
) -> AnalysisRecommendation:
    check_analysis_cancelled(should_cancel)
    target_min, target_max = target_savings_for_preset(preset)
    if not item.duration_seconds or item.duration_seconds <= 0:
        return AnalysisRecommendation(
            source_path=item.path,
            status=ANALYSIS_STATUS_ERROR,
            preset=preset,
            target_savings_min=target_min,
            target_savings_max=target_max,
            windows=[],
            reason="Duration is unknown",
        )

    try:
        windows = analysis_sample_windows(
            item,
            analysis_dir=analysis_dir,
            enable_source_scout=sample_encoder is None,
            should_cancel=should_cancel,
        )
        size_windows = (
            broad_sample_windows(item.duration_seconds)
            if sample_encoder is None
            else windows
        )
    except (OSError, RuntimeError, ValueError) as exc:
        return AnalysisRecommendation(
            source_path=item.path,
            status=ANALYSIS_STATUS_ERROR,
            preset=preset,
            target_savings_min=target_min,
            target_savings_max=target_max,
            windows=[],
            candidates=[],
            reason=str(exc),
        )
    try:
        candidates = adaptive_av1_candidates(
            item,
            quality_windows=windows,
            size_windows=size_windows,
            preset=preset,
            analysis_dir=analysis_dir,
            sample_encoder=sample_encoder,
            progress_callback=progress_callback,
            should_cancel=should_cancel,
        )
    except (OSError, RuntimeError, ValueError) as exc:
        return AnalysisRecommendation(
            source_path=item.path,
            status=ANALYSIS_STATUS_ERROR,
            preset=preset,
            target_savings_min=target_min,
            target_savings_max=target_max,
            windows=windows,
            size_windows=size_windows,
            candidates=[],
            reason=str(exc),
        )

    selected = select_tradeoff_candidate(candidates, preset)
    visible_candidates = viable_transcode_candidates(candidates)

    if selected:
        history_match = matching_history_attempt(item, selected.quality_value, selected.encoder, history_runs)
        if history_match:
            return AnalysisRecommendation(
                source_path=item.path,
                status=ANALYSIS_STATUS_ALREADY_TRIED,
                preset=preset,
                target_savings_min=target_min,
                target_savings_max=target_max,
                windows=windows,
                size_windows=size_windows,
                candidates=visible_candidates,
                recommended_cq=selected.quality_value,
                recommended_encoder=selected.encoder,
                estimated_output_size_bytes=selected.estimated_output_size_bytes,
                estimated_savings_bytes=selected.estimated_savings_bytes,
                estimated_savings_ratio=selected.estimated_savings_ratio,
                matched_history=history_match,
                reason=f"{encoder_label(selected.encoder)} CQ {selected.quality_value} was already tried for this source",
            )
        return AnalysisRecommendation(
            source_path=item.path,
            status=ANALYSIS_STATUS_RECOMMENDED,
            preset=preset,
            target_savings_min=target_min,
            target_savings_max=target_max,
            windows=windows,
            size_windows=size_windows,
            candidates=visible_candidates,
            recommended_cq=selected.quality_value,
            recommended_encoder=selected.encoder,
            estimated_output_size_bytes=selected.estimated_output_size_bytes,
            estimated_savings_bytes=selected.estimated_savings_bytes,
            estimated_savings_ratio=selected.estimated_savings_ratio,
            reason=selection_reason(selected, preset),
        )

    best = max(visible_candidates, key=lambda candidate: candidate.estimated_savings_ratio, default=None)
    if best is None:
        best = max(candidates, key=lambda candidate: candidate.estimated_savings_ratio, default=None)

    return AnalysisRecommendation(
        source_path=item.path,
        status=ANALYSIS_STATUS_NOT_WORTH,
        preset=preset,
        target_savings_min=target_min,
        target_savings_max=target_max,
        windows=windows,
        size_windows=size_windows,
        candidates=visible_candidates,
        estimated_output_size_bytes=best.estimated_output_size_bytes if best else None,
        estimated_savings_bytes=best.estimated_savings_bytes if best else None,
        estimated_savings_ratio=best.estimated_savings_ratio if best else None,
        reason=not_worth_reason(candidates, preset),
    )


def analyze_manual_cq(
    item: ScanItem,
    *,
    preset: str,
    quality_value: int,
    encoder: str = ENCODER_AV1_NVENC,
    state_dir: str | Path | None = None,
    windows: list[SampleWindow] | None = None,
    size_windows: list[SampleWindow] | None = None,
    sample_encoder=None,
    should_cancel=None,
) -> AnalysisRecommendation:
    check_analysis_cancelled(should_cancel)
    target_min, target_max = target_savings_for_preset(preset)
    if not item.duration_seconds or item.duration_seconds <= 0:
        return AnalysisRecommendation(
            source_path=item.path,
            status=ANALYSIS_STATUS_ERROR,
            preset=preset,
            target_savings_min=target_min,
            target_savings_max=target_max,
            windows=[],
            reason="Duration is unknown",
        )

    quality_value = clamp_cq(quality_value)
    root = Path(state_dir).expanduser() if state_dir else default_state_dir()
    analysis_dir = root / "analysis" / f"manual-cq-{uuid4().hex[:12]}"
    analysis_dir.mkdir(parents=True, exist_ok=True)
    try:
        quality_windows = windows or analysis_sample_windows(
            item,
            analysis_dir=analysis_dir,
            enable_source_scout=sample_encoder is None,
            should_cancel=should_cancel,
        )
        estimate_windows = (
            size_windows
            or (broad_sample_windows(item.duration_seconds) if sample_encoder is None else quality_windows)
        )
        source_sample_size_bytes = (
            None
            if sample_encoder is not None
            else source_video_sample_size_bytes(item, estimate_windows, should_cancel=should_cancel)
        )
        candidate = analyze_candidate(
            item,
            windows=estimate_windows,
            quality_windows=quality_windows,
            quality_value=quality_value,
            encoder=encoder,
            analysis_dir=analysis_dir,
            sample_encoder=sample_encoder,
            vmaf_window_count=None,
            vmaf_subsample=VMAF_FULL_SUBSAMPLE,
            force_vmaf=True,
            source_sample_size_bytes=source_sample_size_bytes,
            should_cancel=should_cancel,
        )
    except (OSError, RuntimeError, ValueError) as exc:
        return AnalysisRecommendation(
            source_path=item.path,
            status=ANALYSIS_STATUS_ERROR,
            preset=preset,
            target_savings_min=target_min,
            target_savings_max=target_max,
            windows=windows or [],
            size_windows=size_windows or [],
            reason=str(exc),
        )
    finally:
        shutil.rmtree(analysis_dir, ignore_errors=True)

    if candidate.estimated_savings_ratio <= 0:
        return AnalysisRecommendation(
            source_path=item.path,
            status=ANALYSIS_STATUS_NOT_WORTH,
            preset=preset,
            target_savings_min=target_min,
            target_savings_max=target_max,
            windows=quality_windows,
            size_windows=estimate_windows,
            candidates=[],
            estimated_output_size_bytes=candidate.estimated_output_size_bytes,
            estimated_savings_bytes=candidate.estimated_savings_bytes,
            estimated_savings_ratio=candidate.estimated_savings_ratio,
            reason="Output would not be smaller than the original",
        )

    quality_score = primary_vmaf_for_candidate(candidate)
    if quality_score is None or quality_score < TARGET_VMAF_MIN:
        reason = (
            "VMAF could not be measured for this candidate"
            if quality_score is None
            else (
                f"Average VMAF {quality_score:.1f} is below your "
                f"{TARGET_VMAF_MIN:.0f} floor; skip transcode"
            )
        )
        return AnalysisRecommendation(
            source_path=item.path,
            status=ANALYSIS_STATUS_NOT_WORTH,
            preset=preset,
            target_savings_min=target_min,
            target_savings_max=target_max,
            windows=quality_windows,
            size_windows=estimate_windows,
            candidates=[],
            estimated_output_size_bytes=candidate.estimated_output_size_bytes,
            estimated_savings_bytes=candidate.estimated_savings_bytes,
            estimated_savings_ratio=candidate.estimated_savings_ratio,
            reason=reason,
        )

    return AnalysisRecommendation(
        source_path=item.path,
        status=ANALYSIS_STATUS_RECOMMENDED,
        preset=preset,
        target_savings_min=target_min,
        target_savings_max=target_max,
        windows=quality_windows,
        size_windows=estimate_windows,
        candidates=[candidate],
        recommended_cq=candidate.quality_value,
        recommended_encoder=candidate.encoder,
        estimated_output_size_bytes=candidate.estimated_output_size_bytes,
        estimated_savings_bytes=candidate.estimated_savings_bytes,
        estimated_savings_ratio=candidate.estimated_savings_ratio,
        reason=f"Selected {encoder_label(candidate.encoder)} CQ {candidate.quality_value}",
    )


def analyze_candidate(
    item: ScanItem,
    *,
    windows: list[SampleWindow],
    quality_windows: list[SampleWindow] | None = None,
    quality_value: int,
    encoder: str,
    analysis_dir: Path,
    sample_encoder,
    vmaf_window_count: int | None = VMAF_SCREENING_WINDOWS,
    vmaf_subsample: int = VMAF_SCREENING_SUBSAMPLE,
    force_vmaf: bool = False,
    progress_callback=None,
    candidate_index: int | None = None,
    candidate_total: int | None = None,
    source_sample_size_bytes: int | None = None,
    should_cancel=None,
) -> AnalysisCandidate:
    check_analysis_cancelled(should_cancel)
    quality_windows = quality_windows or windows
    if sample_encoder is not None:
        return _analyze_candidate_with_encoder(
            item,
            windows=windows,
            quality_value=quality_value,
            encoder=encoder,
            analysis_dir=analysis_dir,
            sample_encoder=sample_encoder,
            source_sample_size_bytes=source_sample_size_bytes,
        )

    sample_output_size = 0
    sample_duration = 0.0
    encoded_windows: list[tuple[SampleWindow, Path]] = []
    for index, window in enumerate(windows, start=1):
        output_path = analysis_dir / f"{Path(item.path).stem}-cq{quality_value}-size-{index}.mkv"
        try:
            emit_candidate_progress(
                progress_callback,
                item,
                candidate_index,
                candidate_total,
                quality_value,
                encoder,
                phase="encoding",
                phase_label=f"Encoding size sample {index}/{len(windows)}",
                phase_done=index - 1,
                phase_total=len(windows),
            )
            output_size = encode_sample_window(
                item,
                window,
                quality_value,
                output_path,
                encoder,
                should_cancel=should_cancel,
            )
            sample_output_size += output_size
            sample_duration += window.duration_seconds
            encoded_windows.append((window, output_path))
            emit_candidate_progress(
                progress_callback,
                item,
                candidate_index,
                candidate_total,
                quality_value,
                encoder,
                phase="encoding",
                phase_label=f"Encoding size sample {index}/{len(windows)}",
                phase_done=index,
                phase_total=len(windows),
            )
        except (OSError, RuntimeError, ValueError, AnalysisCanceled):
            output_path.unlink(missing_ok=True)
            raise

    if sample_duration <= 0:
        for _, output_path in encoded_windows:
            output_path.unlink(missing_ok=True)
        raise ValueError("Sample duration was zero")

    estimated_output_size, source_sample_bitrate_ratio = estimate_output_size_from_samples(
        item,
        sample_output_size_bytes=sample_output_size,
        sample_duration_seconds=sample_duration,
        source_sample_size_bytes=source_sample_size_bytes,
    )
    estimated_savings = item.size_bytes - estimated_output_size
    estimated_savings_ratio = estimated_savings / item.size_bytes if item.size_bytes else 0.0

    vmaf_scores: list[float] = []
    if force_vmaf or estimated_savings_ratio > 0:
        quality_encoded_windows = encoded_windows
        if not sample_window_lists_match(windows, quality_windows):
            quality_encoded_windows = []
            for index, window in enumerate(quality_windows, start=1):
                output_path = analysis_dir / f"{Path(item.path).stem}-cq{quality_value}-quality-{index}.mkv"
                try:
                    emit_candidate_progress(
                        progress_callback,
                        item,
                        candidate_index,
                        candidate_total,
                        quality_value,
                        encoder,
                        phase="encoding",
                        phase_label=f"Encoding quality sample {index}/{len(quality_windows)}",
                        phase_done=index - 1,
                        phase_total=len(quality_windows),
                    )
                    encode_sample_window(
                        item,
                        window,
                        quality_value,
                        output_path,
                        encoder,
                        should_cancel=should_cancel,
                    )
                    quality_encoded_windows.append((window, output_path))
                    emit_candidate_progress(
                        progress_callback,
                        item,
                        candidate_index,
                        candidate_total,
                        quality_value,
                        encoder,
                        phase="encoding",
                        phase_label=f"Encoding quality sample {index}/{len(quality_windows)}",
                        phase_done=index,
                        phase_total=len(quality_windows),
                    )
                except (OSError, RuntimeError, ValueError, AnalysisCanceled):
                    output_path.unlink(missing_ok=True)
                    for _, cleanup_path in encoded_windows + quality_encoded_windows:
                        cleanup_path.unlink(missing_ok=True)
                    raise

        vmaf_limit = len(quality_encoded_windows) if vmaf_window_count is None else min(
            vmaf_window_count,
            len(quality_encoded_windows),
        )
        for index, (window, output_path) in enumerate(quality_encoded_windows[:vmaf_limit], start=1):
            emit_candidate_progress(
                progress_callback,
                item,
                candidate_index,
                candidate_total,
                quality_value,
                encoder,
                phase="vmaf",
                phase_label=f"Measuring VMAF {index}/{vmaf_limit}",
                phase_done=index - 1,
                phase_total=vmaf_limit,
            )
            vmaf_score = measure_vmaf(
                item,
                window,
                output_path,
                subsample=vmaf_subsample,
                should_cancel=should_cancel,
            )
            if vmaf_score is not None:
                vmaf_scores.append(vmaf_score)
            emit_candidate_progress(
                progress_callback,
                item,
                candidate_index,
                candidate_total,
                quality_value,
                encoder,
                phase="vmaf",
                phase_label=f"Measuring VMAF {index}/{vmaf_limit}",
                phase_done=index,
                phase_total=vmaf_limit,
            )
        if quality_encoded_windows is not encoded_windows:
            for _, output_path in quality_encoded_windows:
                output_path.unlink(missing_ok=True)

    for _, output_path in encoded_windows:
        output_path.unlink(missing_ok=True)

    return AnalysisCandidate(
        quality_value=quality_value,
        encoder=encoder,
        estimated_output_size_bytes=max(0, estimated_output_size),
        estimated_savings_bytes=estimated_savings,
        estimated_savings_ratio=estimated_savings_ratio,
        sample_output_size_bytes=sample_output_size,
        sample_duration_seconds=sample_duration,
        vmaf_score=(sum(vmaf_scores) / len(vmaf_scores)) if vmaf_scores else None,
        vmaf_min_score=min(vmaf_scores) if vmaf_scores else None,
        sample_vmaf_scores=vmaf_scores,
        source_sample_size_bytes=source_sample_size_bytes,
        source_sample_bitrate_ratio=source_sample_bitrate_ratio,
    )


def _analyze_candidate_with_encoder(
    item: ScanItem,
    *,
    windows: list[SampleWindow],
    quality_value: int,
    encoder: str,
    analysis_dir: Path,
    sample_encoder,
    source_sample_size_bytes: int | None = None,
) -> AnalysisCandidate:
    sample_output_size = 0
    sample_duration = 0.0
    vmaf_scores: list[float] = []
    observed_source_sample_size = source_sample_size_bytes
    for index, window in enumerate(windows, start=1):
        output_path = analysis_dir / f"{Path(item.path).stem}-cq{quality_value}-{index}.mkv"
        try:
            result = sample_encoder(item, window, quality_value, output_path, encoder)
            sample_output_size += result.output_size_bytes
            sample_duration += result.duration_seconds
            if result.source_sample_size_bytes is not None:
                observed_source_sample_size = (observed_source_sample_size or 0) + result.source_sample_size_bytes
            if result.vmaf_scores:
                vmaf_scores.extend(float(score) for score in result.vmaf_scores)
            elif result.vmaf_score is not None:
                vmaf_scores.append(result.vmaf_score)
        finally:
            output_path.unlink(missing_ok=True)
    if sample_duration <= 0:
        raise ValueError("Sample duration was zero")
    estimated_output_size, source_sample_bitrate_ratio = estimate_output_size_from_samples(
        item,
        sample_output_size_bytes=sample_output_size,
        sample_duration_seconds=sample_duration,
        source_sample_size_bytes=observed_source_sample_size,
    )
    estimated_savings = item.size_bytes - estimated_output_size
    estimated_savings_ratio = estimated_savings / item.size_bytes if item.size_bytes else 0.0
    return AnalysisCandidate(
        quality_value=quality_value,
        encoder=encoder,
        estimated_output_size_bytes=max(0, estimated_output_size),
        estimated_savings_bytes=estimated_savings,
        estimated_savings_ratio=estimated_savings_ratio,
        sample_output_size_bytes=sample_output_size,
        sample_duration_seconds=sample_duration,
        vmaf_score=(sum(vmaf_scores) / len(vmaf_scores)) if vmaf_scores else None,
        vmaf_min_score=min(vmaf_scores) if vmaf_scores else None,
        sample_vmaf_scores=vmaf_scores,
        source_sample_size_bytes=observed_source_sample_size,
        source_sample_bitrate_ratio=source_sample_bitrate_ratio,
    )


def emit_candidate_progress(
    progress_callback,
    item: ScanItem,
    candidate_index: int | None,
    candidate_total: int | None,
    quality_value: int,
    encoder: str,
    *,
    phase: str,
    phase_label: str,
    phase_done: int,
    phase_total: int,
) -> None:
    if not progress_callback:
        return
    progress_callback(
        {
            "type": "candidate_progress",
            "source_path": item.path,
            "candidate_index": candidate_index,
            "candidate_total": candidate_total,
            "quality_value": quality_value,
            "encoder": encoder,
            "phase": phase,
            "phase_label": phase_label,
            "phase_done": phase_done,
            "phase_total": phase_total,
        }
    )


def adaptive_av1_candidates(
    item: ScanItem,
    *,
    quality_windows: list[SampleWindow],
    size_windows: list[SampleWindow],
    preset: str,
    analysis_dir: Path,
    sample_encoder,
    progress_callback=None,
    should_cancel=None,
) -> list[AnalysisCandidate]:
    anchor = adaptive_av1_anchor_for_height(item.height)
    candidates: list[AnalysisCandidate] = []
    by_cq: dict[int, AnalysisCandidate] = {}
    screened_by_cq: dict[int, AnalysisCandidate] = {}
    source_sample_size_bytes = (
        None
        if sample_encoder is not None
        else source_video_sample_size_bytes(item, size_windows, should_cancel=should_cancel)
    )
    screening_windows = quality_windows[: max(1, AV1_SCREENING_WINDOW_COUNT)]

    def probe(quality_value: int) -> AnalysisCandidate:
        check_analysis_cancelled(should_cancel)
        quality_value = clamp_cq(quality_value)
        if quality_value in by_cq:
            return by_cq[quality_value]
        candidate_index = len(candidates) + 1
        if progress_callback:
            progress_callback(
                {
                    "type": "candidate_start",
                    "source_path": item.path,
                    "candidate_index": candidate_index,
                    "candidate_total": AV1_TOTAL_MAX_PROBES,
                    "quality_value": quality_value,
                    "encoder": ENCODER_AV1_NVENC,
                }
            )
        candidate = analyze_candidate(
            item,
            windows=size_windows,
            quality_windows=quality_windows,
            quality_value=quality_value,
            encoder=ENCODER_AV1_NVENC,
            analysis_dir=analysis_dir,
            sample_encoder=sample_encoder,
            vmaf_window_count=None,
            vmaf_subsample=VMAF_FULL_SUBSAMPLE,
            force_vmaf=True,
            progress_callback=progress_callback,
            candidate_index=candidate_index,
            candidate_total=AV1_TOTAL_MAX_PROBES,
            source_sample_size_bytes=source_sample_size_bytes,
            should_cancel=should_cancel,
        )
        candidates.append(candidate)
        by_cq[quality_value] = candidate
        if progress_callback:
            progress_callback(
                {
                    "type": "candidate_complete",
                    "source_path": item.path,
                    "candidate_index": candidate_index,
                    "candidate_total": AV1_TOTAL_MAX_PROBES,
                    "quality_value": quality_value,
                    "encoder": candidate.encoder,
                    "vmaf_score": candidate.vmaf_score,
                    "vmaf_min_score": candidate.vmaf_min_score,
                    "estimated_savings_ratio": candidate.estimated_savings_ratio,
                }
            )
        return candidate

    def screen(quality_value: int) -> AnalysisCandidate:
        check_analysis_cancelled(should_cancel)
        quality_value = clamp_cq(quality_value)
        if quality_value in screened_by_cq:
            return screened_by_cq[quality_value]
        candidate = analyze_candidate(
            item,
            windows=screening_windows,
            quality_windows=screening_windows,
            quality_value=quality_value,
            encoder=ENCODER_AV1_NVENC,
            analysis_dir=analysis_dir,
            sample_encoder=sample_encoder,
            vmaf_window_count=None,
            vmaf_subsample=VMAF_SCREENING_SUBSAMPLE,
            force_vmaf=True,
            source_sample_size_bytes=None,
            should_cancel=should_cancel,
        )
        screened_by_cq[quality_value] = candidate
        return candidate

    anchor_candidate = screen(anchor)
    anchor_score = primary_vmaf_for_candidate(anchor_candidate)
    if anchor_score is not None and not score_target_is_covered(
        [anchor_candidate],
        OPERATOR_VMAF_CALIBRATION_TARGET,
    ):
        calibration_cq = fallback_cq_for_target(
            anchor,
            anchor_score,
            OPERATOR_VMAF_CALIBRATION_TARGET,
        )
    else:
        calibration_direction = 1 if anchor_score is not None else -1
        calibration_cq = clamp_cq(
            anchor + calibration_direction * AV1_ADAPTIVE_BOUND_WIDTH
        )
    next_cq = nearest_unprobed_cq(calibration_cq, set(screened_by_cq))
    if next_cq is not None:
        screen(next_cq)

    if (
        len(screened_by_cq) < AV1_SCREENING_MAX_PROBES
        and not score_target_is_covered(
            screened_by_cq.values(),
            OPERATOR_VMAF_EDGE_TARGET,
        )
    ):
        estimated = estimate_cq_for_target_vmaf(
            list(screened_by_cq.values()),
            OPERATOR_VMAF_EDGE_TARGET,
        )
        if estimated is None:
            estimated = fallback_cq_for_target(
                anchor,
                anchor_score,
                OPERATOR_VMAF_EDGE_TARGET,
            )
        next_cq = nearest_unprobed_cq(estimated, set(screened_by_cq))
        if next_cq is not None:
            screen(next_cq)

    screening_vmaf_per_cq = observed_vmaf_per_cq(screened_by_cq.values())

    # Screening is only a cheap guess for the first full-quality point. Once a
    # candidate has been measured across every quality window, keep the two
    # measurement scales separate: mixing optimistic screening scores with full
    # scores can send the remaining curve toward worse quality.
    initial_cq = estimate_cq_for_target_vmaf(
        list(screened_by_cq.values()),
        OPERATOR_VMAF_CALIBRATION_TARGET,
    )
    if initial_cq is None:
        initial_cq = fallback_cq_for_target(
            anchor,
            anchor_score,
            OPERATOR_VMAF_CALIBRATION_TARGET,
        )
    next_cq = nearest_unprobed_cq(initial_cq, set(by_cq))
    if next_cq is not None:
        probe(next_cq)

    # Give the 94-point anchor one correction when the cheap calibration and
    # full four-window measurement disagree. The remaining targets then descend
    # from full measurements only.
    if (
        len(by_cq) < AV1_TOTAL_MAX_PROBES
        and not score_target_is_covered(
            by_cq.values(),
            OPERATOR_VMAF_CALIBRATION_TARGET,
        )
    ):
        estimated = estimate_cq_for_target_vmaf(
            list(by_cq.values()),
            OPERATOR_VMAF_CALIBRATION_TARGET,
            vmaf_per_cq=screening_vmaf_per_cq,
        )
        if estimated is not None:
            next_cq = nearest_unprobed_cq(estimated, set(by_cq))
            if next_cq is not None:
                probe(next_cq)

    for target_score in OPERATOR_VMAF_CURVE_TARGETS[1:]:
        if len(by_cq) >= AV1_TOTAL_MAX_PROBES:
            break
        if score_target_is_covered(by_cq.values(), target_score):
            continue
        estimated = estimate_cq_for_target_vmaf(
            list(by_cq.values()),
            target_score,
            vmaf_per_cq=screening_vmaf_per_cq,
        )
        if estimated is None:
            estimated = fallback_cq_for_target(
                anchor,
                anchor_score,
                target_score,
            )
        next_cq = nearest_unprobed_cq(estimated, set(by_cq))
        if next_cq is None:
            continue
        probe(next_cq)

    # If high-quality targets proved larger than the source, spend any remaining
    # slot inside the useful curve instead of returning two widely separated
    # choices. Never fill a one-CQ neighbor; those are not meaningfully distinct.
    if len(by_cq) < AV1_TOTAL_MAX_PROBES:
        gap_cq = useful_curve_gap_cq(by_cq.values())
        if gap_cq is not None and gap_cq not in by_cq:
            probe(gap_cq)

    return candidates


def score_target_is_covered(
    candidates,
    target_score: float,
    *,
    tolerance: float = OPERATOR_VMAF_TARGET_TOLERANCE,
) -> bool:
    return any(
        score is not None and abs(score - target_score) <= tolerance
        for score in (
            primary_vmaf_for_candidate(candidate)
            for candidate in candidates
        )
    )


def fallback_cq_for_target(
    anchor_cq: int,
    anchor_score: float | None,
    target_score: float,
) -> int:
    score = anchor_score if anchor_score is not None else 90.0
    return clamp_cq(round(anchor_cq - (target_score - score) / 0.8))


def nearest_unprobed_cq(
    estimated_cq: int,
    probed_cqs: set[int],
) -> int | None:
    available = [
        quality_value
        for quality_value in range(AV1_ADAPTIVE_MIN_CQ, AV1_ADAPTIVE_MAX_CQ + 1)
        if quality_value not in probed_cqs
    ]
    if not available:
        return None
    return min(
        available,
        key=lambda quality_value: (
            abs(quality_value - estimated_cq),
            quality_value,
        ),
    )


def estimate_cq_for_target_vmaf(
    scored: list[AnalysisCandidate],
    target_low_vmaf: float,
    *,
    vmaf_per_cq: float = 0.65,
) -> int | None:
    """Estimate CQ for a target low VMAF (higher CQ → lower VMAF)."""
    points = [
        (candidate.quality_value, float(primary_vmaf_for_candidate(candidate) or 0.0))
        for candidate in scored
        if primary_vmaf_for_candidate(candidate) is not None
    ]
    if not points:
        return None
    if len(points) == 1:
        cq, score = points[0]
        return clamp_cq(round(cq - (target_low_vmaf - score) / vmaf_per_cq))

    points.sort(key=lambda row: row[1])  # ascending VMAF
    if target_low_vmaf <= points[0][1]:
        (cq0, score0), (cq1, score1) = points[0], points[1]
        if score1 == score0:
            return clamp_cq(cq0 + 2)
        estimated = cq0 + (target_low_vmaf - score0) * (cq1 - cq0) / (score1 - score0)
        return clamp_cq(round(estimated))
    if target_low_vmaf >= points[-1][1]:
        # Extrapolate toward higher quality (lower CQ). Prefer observed slope when
        # it is shallower than the prior (harder content).
        (cq0, score0), (cq1, score1) = points[-2], points[-1]
        if score1 == score0:
            return clamp_cq(cq1 - 3)
        observed = abs(score1 - score0) / max(1, abs(cq1 - cq0))
        gain = min(vmaf_per_cq, max(0.35, observed))
        estimated = cq1 - (target_low_vmaf - score1) / gain
        return clamp_cq(round(estimated))

    for index in range(len(points) - 1):
        cq0, score0 = points[index]
        cq1, score1 = points[index + 1]
        if score0 <= target_low_vmaf <= score1:
            if score1 == score0:
                return clamp_cq(cq0)
            estimated = cq0 + (target_low_vmaf - score0) * (cq1 - cq0) / (score1 - score0)
            return clamp_cq(round(estimated))
    return None


def observed_vmaf_per_cq(
    candidates,
    *,
    fallback: float = 0.65,
) -> float:
    """Use screening for local slope only, never as full-score coordinates."""
    points = sorted(
        [
            (candidate.quality_value, float(primary_vmaf_for_candidate(candidate) or 0.0))
            for candidate in candidates
            if primary_vmaf_for_candidate(candidate) is not None
        ]
    )
    slopes = [
        (left_score - right_score) / (right_cq - left_cq)
        for (left_cq, left_score), (right_cq, right_score) in zip(points, points[1:])
        if right_cq > left_cq and left_score > right_score
    ]
    if not slopes:
        return fallback
    slopes.sort()
    midpoint = len(slopes) // 2
    median = (
        slopes[midpoint]
        if len(slopes) % 2
        else (slopes[midpoint - 1] + slopes[midpoint]) / 2
    )
    return max(0.35, min(1.5, median))


def useful_curve_gap_cq(candidates) -> int | None:
    visible = sorted(
        [
            candidate
            for candidate in candidates
            if candidate.estimated_savings_ratio > 0
            and primary_vmaf_for_candidate(candidate) is not None
            and float(primary_vmaf_for_candidate(candidate) or 0.0) >= TARGET_VMAF_MIN
        ],
        key=lambda candidate: candidate.quality_value,
    )
    if len(visible) < 2 or len(visible) >= len(OPERATOR_VMAF_CURVE_TARGETS):
        return None
    left, right = max(
        zip(visible, visible[1:]),
        key=lambda pair: pair[1].quality_value - pair[0].quality_value,
    )
    gap = right.quality_value - left.quality_value
    if gap < 4:
        return None
    return clamp_cq(round((left.quality_value + right.quality_value) / 2))


def adaptive_av1_anchor_for_height(height: int | None) -> int:
    effective_height = height or 1080
    if effective_height >= 2160:
        return AV1_ANALYSIS_ANCHOR_BY_HEIGHT["uhd"]
    if effective_height <= 720:
        return AV1_ANALYSIS_ANCHOR_BY_HEIGHT["low"]
    return AV1_ANALYSIS_ANCHOR_BY_HEIGHT["hd"]


def clamp_cq(quality_value: int) -> int:
    return max(AV1_ADAPTIVE_MIN_CQ, min(AV1_ADAPTIVE_MAX_CQ, int(quality_value)))


def primary_vmaf_for_candidate(candidate: AnalysisCandidate) -> float | None:
    """Average low-tail score across selected windows: the primary decision signal."""
    if candidate.vmaf_score is not None:
        return candidate.vmaf_score
    return candidate.vmaf_min_score


def worst_window_vmaf_for_candidate(candidate: AnalysisCandidate) -> float | None:
    """Worst selected-window low-tail score: advisory only."""
    if candidate.vmaf_min_score is not None:
        return candidate.vmaf_min_score
    return candidate.vmaf_score


def sample_windows(duration_seconds: float) -> list[SampleWindow]:
    duration = max(0.0, float(duration_seconds))
    sample_duration = min(DEFAULT_SAMPLE_SECONDS, max(1.0, duration))
    if duration <= sample_duration:
        return [SampleWindow(0.0, max(1.0, duration))]

    max_start = max(0.0, duration - sample_duration)
    starts = [min(max_start, max(0.0, duration * position)) for position in SAMPLE_POSITIONS]
    return [
        SampleWindow(round(start, 3), round(min(sample_duration, duration - start), 3))
        for start in starts
    ]


def broad_sample_windows(
    duration_seconds: float | None,
    *,
    count: int = BROAD_SAMPLE_WINDOW_COUNT,
) -> list[SampleWindow]:
    duration = max(0.0, float(duration_seconds or 0.0))
    if duration <= 0 or count <= 0:
        return []
    sample_duration = min(DEFAULT_SAMPLE_SECONDS, max(1.0, duration))
    if duration <= sample_duration:
        return [SampleWindow(0.0, max(1.0, duration))]

    max_start = max(0.0, duration - sample_duration)
    selected: list[SampleWindow] = []
    seen: set[tuple[float, float]] = set()
    for index in range(count):
        position = (index + 1) / (count + 1)
        start = min(max_start, max(0.0, duration * position))
        window = SampleWindow(
            round(start, 3),
            round(min(sample_duration, duration - start), 3),
        )
        key = (window.start_seconds, window.duration_seconds)
        if key in seen:
            continue
        selected.append(window)
        seen.add(key)
    return selected


def analysis_sample_windows(
    item: ScanItem,
    *,
    analysis_dir: Path,
    enable_source_scout: bool = True,
    should_cancel=None,
) -> list[SampleWindow]:
    check_analysis_cancelled(should_cancel)
    if not item.duration_seconds or item.duration_seconds <= 0:
        return []
    if not enable_source_scout:
        return sample_windows(item.duration_seconds)
    if float(item.duration_seconds) <= DEFAULT_SAMPLE_SECONDS:
        return [SampleWindow(0.0, max(1.0, float(item.duration_seconds)))]
    with analysis_scout_slot(), timed_analysis_phase("scout"):
        scout_windows = source_complexity_sample_windows(
            item,
            analysis_dir=analysis_dir,
            count=SOURCE_SCOUT_SAMPLE_WINDOW_COUNT,
            should_cancel=should_cancel,
        )
    if not scout_windows:
        raise RuntimeError("Source scout produced no analysis windows")
    return scout_windows


def sample_window_lists_match(
    left: list[SampleWindow],
    right: list[SampleWindow],
) -> bool:
    return left == right


def sample_windows_overlap(left: SampleWindow, right: SampleWindow) -> bool:
    left_end = left.start_seconds + left.duration_seconds
    right_end = right.start_seconds + right.duration_seconds
    return left.start_seconds < right_end and right.start_seconds < left_end


def source_complexity_sample_windows(
    item: ScanItem,
    *,
    analysis_dir: Path,
    count: int,
    should_cancel=None,
) -> list[SampleWindow]:
    check_analysis_cancelled(should_cancel)
    if not item.duration_seconds or count <= 0:
        return []
    scout_windows = source_complexity_scout_windows(
        item,
        analysis_dir=analysis_dir,
        should_cancel=should_cancel,
    )
    selected = select_source_complexity_windows(
        scout_windows,
        count=count,
    )
    return [
        SampleWindow(round(window.start_seconds, 3), round(window.duration_seconds, 3))
        for window in selected
    ]


def source_complexity_scout_windows(
    item: ScanItem,
    *,
    analysis_dir: Path,
    should_cancel=None,
) -> list[SourceScoutWindow]:
    check_analysis_cancelled(should_cancel)
    duration = float(item.duration_seconds or 0.0)
    sample_duration = min(DEFAULT_SAMPLE_SECONDS, max(1.0, duration))
    if duration <= sample_duration:
        return []
    packet_windows = source_packet_bitrate_windows(
        item,
        sample_duration,
        should_cancel=should_cancel,
    )
    if not packet_windows:
        raise RuntimeError("Source scout failed: ffprobe produced no packet windows")
    motion_samples, scene_samples, luma_samples = source_motion_scene_samples(
        item,
        analysis_dir,
        should_cancel=should_cancel,
    )
    if not motion_samples:
        raise RuntimeError("Source scout failed: ffmpeg produced no motion samples")
    starts = sorted(packet_windows)
    motion_values = rolling_average_by_window(motion_samples, starts, sample_duration)
    scene_values = rolling_average_by_window(scene_samples, starts, sample_duration)
    luma_values = rolling_average_by_window(luma_samples, starts, sample_duration)
    cut_values = rolling_count_by_window(
        scene_samples,
        starts,
        sample_duration,
        threshold=SOURCE_SCOUT_SCENE_CUT_THRESHOLD,
    )
    bitrate_ranks = percentile_ranks(packet_windows)
    motion_ranks = percentile_ranks(motion_values)
    scene_ranks = percentile_ranks(scene_values)
    cut_ranks = percentile_ranks(cut_values)

    windows: list[SourceScoutWindow] = []
    for start in starts:
        combined = (
            0.30 * bitrate_ranks.get(start, 0.0)
            + 0.30 * motion_ranks.get(start, 0.0)
            + 0.25 * scene_ranks.get(start, 0.0)
            + 0.15 * cut_ranks.get(start, 0.0)
        )
        windows.append(
            SourceScoutWindow(
                start_seconds=start,
                duration_seconds=sample_duration,
                bitrate_mbps=packet_windows.get(start, 0.0),
                motion_score=motion_values.get(start, 0.0),
                scene_score=scene_values.get(start, 0.0),
                scene_cut_count=cut_values.get(start, 0.0),
                luma_avg=luma_values.get(start, 0.0),
                combined_score=combined,
            )
        )
    return windows


def select_source_complexity_windows(
    scout_windows: list[SourceScoutWindow],
    *,
    count: int,
) -> list[SourceScoutWindow]:
    if count <= 0:
        return []
    selected: list[SourceScoutWindow] = []
    ranked = sorted(scout_windows, key=lambda row: row.combined_score, reverse=True)
    complexity_target = max(0, count - 1) if count > 1 else count

    for window in ranked:
        if add_non_overlapping_source_window(selected, window):
            if len(selected) >= complexity_target:
                break

    dark_window = select_dark_source_window(scout_windows, selected)
    if dark_window is not None and len(selected) < count:
        selected.append(dark_window)

    for window in ranked:
        if len(selected) >= count:
            break
        add_non_overlapping_source_window(selected, window)

    return selected[:count]


def add_non_overlapping_source_window(
    selected: list[SourceScoutWindow],
    window: SourceScoutWindow,
) -> bool:
    sample_window = SampleWindow(window.start_seconds, window.duration_seconds)
    if any(
        sample_windows_overlap(
            sample_window,
            SampleWindow(existing.start_seconds, existing.duration_seconds),
        )
        for existing in selected
    ):
        return False
    if window in selected:
        return False
    selected.append(window)
    return True


def select_dark_source_window(
    scout_windows: list[SourceScoutWindow],
    selected: list[SourceScoutWindow],
) -> SourceScoutWindow | None:
    if not scout_windows:
        return None
    motion_floor = percentile_low(
        [window.motion_score for window in scout_windows],
        0.10,
    )
    candidates: list[SourceScoutWindow] = []
    for window in scout_windows:
        sample_window = SampleWindow(window.start_seconds, window.duration_seconds)
        if any(
            sample_windows_overlap(
                sample_window,
                SampleWindow(existing.start_seconds, existing.duration_seconds),
            )
            for existing in selected
        ):
            continue
        if window.motion_score <= motion_floor:
            continue
        candidates.append(window)
    if not candidates:
        return None
    return min(
        candidates,
        key=lambda window: (
            window.luma_avg,
            -window.motion_score,
            -window.combined_score,
        ),
    )


def source_packet_bitrate_windows(
    item: ScanItem,
    sample_duration: float,
    *,
    ffprobe_bin: str = "ffprobe",
    should_cancel=None,
) -> dict[float, float]:
    try:
        completed = run_analysis_subprocess(
            [
                ffprobe_bin,
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "packet=pts_time,dts_time,size",
                "-of",
                "csv=p=0",
                item.path,
            ],
            check=False,
            capture_output=True,
            text=True,
            should_cancel=should_cancel,
            timeout=900,
        )
    except OSError as exc:
        raise RuntimeError(f"Source scout failed: ffprobe could not start: {exc}") from exc
    if completed.returncode != 0:
        raise RuntimeError(
            f"Source scout failed: ffprobe {subprocess_failure_detail(completed)}"
        )
    packets: list[tuple[float, int]] = []
    for line in completed.stdout.splitlines():
        packet = parse_ffprobe_packet_csv(line)
        if packet is None:
            continue
        packets.append(packet)
    if not packets:
        raise RuntimeError("Source scout failed: ffprobe returned no parseable video packets")
    packets.sort()
    packet_times = [time for time, _ in packets]
    prefix = [0]
    for _, size in packets:
        prefix.append(prefix[-1] + size)
    import bisect

    duration = float(item.duration_seconds or 0.0)
    start_min, start_max = scout_start_bounds(duration, sample_duration)
    windows: dict[float, float] = {}
    start = start_min
    while start <= start_max:
        end = start + sample_duration
        left = bisect.bisect_left(packet_times, start)
        right = bisect.bisect_left(packet_times, end)
        bytes_in_window = prefix[right] - prefix[left]
        windows[round(start, 3)] = (bytes_in_window * 8) / sample_duration / 1_000_000
        start += SOURCE_SCOUT_STEP_SECONDS
    return windows


def parse_ffprobe_packet_csv(line: str) -> tuple[float, int] | None:
    parts = [part.strip() for part in line.strip().split(",") if part.strip()]
    if len(parts) < 2:
        return None
    numeric_values: list[float] = []
    for part in parts[:-1]:
        try:
            numeric_values.append(float(part))
        except ValueError:
            continue
    if not numeric_values:
        return None
    try:
        size = int(parts[-1])
    except ValueError:
        return None
    return numeric_values[0], size


def scout_start_bounds(duration: float, sample_duration: float) -> tuple[float, float]:
    max_start = max(0.0, duration - sample_duration)
    if duration <= (2 * SOURCE_SCOUT_EDGE_EXCLUSION_SECONDS + sample_duration):
        return 0.0, max_start
    return (
        min(max_start, SOURCE_SCOUT_EDGE_EXCLUSION_SECONDS),
        max(0.0, max_start - SOURCE_SCOUT_EDGE_EXCLUSION_SECONDS),
    )


def source_motion_scene_samples(
    item: ScanItem,
    analysis_dir: Path,
    *,
    ffmpeg_bin: str = "ffmpeg",
    should_cancel=None,
) -> tuple[list[tuple[float, float]], list[tuple[float, float]], list[tuple[float, float]]]:
    motion_log = analysis_dir / f"source-motion-{uuid4().hex[:12]}.log"
    scene_log = analysis_dir / f"source-scene-{uuid4().hex[:12]}.log"
    luma_log = analysis_dir / f"source-luma-{uuid4().hex[:12]}.log"
    command = [
        ffmpeg_bin,
        "-hide_banner",
        "-v",
        "error",
        "-nostdin",
        "-i",
        item.path,
        "-filter_complex",
        (
            f"[0:v]fps={SOURCE_SCOUT_FPS},scale={SOURCE_SCOUT_WIDTH}:-2,split=3[m][s][l];"
            f"[m]vmafmotion=stats_file={quote_filter_path(motion_log)}[mout];"
            f"[s]scdet=t=1,metadata=print:file={quote_filter_path(scene_log)}[sout];"
            f"[l]signalstats,metadata=print:file={quote_filter_path(luma_log)}[lout]"
        ),
        "-map",
        "[mout]",
        "-map",
        "[sout]",
        "-map",
        "[lout]",
        "-an",
        "-f",
        "null",
        "-",
    ]
    try:
        completed = run_analysis_subprocess(
            command,
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            should_cancel=should_cancel,
            timeout=900,
        )
        if completed.returncode != 0:
            raise RuntimeError(
                f"Source scout failed: ffmpeg {subprocess_failure_detail(completed)}"
            )
        return parse_vmafmotion_log(motion_log), parse_scdet_log(scene_log), parse_signalstats_log(luma_log)
    except OSError as exc:
        raise RuntimeError(f"Source scout failed: ffmpeg could not start: {exc}") from exc
    finally:
        motion_log.unlink(missing_ok=True)
        scene_log.unlink(missing_ok=True)
        luma_log.unlink(missing_ok=True)


def parse_vmafmotion_log(path: Path) -> list[tuple[float, float]]:
    samples: list[tuple[float, float]] = []
    if not path.exists():
        return samples
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        parts = line.strip().split()
        if len(parts) < 2 or not parts[0].startswith("n:") or not parts[1].startswith("motion:"):
            continue
        try:
            frame_number = int(parts[0].split(":", 1)[1])
            motion = float(parts[1].split(":", 1)[1])
        except ValueError:
            continue
        samples.append(((frame_number - 1) / SOURCE_SCOUT_FPS, motion))
    return samples


def parse_scdet_log(path: Path) -> list[tuple[float, float]]:
    samples: list[tuple[float, float]] = []
    if not path.exists():
        return samples
    current_time: float | None = None
    current_score: float | None = None
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        raw = line.strip()
        if raw.startswith("frame:"):
            if current_time is not None and current_score is not None:
                samples.append((current_time, current_score))
            current_time = None
            current_score = None
            marker = "pts_time:"
            if marker in raw:
                try:
                    current_time = float(raw.split(marker, 1)[1].split()[0])
                except ValueError:
                    current_time = None
        elif raw.startswith("lavfi.scd.score="):
            try:
                current_score = float(raw.split("=", 1)[1])
            except ValueError:
                current_score = None
    if current_time is not None and current_score is not None:
        samples.append((current_time, current_score))
    return samples


def parse_signalstats_log(path: Path) -> list[tuple[float, float]]:
    samples: list[tuple[float, float]] = []
    if not path.exists():
        return samples
    current_time: float | None = None
    current_luma: float | None = None
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        raw = line.strip()
        if raw.startswith("frame:"):
            if current_time is not None and current_luma is not None:
                samples.append((current_time, current_luma))
            current_time = None
            current_luma = None
            marker = "pts_time:"
            if marker in raw:
                try:
                    current_time = float(raw.split(marker, 1)[1].split()[0])
                except ValueError:
                    current_time = None
        elif raw.startswith("lavfi.signalstats.YAVG="):
            try:
                current_luma = float(raw.split("=", 1)[1])
            except ValueError:
                current_luma = None
    if current_time is not None and current_luma is not None:
        samples.append((current_time, current_luma))
    return samples


def rolling_average_by_window(
    samples: list[tuple[float, float]],
    starts: list[float],
    sample_duration: float,
) -> dict[float, float]:
    if not samples:
        return {start: 0.0 for start in starts}
    samples = sorted(samples)
    times = [time for time, _ in samples]
    prefix = [0.0]
    for _, value in samples:
        prefix.append(prefix[-1] + value)
    import bisect

    values: dict[float, float] = {}
    for start in starts:
        left = bisect.bisect_left(times, start)
        right = bisect.bisect_left(times, start + sample_duration)
        values[start] = (prefix[right] - prefix[left]) / (right - left) if right > left else 0.0
    return values


def rolling_count_by_window(
    samples: list[tuple[float, float]],
    starts: list[float],
    sample_duration: float,
    *,
    threshold: float,
) -> dict[float, float]:
    if not samples:
        return {start: 0.0 for start in starts}
    samples = sorted(samples)
    times = [time for time, _ in samples]
    prefix = [0.0]
    for _, value in samples:
        prefix.append(prefix[-1] + (1.0 if value >= threshold else 0.0))
    import bisect

    values: dict[float, float] = {}
    for start in starts:
        left = bisect.bisect_left(times, start)
        right = bisect.bisect_left(times, start + sample_duration)
        values[start] = prefix[right] - prefix[left]
    return values


def percentile_ranks(values: dict[float, float]) -> dict[float, float]:
    if not values:
        return {}
    ranked = sorted((value, key) for key, value in values.items())
    denominator = max(1, len(ranked) - 1)
    ranks: dict[float, float] = {}
    for rank, (_, key) in enumerate(ranked):
        ranks[key] = rank / denominator
    return ranks


def estimate_output_size_from_samples(
    item: ScanItem,
    *,
    sample_output_size_bytes: int,
    sample_duration_seconds: float,
    source_sample_size_bytes: int | None = None,
) -> tuple[int, float | None]:
    if sample_duration_seconds <= 0:
        raise ValueError("Sample duration was zero")

    video_output_estimate = (
        sample_output_size_bytes / sample_duration_seconds
    ) * float(item.duration_seconds or 0)
    source_ratio = source_sample_bitrate_ratio(
        item,
        source_sample_size_bytes=source_sample_size_bytes,
        sample_duration_seconds=sample_duration_seconds,
    )
    if source_ratio is not None and 0 < source_ratio < 1.0:
        video_output_estimate *= 1.0 / source_ratio

    return (
        max(0, round(video_output_estimate + estimated_copied_payload_bytes(item))),
        source_ratio,
    )


def estimated_copied_payload_bytes(item: ScanItem) -> int:
    if not item.bit_rate or item.bit_rate <= 0 or not item.duration_seconds:
        return 0
    source_video_size = round((item.bit_rate / 8) * item.duration_seconds)
    return max(0, item.size_bytes - source_video_size)


def source_sample_bitrate_ratio(
    item: ScanItem,
    *,
    source_sample_size_bytes: int | None,
    sample_duration_seconds: float,
) -> float | None:
    if (
        source_sample_size_bytes is None
        or source_sample_size_bytes <= 0
        or sample_duration_seconds <= 0
        or not item.bit_rate
        or item.bit_rate <= 0
    ):
        return None
    sample_source_bitrate = (source_sample_size_bytes * 8) / sample_duration_seconds
    if sample_source_bitrate <= 0:
        return None
    return sample_source_bitrate / item.bit_rate


def source_video_sample_size_bytes(
    item: ScanItem,
    windows: list[SampleWindow],
    *,
    ffprobe_bin: str = "ffprobe",
    should_cancel=None,
) -> int | None:
    intervals = ",".join(
        f"{window.start_seconds:.3f}%+{window.duration_seconds:.3f}"
        for window in windows
        if window.duration_seconds > 0
    )
    if not intervals:
        return None
    try:
        completed = run_analysis_subprocess(
            [
                ffprobe_bin,
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-read_intervals",
                intervals,
                "-show_entries",
                "packet=size",
                "-of",
                "csv=p=0",
                item.path,
            ],
            check=False,
            capture_output=True,
            text=True,
            should_cancel=should_cancel,
            timeout=900,
        )
    except OSError:
        return None
    if completed.returncode != 0:
        return None
    total = 0
    for line in completed.stdout.splitlines():
        raw = line.strip()
        if not raw:
            continue
        try:
            total += int(raw.split(",", 1)[0])
        except ValueError:
            continue
    return total or None


def not_worth_reason(candidates: list[AnalysisCandidate], preset: str) -> str:
    del preset
    if not candidates:
        return "Analysis produced no candidates"
    best = max(candidates, key=lambda candidate: candidate.estimated_savings_ratio)
    if best.estimated_savings_ratio <= 0:
        return "Output would not be smaller than the original"
    if any(
        candidate.source_sample_bitrate_ratio is not None
        and candidate.source_sample_bitrate_ratio < SOURCE_SAMPLE_LIGHT_RATIO
        for candidate in candidates
    ):
        return "Sample windows were lighter than the full source; no safe savings recommendation"
    if not any(primary_vmaf_for_candidate(candidate) is not None for candidate in candidates):
        return "VMAF could not be measured for any space-saving candidate"
    scored = [
        float(primary_vmaf_for_candidate(candidate) or 0.0)
        for candidate in candidates
        if candidate.estimated_savings_ratio > 0
        and primary_vmaf_for_candidate(candidate) is not None
    ]
    if scored and max(scored) < TARGET_VMAF_MIN:
        return (
            f"Best space-saving option scored {max(scored):.1f} average VMAF, "
            f"below your {TARGET_VMAF_MIN:.0f} floor; skip transcode"
        )
    return "Analysis could not select a candidate"


def quality_target_band_for_preset(preset: str) -> tuple[float, float]:
    del preset
    return TARGET_VMAF_MIN, TARGET_VMAF_MAX


def viable_transcode_candidates(
    candidates: list[AnalysisCandidate],
) -> list[AnalysisCandidate]:
    """Tested candidates that save space and meet the quality floor."""
    return sorted(
        [
            candidate
            for candidate in candidates
            if candidate.estimated_savings_ratio > 0
            and primary_vmaf_for_candidate(candidate) is not None
            and float(primary_vmaf_for_candidate(candidate) or 0.0) >= TARGET_VMAF_MIN
        ],
        key=lambda candidate: candidate.quality_value,
        reverse=True,
    )


def target_savings_for_preset(preset: str) -> tuple[float, float]:
    # Kept in the persisted/API shape for backward compatibility. The analyzer
    # no longer has a savings target or preset-specific policy.
    del preset
    return 0.0, 1.0


def select_tradeoff_candidate(
    candidates: list[AnalysisCandidate],
    preset: str,
) -> AnalysisCandidate | None:
    safe_samples = [
        candidate
        for candidate in candidates
        if not (
            candidate.source_sample_bitrate_ratio is not None
            and candidate.source_sample_bitrate_ratio < SOURCE_SAMPLE_LIGHT_RATIO
        )
    ]
    space_saving = [
        candidate
        for candidate in safe_samples
        if candidate.estimated_savings_ratio > 0
    ]
    if not space_saving:
        return None

    with_vmaf = [
        candidate
        for candidate in space_saving
        if primary_vmaf_for_candidate(candidate) is not None
    ]
    if not with_vmaf:
        return None

    def primary(candidate: AnalysisCandidate) -> float:
        return primary_vmaf_for_candidate(candidate) or 0.0

    def worst(candidate: AnalysisCandidate) -> float:
        return worst_window_vmaf_for_candidate(candidate) or 0.0

    target_min, target_max = quality_target_band_for_preset(preset)
    viable = [
        candidate
        for candidate in with_vmaf
        if primary(candidate) >= target_min
    ]
    if not viable:
        return None

    # Prefer the smallest result whose primary score lands in the calibrated band.
    in_target_band = [
        candidate
        for candidate in viable
        if target_min <= primary(candidate) <= target_max
    ]
    if in_target_band:
        return max(
            in_target_band,
            key=lambda candidate: (
                candidate.quality_value,
                candidate.estimated_savings_ratio,
                primary(candidate),
                worst(candidate),
            ),
        )

    # If every nearby result is safer than requested, take the smallest one.
    above_target = [
        candidate for candidate in viable if primary(candidate) > target_max
    ]
    if above_target:
        return max(
            above_target,
            key=lambda candidate: (
                candidate.quality_value,
                candidate.estimated_savings_ratio,
                primary(candidate),
                worst(candidate),
            ),
        )

    return None


def selection_reason(candidate: AnalysisCandidate, preset: str) -> str:
    quality_score = primary_vmaf_for_candidate(candidate) or 0.0
    target_min, target_max = quality_target_band_for_preset(preset)
    if target_min <= quality_score <= target_max:
        return (
            f"Analysis complete; {encoder_label(candidate.encoder)} CQ {candidate.quality_value} "
            f"selected in suggested average VMAF range ({target_min:.0f}–{target_max:.0f})"
        )
    if quality_score > target_max:
        return (
            f"Analysis complete; {encoder_label(candidate.encoder)} CQ {candidate.quality_value} "
            f"selected above suggested range (average VMAF {quality_score:.1f})"
        )
    return (
        f"Analysis complete; {encoder_label(candidate.encoder)} CQ {candidate.quality_value} "
        f"is below the {target_min:.0f} average VMAF floor"
    )


def matching_history_attempt(
    item: ScanItem,
    quality_value: int,
    encoder: str,
    history_runs: list[RunRecord],
) -> JsonObject | None:
    for run in history_runs:
        for job in run.jobs:
            if job.status != "success":
                continue
            if job.source_path != item.path:
                continue
            job_quality = job.quality_value
            if job_quality is None:
                try:
                    job_quality = preset_for_job(
                        run.settings.get("preset", ""), item.height
                    ).quality_value
                except ValueError:
                    continue
            if job_quality != quality_value:
                continue
            stored_encoder = job.encoder or ENCODER_NVENC
            if stored_encoder != encoder:
                continue
            return {
                "run_id": run.id,
                "job_id": job.job_id,
                "created_at": run.created_at,
                "output_path": job.output_path,
                "output_size_bytes": job.output_size_bytes,
                "savings_ratio": job.savings_ratio,
                "quality_value": job_quality,
                "encoder": stored_encoder,
                "status": job.status,
            }
    return None


def encoder_label(encoder: str | None) -> str:
    if encoder == ENCODER_AV1_NVENC:
        return "AV1"
    if encoder == ENCODER_NVENC:
        return "HEVC"
    if encoder == ENCODER_LIBX265:
        return "x265"
    return "AV1"


def encode_sample_window(
    item: ScanItem,
    window: SampleWindow,
    quality_value: int,
    output_path: Path,
    encoder: str,
    *,
    should_cancel=None,
) -> int:
    errors: list[str] = []
    selected_encoder = resolve_encoder(encoder)
    check_analysis_cancelled(should_cancel)
    command = build_sample_ffmpeg_command(
        item,
        window=window,
        quality_value=quality_value,
        output_path=output_path,
        encoder=selected_encoder,
    )
    with analysis_nvenc_slot(), timed_analysis_phase("encode"):
        completed = run_analysis_subprocess(
            command,
            check=False,
            capture_output=True,
            text=True,
            should_cancel=should_cancel,
            timeout=900,
        )
    if completed.returncode == 0:
        return output_path.stat().st_size
    errors.append(completed.stderr.strip() or f"ffmpeg failed at CQ {quality_value}")
    output_path.unlink(missing_ok=True)
    message = errors[-1] if errors else f"ffmpeg failed at CQ {quality_value}"
    raise RuntimeError(message)


def encode_sample(
    item: ScanItem,
    window: SampleWindow,
    quality_value: int,
    output_path: Path,
    encoder: str,
) -> SampleEncodeResult:
    output_size = encode_sample_window(item, window, quality_value, output_path, encoder)
    vmaf_score = measure_vmaf(item, window, output_path)
    return SampleEncodeResult(
        output_size_bytes=output_size,
        duration_seconds=window.duration_seconds,
        vmaf_score=vmaf_score,
    )


def measure_vmaf(
    item: ScanItem,
    window: SampleWindow,
    output_path: Path,
    ffmpeg_bin: str = "ffmpeg",
    *,
    subsample: int = VMAF_FULL_SUBSAMPLE,
    should_cancel=None,
) -> float | None:
    log_path = output_path.with_suffix(".vmaf.json")
    model_version = vmaf_model_for_item(item)
    validate_vmaf_model(ffmpeg_bin, model_version)
    vmaf_options = [
        f"n_subsample={max(1, subsample)}",
        f"n_threads={current_vmaf_threads()}",
        f"model=version={model_version}",
        "log_fmt=json",
    ]
    vmaf_options.append(f"log_path={quote_filter_path(log_path)}")
    fps_filter = source_fps_filter(item.path)
    ref_filters = "setpts=PTS-STARTPTS"
    dist_filters = "setpts=PTS-STARTPTS"
    if fps_filter:
        ref_filters = f"{ref_filters},{fps_filter}"
        dist_filters = f"{dist_filters},{fps_filter}"
    command = [
        ffmpeg_bin,
        "-hide_banner",
        "-nostdin",
        "-ss",
        f"{window.start_seconds:.3f}",
        "-t",
        f"{window.duration_seconds:.3f}",
        "-i",
        item.path,
        "-i",
        str(output_path),
        "-lavfi",
        (
            f"[0:v]{ref_filters}[ref];"
            f"[1:v]{dist_filters}[dist];"
            f"[dist][ref]libvmaf={':'.join(vmaf_options)}"
        ),
        "-f",
        "null",
        "-",
    ]
    with timed_analysis_phase("vmaf"):
        completed = run_analysis_subprocess(
            command,
            check=False,
            capture_output=True,
            text=True,
            should_cancel=should_cancel,
            timeout=900,
        )
    if completed.returncode != 0 or not log_path.exists():
        log_path.unlink(missing_ok=True)
        if model_version in (VMAF_MODEL_NEG, VMAF_MODEL_4K_NEG):
            detail = completed.stderr.strip() or "ffmpeg produced no VMAF log"
            raise RuntimeError(f"VMAF failed with model {model_version}: {detail}")
        return None
    try:
        payload = json.loads(log_path.read_text(encoding="utf-8"))
        return extract_vmaf_score(payload)
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return None
    finally:
        log_path.unlink(missing_ok=True)


def vmaf_model_for_item(item: ScanItem) -> str:
    if item.height and item.height >= 2160:
        return VMAF_MODEL_4K_NEG
    return VMAF_MODEL_NEG


@lru_cache(maxsize=16)
def validate_vmaf_model(ffmpeg_bin: str, model_version: str) -> None:
    log_path = Path("/tmp") / f"media-transcode-gui-vmaf-{model_version}-{uuid4().hex[:12]}.json"
    log_path.unlink(missing_ok=True)
    try:
        completed = subprocess.run(
            [
                ffmpeg_bin,
                "-hide_banner",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "testsrc2=size=64x64:duration=0.2:rate=1",
                "-f",
                "lavfi",
                "-i",
                "testsrc2=size=64x64:duration=0.2:rate=1",
                "-lavfi",
                (
                    f"libvmaf=model=version={model_version}:n_threads=1:"
                    f"log_fmt=json:log_path={quote_filter_path(log_path)}"
                ),
                "-frames:v",
                "1",
                "-f",
                "null",
                "-",
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
        )
        if completed.returncode != 0 or not log_path.exists():
            detail = completed.stderr.strip() or "ffmpeg produced no VMAF log"
            raise RuntimeError(f"VMAF model {model_version} is not available: {detail}")
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"VMAF model {model_version} could not be validated: {exc}") from exc
    finally:
        log_path.unlink(missing_ok=True)


@lru_cache(maxsize=256)
def source_fps_filter(path: str) -> str:
    try:
        completed = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=avg_frame_rate,r_frame_rate",
                "-of",
                "json",
                path,
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
        )
        if completed.returncode != 0:
            return ""
        payload = json.loads(completed.stdout)
        streams = payload.get("streams")
        if not isinstance(streams, list) or not streams:
            return ""
        stream = streams[0] if isinstance(streams[0], dict) else {}
        rate = source_frame_rate(stream)
        if not valid_frame_rate(rate):
            return ""
        return f"fps={rate}"
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError, TypeError, ValueError):
        return ""


def source_frame_rate(stream: dict[str, object]) -> str:
    avg_rate = str(stream.get("avg_frame_rate") or "")
    nominal_rate = str(stream.get("r_frame_rate") or "")
    if valid_frame_rate(avg_rate) and valid_frame_rate(nominal_rate):
        avg_value = frame_rate_value(avg_rate)
        nominal_value = frame_rate_value(nominal_rate)
        if avg_value and nominal_value and abs(avg_value - nominal_value) / nominal_value < 0.001:
            return nominal_rate
        return avg_rate
    if valid_frame_rate(avg_rate):
        return avg_rate
    if valid_frame_rate(nominal_rate):
        return nominal_rate
    return ""


def frame_rate_value(rate: str) -> float | None:
    if "/" not in rate:
        return None
    numerator, denominator = rate.split("/", 1)
    try:
        denominator_value = int(denominator)
        if denominator_value <= 0:
            return None
        return int(numerator) / denominator_value
    except ValueError:
        return None


def valid_frame_rate(rate: str) -> bool:
    if "/" not in rate:
        return False
    numerator, denominator = rate.split("/", 1)
    try:
        return int(numerator) > 0 and int(denominator) > 0
    except ValueError:
        return False


def quote_filter_path(path: Path) -> str:
    # Argument escaping, then a second filtergraph level. An apostrophe needs
    # three backslashes in the lavfi string. One level drops the character, so
    # libvmaf writes a different log path and the expected file looks missing.
    text = str(path).replace("\\", "\\\\").replace(":", "\\:")
    return text.replace("'", "\\\\\\'")


def extract_vmaf_score(payload: dict[str, object]) -> float | None:
    frames = payload.get("frames")
    if isinstance(frames, list):
        scores: list[float] = []
        for frame in frames:
            if not isinstance(frame, dict):
                continue
            metrics = frame.get("metrics")
            if not isinstance(metrics, dict):
                continue
            score = metrics.get("vmaf")
            if score is not None:
                scores.append(float(score))
        if scores:
            return percentile_low(scores)
    pooled = payload.get("pooled_metrics")
    if isinstance(pooled, dict):
        vmaf = pooled.get("vmaf")
        if isinstance(vmaf, dict):
            mean = vmaf.get("mean")
            if mean is not None:
                return float(mean)
    return None


def percentile_low(scores: list[float], fraction: float = 0.05) -> float:
    ordered = sorted(scores)
    index = min(len(ordered) - 1, max(0, math.ceil(fraction * len(ordered)) - 1))
    return ordered[index]


def encoder_attempts(encoder: str) -> list[str]:
    return [resolve_encoder(encoder)]


def build_sample_ffmpeg_command(
    item: ScanItem,
    *,
    window: SampleWindow,
    quality_value: int,
    output_path: Path,
    encoder: str,
    ffmpeg_bin: str = "ffmpeg",
) -> list[str]:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    preset = replace(preset_for_job(PRESET_EFFICIENT, item.height), quality_value=quality_value)
    command = [
        ffmpeg_bin,
        "-hide_banner",
        "-nostdin",
        "-y",
        "-ss",
        f"{window.start_seconds:.3f}",
        "-t",
        f"{window.duration_seconds:.3f}",
        "-i",
        item.path,
        "-map",
        "0:v:0",
        "-an",
        "-sn",
        "-dn",
    ]
    if encoder not in {ENCODER_NVENC, ENCODER_AV1_NVENC, ENCODER_LIBX265}:
        raise ValueError(f"Unsupported encoder: {encoder}")
    fps_filter = source_fps_filter(item.path)
    if fps_filter:
        command.extend(["-vf", f"setpts=PTS-STARTPTS,{fps_filter}"])
    command.extend(video_encoder_args(encoder, preset))
    command.append(str(output_path))
    return command
