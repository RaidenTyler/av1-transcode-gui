from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
from datetime import UTC, datetime
from typing import Any

from .inventory import normalize_path_identity, scan_item_map


JsonObject = dict[str, Any]


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass(frozen=True)
class VideoProbe:
    codec_name: str
    codec_label: str
    width: int | None
    height: int | None
    duration_seconds: float | None
    bit_rate: int | None
    size_bytes: int
    audio_codecs: tuple[str, ...] = ()

    def to_dict(self) -> JsonObject:
        return asdict(self)


@dataclass(frozen=True)
class ScanItem:
    path: str
    root_path: str
    relative_path: str
    extension: str
    size_bytes: int
    codec_name: str | None
    codec_label: str | None
    width: int | None
    height: int | None
    duration_seconds: float | None
    bit_rate: int | None
    action: str
    reason: str
    errors: list[str] = field(default_factory=list)
    analysis_decision: JsonObject | None = None
    audio_codecs: tuple[str, ...] | None = None

    @property
    def resolution(self) -> str:
        if self.width and self.height:
            return f"{self.width}x{self.height}"
        return "Unknown"

    @property
    def size_per_minute_mib(self) -> float | None:
        if not self.duration_seconds or self.duration_seconds <= 0:
            return None
        return (self.size_bytes / 1024 / 1024) / (self.duration_seconds / 60)

    def to_dict(self) -> JsonObject:
        data = asdict(self)
        data["resolution"] = self.resolution
        data["size_per_minute_mib"] = self.size_per_minute_mib
        return data

    @classmethod
    def from_dict(cls, data: JsonObject) -> "ScanItem":
        clean = {
            key: value
            for key, value in data.items()
            if key not in {"resolution", "size_per_minute_mib"}
        }
        clean["path"] = normalize_path_identity(clean.get("path") or "")
        if clean.get("root_path"):
            clean["root_path"] = normalize_path_identity(clean["root_path"])
        if clean.get("audio_codecs") is not None:
            clean["audio_codecs"] = tuple(
                str(codec).lower() for codec in clean["audio_codecs"]
            )
        return cls(**clean)


@dataclass(frozen=True)
class ScanResult:
    input_paths: list[str]
    include_subfolders: bool
    skip_hevc: bool
    items: list[ScanItem]
    skip_av1: bool = True
    created_at: str = field(default_factory=utc_now)
    filters: JsonObject | None = None
    filter_summary: JsonObject | None = None

    @property
    def summary(self) -> JsonObject:
        total_size = sum(item.size_bytes for item in self.items)
        return {
            "total": len(self.items),
            "convert": sum(1 for item in self.items if item.action == "convert"),
            "skip": sum(1 for item in self.items if item.action == "skip"),
            "error": sum(1 for item in self.items if item.action == "error"),
            "total_size_bytes": total_size,
        }

    def to_dict(self) -> JsonObject:
        payload = {
            "input_paths": self.input_paths,
            "include_subfolders": self.include_subfolders,
            "skip_hevc": self.skip_hevc,
            "skip_av1": self.skip_av1,
            "created_at": self.created_at,
            "summary": self.summary,
            "items": [item.to_dict() for item in self.items],
        }
        if self.filters is not None:
            payload["filters"] = self.filters
        if self.filter_summary is not None:
            payload["filter_summary"] = self.filter_summary
        return payload

    @classmethod
    def from_dict(cls, data: JsonObject) -> "ScanResult":
        item_order, items_by_path = scan_item_map(data)
        input_paths: list[str] = []
        seen_inputs: set[str] = set()
        for value in data["input_paths"]:
            identity = normalize_path_identity(value)
            if identity and identity not in seen_inputs:
                seen_inputs.add(identity)
                input_paths.append(identity)
        return cls(
            input_paths=input_paths,
            include_subfolders=bool(data["include_subfolders"]),
            skip_hevc=bool(data.get("skip_hevc", True)),
            skip_av1=bool(data.get("skip_av1", True)),
            created_at=str(data.get("created_at") or utc_now()),
            items=[ScanItem.from_dict(items_by_path[path]) for path in item_order],
            filters=data.get("filters"),
            filter_summary=data.get("filter_summary"),
        )


