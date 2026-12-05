from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from .analysis import ANALYSIS_STATUS_NOT_WORTH, TARGET_VMAF_MIN
from .constants import OUTPUT_FOLDER, OUTPUT_MODES, OUTPUT_REPLACE, PRESET_EFFICIENT, PRESETS
from .models import PlanJob, PlanResult, PlanSettings, ScanResult
from .paths import OutputPathError, ensure_output_folder_allowed, output_paths_for_item
from .presets import ENCODER_AV1_NVENC

PathExists = Callable[[Path], bool]
ACTIONABLE_ANALYSIS_STATUSES = {"recommended", "already_tried"}


class PlanValidationError(ValueError):
    pass


def build_plan(
    scan: ScanResult,
    settings: PlanSettings,
    *,
    path_exists: PathExists | None = None,
) -> PlanResult:
    validate_settings(scan, settings)

    reserved_paths: set[Path] = set()
    jobs: list[PlanJob] = []
    skipped: list[dict[str, str]] = []

    for item in scan.items:
        if item.action != "convert":
            skipped.append({"path": item.path, "reason": item.reason, "action": item.action})
            continue

        recommendation = settings.analysis_recommendations.get(item.path) or {}
        analysis_status = str(recommendation.get("status") or "not_analyzed")
        if analysis_status == ANALYSIS_STATUS_NOT_WORTH:
            skipped.append(
                {
                    "path": item.path,
                    "reason": str(
                        recommendation.get("reason") or "Not worth transcoding"
                    ),
                    "action": "skip",
                }
            )
            continue
        if analysis_status not in ACTIONABLE_ANALYSIS_STATUSES:
            skipped.append(
                {
                    "path": item.path,
                    "reason": "Analyze or choose a CQ before starting",
                    "action": "skip",
                }
            )
            continue
        if _recommended_candidate_is_below_quality_floor(recommendation):
            skipped.append(
                {
                    "path": item.path,
                    "reason": (
                        f"Selected analysis result is below the {TARGET_VMAF_MIN:.0f} "
                        "average VMAF floor; choose another CQ"
                    ),
                    "action": "skip",
                }
            )
            continue

        try:
            output_path, temp_output_path, replacement_target_path = output_paths_for_item(
                item,
                settings,
                path_exists=path_exists,
                reserved_paths=reserved_paths,
            )
        except OutputPathError as exc:
            raise PlanValidationError(str(exc)) from exc
        job_number = len(jobs) + 1
        jobs.append(
            PlanJob(
                id=f"job-{job_number:04d}",
                source_path=item.path,
                output_path=str(output_path),
                temp_output_path=str(temp_output_path) if temp_output_path else None,
                replacement_target_path=(
                    str(replacement_target_path) if replacement_target_path else None
                ),
                preset=settings.preset,
                output_mode=settings.output_mode,
                original_size_bytes=item.size_bytes,
                width=item.width,
                height=item.height,
                codec_name=item.codec_name,
                codec_label=item.codec_label,
                reason=item.reason,
                cleanup_review_required=settings.output_mode == OUTPUT_REPLACE,
                duration_seconds=item.duration_seconds,
                quality_value=_recommended_quality_value(recommendation),
                encoder=_recommended_encoder(recommendation),
                analysis_status=analysis_status,
                analysis_reason=(
                    str(recommendation.get("reason")) if recommendation.get("reason") else None
                ),
                estimated_output_size_bytes=_optional_int(
                    recommendation.get("estimated_output_size_bytes")
                ),
                estimated_savings_ratio=_optional_float(
                    recommendation.get("estimated_savings_ratio")
                ),
                audio_codecs=item.audio_codecs,
            )
        )

    warnings: list[str] = []
    if settings.output_mode == OUTPUT_REPLACE:
        warnings.append(
            "Replacement writes a temp output first; eligible outputs can be replaced from History after validation."
        )

    return PlanResult(settings=settings, jobs=jobs, skipped=skipped, warnings=warnings)


def validate_settings(scan: ScanResult, settings: PlanSettings) -> None:
    if settings.preset not in PRESETS:
        raise PlanValidationError(f"Unsupported preset: {settings.preset}")
    if settings.output_mode not in OUTPUT_MODES:
        raise PlanValidationError(f"Unsupported output mode: {settings.output_mode}")
    if settings.output_mode == OUTPUT_FOLDER:
        if not settings.output_root:
            raise PlanValidationError("Output folder mode requires output_root")
        output_root = Path(settings.output_root).expanduser()
        if not output_root.exists():
            raise PlanValidationError("Output folder does not exist")
        if not output_root.is_dir():
            raise PlanValidationError("Output root is not a folder")
        if not _is_writable_directory(output_root):
            raise PlanValidationError("Output folder is not writable")
        if scan.include_subfolders:
            roots = {Path(item.root_path) for item in scan.items}
            try:
                for root in roots:
                    ensure_output_folder_allowed(root, output_root)
            except OutputPathError as exc:
                raise PlanValidationError(str(exc)) from exc


def _is_writable_directory(path: Path) -> bool:
    try:
        test_path = path / ".media-transcode-gui-write-test"
        with test_path.open("a", encoding="utf-8"):
            pass
        test_path.unlink(missing_ok=True)
    except OSError:
        return False
    return True


def _recommended_quality_value(recommendation: dict[str, object]) -> int | None:
    if recommendation.get("status") == ANALYSIS_STATUS_NOT_WORTH:
        return None
    value = recommendation.get("recommended_cq")
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _recommended_encoder(recommendation: dict[str, object]) -> str | None:
    if recommendation.get("status") == ANALYSIS_STATUS_NOT_WORTH:
        return ENCODER_AV1_NVENC
    value = recommendation.get("recommended_encoder")
    return str(value) if value else ENCODER_AV1_NVENC


def _recommended_candidate_is_below_quality_floor(
    recommendation: dict[str, object],
) -> bool:
    quality_value = _recommended_quality_value(recommendation)
    encoder = _recommended_encoder(recommendation)
    candidates = recommendation.get("candidates")
    if quality_value is None or not isinstance(candidates, list):
        return False
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        if _optional_int(candidate.get("quality_value")) != quality_value:
            continue
        candidate_encoder = str(candidate.get("encoder") or ENCODER_AV1_NVENC)
        if candidate_encoder != encoder:
            continue
        score = _optional_float(candidate.get("vmaf_score"))
        return score is not None and score < TARGET_VMAF_MIN
    return False


def _optional_int(value: object) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _optional_float(value: object) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None