@dataclass(frozen=True)
class PlanSettings:
    preset: str
    output_mode: str
    output_root: str | None = None
    output_names: dict[str, str] = field(default_factory=dict)
    analysis_recommendations: dict[str, JsonObject] = field(default_factory=dict)

    def to_dict(self) -> JsonObject:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: JsonObject) -> "PlanSettings":
        return cls(
            preset=str(data["preset"]),
            output_mode=str(data["output_mode"]),
            output_root=data.get("output_root"),
            output_names={
                str(path): str(name)
                for path, name in (data.get("output_names") or {}).items()
                if str(name).strip()
            },
            analysis_recommendations={
                str(path): dict(recommendation)
                for path, recommendation in (
                    data.get("analysis_recommendations") or {}
                ).items()
                if isinstance(recommendation, dict)
            },
        )


@dataclass(frozen=True)
class PlanJob:
    id: str
    source_path: str
    output_path: str
    temp_output_path: str | None
    replacement_target_path: str | None
    preset: str
    output_mode: str
    original_size_bytes: int
    width: int | None
    height: int | None
    codec_name: str | None
    codec_label: str | None
    reason: str
    cleanup_review_required: bool
    duration_seconds: float | None = None
    quality_value: int | None = None
    encoder: str | None = None
    analysis_status: str | None = None
    analysis_reason: str | None = None
    estimated_output_size_bytes: int | None = None
    estimated_savings_ratio: float | None = None
    audio_codecs: tuple[str, ...] | None = None

    def to_dict(self) -> JsonObject:
        data = asdict(self)
        if self.width and self.height:
            data["resolution"] = f"{self.width}x{self.height}"
        else:
            data["resolution"] = "Unknown"
        return data

    @classmethod
    def from_dict(cls, data: JsonObject) -> "PlanJob":
        return cls(
            id=str(data["id"]),
            source_path=str(data["source_path"]),
            output_path=str(data["output_path"]),
            temp_output_path=data.get("temp_output_path"),
            replacement_target_path=data.get("replacement_target_path"),
            preset=str(data["preset"]),
            output_mode=str(data["output_mode"]),
            original_size_bytes=int(data["original_size_bytes"]),
            width=_optional_int(data.get("width")),
            height=_optional_int(data.get("height")),
            codec_name=data.get("codec_name"),
            codec_label=data.get("codec_label"),
            reason=str(data["reason"]),
            cleanup_review_required=bool(data["cleanup_review_required"]),
            duration_seconds=_optional_float(data.get("duration_seconds")),
            quality_value=_optional_int(data.get("quality_value")),
            encoder=data.get("encoder"),
            analysis_status=data.get("analysis_status"),
            analysis_reason=data.get("analysis_reason"),
            estimated_output_size_bytes=_optional_int(
                data.get("estimated_output_size_bytes")
            ),
            estimated_savings_ratio=_optional_float(data.get("estimated_savings_ratio")),
            audio_codecs=(
                tuple(str(codec).lower() for codec in data["audio_codecs"])
                if data.get("audio_codecs") is not None
                else None
            ),
        )


@dataclass(frozen=True)
class PlanResult:
    settings: PlanSettings
    jobs: list[PlanJob]
    skipped: list[JsonObject]
    warnings: list[str] = field(default_factory=list)
    created_at: str = field(default_factory=utc_now)

    @property
    def summary(self) -> JsonObject:
        total_original = sum(int(job.original_size_bytes or 0) for job in self.jobs)
        estimated_output = 0
        estimated_savings_bytes = 0
        has_estimates = False
        total_duration = 0.0
        for job in self.jobs:
            if job.estimated_output_size_bytes is not None:
                has_estimates = True
                estimated_output += int(job.estimated_output_size_bytes)
                estimated_savings_bytes += max(
                    0, int(job.original_size_bytes or 0) - int(job.estimated_output_size_bytes)
                )
            elif job.estimated_savings_ratio is not None and job.original_size_bytes:
                has_estimates = True
                ratio = float(job.estimated_savings_ratio)
                savings = int(max(0.0, ratio) * int(job.original_size_bytes))
                estimated_savings_bytes += savings
                estimated_output += max(0, int(job.original_size_bytes) - savings)
            if job.duration_seconds:
                total_duration += float(job.duration_seconds)
        impact: JsonObject = {
            "total_original_size_bytes": total_original,
            "total_duration_seconds": round(total_duration, 2) if total_duration else 0,
        }
        if has_estimates:
            impact["estimated_output_size_bytes"] = estimated_output
            impact["estimated_savings_bytes"] = estimated_savings_bytes
            impact["estimated_savings_ratio"] = (
                (estimated_savings_bytes / total_original) if total_original else None
            )
        return {
            "jobs": len(self.jobs),
            "skipped": len(self.skipped),
            "warnings": len(self.warnings),
            "cleanup_review_required": sum(
                1 for job in self.jobs if job.cleanup_review_required
            ),
            "impact": impact,
        }

    def to_dict(self) -> JsonObject:
        return {
            "settings": self.settings.to_dict(),
            "created_at": self.created_at,
            "summary": self.summary,
            "jobs": [job.to_dict() for job in self.jobs],
            "skipped": self.skipped,
            "warnings": self.warnings,
        }

    @classmethod
    def from_dict(cls, data: JsonObject) -> "PlanResult":
        return cls(
            settings=PlanSettings.from_dict(dict(data["settings"])),
            jobs=[
                PlanJob.from_dict(dict(job))
                for job in data.get("jobs", [])
            ],
            skipped=list(data.get("skipped") or []),
            warnings=list(data.get("warnings") or []),
            created_at=str(data.get("created_at") or utc_now()),
        )


@dataclass
class RunJobRecord:
    job_id: str
    source_path: str
    output_path: str
    status: str
    cleanup_state: str
    original_size_bytes: int
    output_mode: str | None = None
    cleanup_review_required: bool = False
    replacement_target_path: str | None = None
    quality_value: int | None = None
    encoder: str | None = None
    analysis_status: str | None = None
    analysis_reason: str | None = None
    estimated_output_size_bytes: int | None = None
    estimated_savings_ratio: float | None = None
    source_codec_label: str | None = None
    output_size_bytes: int | None = None
    savings_bytes: int | None = None
    savings_ratio: float | None = None
    progress_percent: float = 0.0
    progress_speed: float | None = None
    progress_eta_seconds: int | None = None
    progress_indeterminate: bool = False
    duration_seconds: float | None = None
    started_at: str | None = None
    ended_at: str | None = None
    log_path: str | None = None
    validation_status: str | None = None
    cleanup_result: str | None = None
    reason: str | None = None
    hidden_from_history: bool = False

    def to_dict(self) -> JsonObject:
        return asdict(self)


@dataclass
class RunRecord:
    id: str
    created_at: str
    status: str
    plan_summary: JsonObject
    jobs: list[RunJobRecord]
    settings: JsonObject = field(default_factory=dict)
    skipped: list[JsonObject] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    completed_at: str | None = None
    active_job_id: str | None = None
    progress_percent: float = 0.0
    log_path: str | None = None
    pause_after_current: bool = False

    def to_dict(self) -> JsonObject:
        return {
            "id": self.id,
            "created_at": self.created_at,
            "status": self.status,
            "plan_summary": self.plan_summary,
            "settings": self.settings,
            "skipped": self.skipped,
            "jobs": [job.to_dict() for job in self.jobs],
            "warnings": self.warnings,
            "completed_at": self.completed_at,
            "active_job_id": self.active_job_id,
            "progress_percent": self.progress_percent,
            "log_path": self.log_path,
            "pause_after_current": self.pause_after_current,
        }

    @classmethod
    def from_dict(cls, data: JsonObject) -> "RunRecord":
        return cls(
            id=str(data["id"]),
            created_at=str(data["created_at"]),
            status=str(data["status"]),
            plan_summary=dict(data.get("plan_summary") or {}),
            jobs=[_run_job_from_dict(job) for job in data.get("jobs", [])],
            settings=dict(data.get("settings") or {}),
            skipped=list(data.get("skipped") or []),
            warnings=list(data.get("warnings") or []),
            completed_at=data.get("completed_at"),
            active_job_id=data.get("active_job_id"),
            progress_percent=float(data.get("progress_percent") or 0.0),
            log_path=data.get("log_path"),
            pause_after_current=bool(data.get("pause_after_current") or False),
        )


def _run_job_from_dict(data: JsonObject) -> RunJobRecord:
    allowed = {field.name for field in fields(RunJobRecord)}
    clean = {key: value for key, value in data.items() if key in allowed}
    return RunJobRecord(**clean)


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
