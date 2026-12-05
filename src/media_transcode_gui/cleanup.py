from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .analysis_decisions import AnalysisDecisionStore, FileIdentity
from .constants import (
    MIN_REPLACEMENT_SAVINGS_RATIO,
    OUTPUT_BESIDE,
    OUTPUT_REPLACE,
    PRESET_EFFICIENT,
)
from .history import HistoryStore
from .models import RunJobRecord, RunRecord
from .presets import ENCODER_AV1_NVENC
from .validation import validate_output

ReplaceFn = Callable[[Path, Path], None]


@dataclass(frozen=True)
class CleanupResult:
    allowed: bool
    run_id: str
    job_id: str
    status: str
    reason: str
    source_path: str | None = None
    output_path: str | None = None
    cleanup_state: str | None = None
    marked_not_worth: bool = False

    def to_dict(self) -> dict[str, object]:
        return {
            "allowed": self.allowed,
            "run_id": self.run_id,
            "job_id": self.job_id,
            "status": self.status,
            "reason": self.reason,
            "source_path": self.source_path,
            "output_path": self.output_path,
            "cleanup_state": self.cleanup_state,
            "marked_not_worth": self.marked_not_worth,
        }


def delete_generated_output(
    run_id: str,
    job_id: str,
    *,
    history: HistoryStore,
    source_path: str | None = None,
    output_path: str | None = None,
    analysis_decisions: AnalysisDecisionStore | None = None,
) -> CleanupResult:
    run = history.get_run(run_id)
    if run is None:
        return CleanupResult(False, run_id, job_id, "refused", "Run was not found")
    job = _find_job(run.jobs, job_id, source_path=source_path, output_path=output_path)
    if job is None:
        return CleanupResult(False, run_id, job_id, "refused", "Job was not found")
    if not _is_generated_default_output(job):
        return _record_cleanup_result(
            history,
            run_id,
            job_id,
            job,
            False,
            "Output deletion is only available for generated default beside-original outputs",
        )

    source = Path(job.source_path)
    output = Path(job.output_path)
    if output == source:
        return _record_cleanup_result(
            history,
            run_id,
            job_id,
            job,
            False,
            "Refusing to delete the original path",
        )
    if not output.exists():
        return _record_cleanup_result(
            history,
            run_id,
            job_id,
            job,
            False,
            "Output file is missing",
        )
    if not output.is_file():
        return _record_cleanup_result(
            history,
            run_id,
            job_id,
            job,
            False,
            "Output path is not a file",
        )

    # Capture before mutation: low-savings deletes should stick as not_worth.
    mark_not_worth = job_qualifies_as_low_savings_not_worth(job)

    try:
        output.unlink()
    except OSError as exc:
        return _record_cleanup_result(
            history,
            run_id,
            job_id,
            job,
            False,
            f"Could not delete output: {exc}",
        )
    result = _record_cleanup_result(
        history,
        run_id,
        job_id,
        job,
        True,
        "Generated output deleted",
        cleanup_state="output_deleted",
    )
    if not mark_not_worth or analysis_decisions is None:
        return result
    recorded = record_not_worth_for_low_savings_job(
        analysis_decisions,
        job,
        run=run,
    )
    if not recorded:
        return result
    return CleanupResult(
        allowed=result.allowed,
        run_id=result.run_id,
        job_id=result.job_id,
        status=result.status,
        reason=result.reason,
        source_path=result.source_path,
        output_path=result.output_path,
        cleanup_state=result.cleanup_state,
        marked_not_worth=True,
    )


def job_qualifies_as_low_savings_not_worth(job: RunJobRecord) -> bool:
    """True when a successful encode failed the replace savings bar.

    Used before delete (cleanup_state still ``not_enough_savings``) and for history
    backfill (``output_deleted`` with measured savings below the replacement floor).
    """
    if job.status != "success":
        return False
    if job.cleanup_state == "not_enough_savings":
        return True
    if job.savings_ratio is None:
        return False
    if float(job.savings_ratio) >= MIN_REPLACEMENT_SAVINGS_RATIO:
        return False
    # Low measured savings: only treat as not-worth for states that mean the
    # output was/is a failed replacement candidate (not a successful replace).
    return job.cleanup_state in {
        "not_enough_savings",
        "output_deleted",
        "review_pending",
        "refused",
        "pending",
    }


def record_not_worth_for_low_savings_job(
    store: AnalysisDecisionStore,
    job: RunJobRecord,
    *,
    run: RunRecord | None = None,
) -> bool:
    """Mark source as not worth after a low-savings encode output was discarded."""
    if not job.source_path:
        return False
    try:
        size_bytes = int(job.original_size_bytes)
    except (TypeError, ValueError):
        return False
    if size_bytes <= 0:
        return False

    settings = run.settings if run is not None else {}
    preset = str(settings.get("preset") or PRESET_EFFICIENT)
    encoder = str(job.encoder or settings.get("encoder") or ENCODER_AV1_NVENC)
    savings = job.savings_ratio
    if savings is None:
        reason = "Transcoded output deleted: not enough savings to replace the original"
    else:
        reason = (
            "Transcoded output deleted: not enough savings to replace the original "
            f"({float(savings) * 100:.1f}% saved, need {MIN_REPLACEMENT_SAVINGS_RATIO * 100:.0f}%+)"
        )
    identity = FileIdentity(path=str(Path(job.source_path).expanduser()), size_bytes=size_bytes)
    store.record_not_worth_for_identity(
        identity,
        preset=preset,
        encoder=encoder,
        reason=reason,
        estimated_savings_ratio=float(savings) if savings is not None else None,
        source_path=str(Path(job.source_path).expanduser()),
    )
    return True


def backfill_not_worth_from_low_savings_deletes(
    history: HistoryStore,
    store: AnalysisDecisionStore,
) -> dict[str, int]:
    """Record not_worth for historical success jobs whose low-savings outputs were deleted."""
    recorded = 0
    considered = 0
    for run in history.list_runs():
        for job in run.jobs:
            if job.cleanup_state != "output_deleted":
                continue
            if not job_qualifies_as_low_savings_not_worth(job):
                continue
            considered += 1
            if record_not_worth_for_low_savings_job(store, job, run=run):
                recorded += 1
    return {"considered": considered, "recorded": recorded}


def cleanup_candidates(history: HistoryStore) -> list[dict[str, object]]:
    candidates: list[dict[str, object]] = []
    for run in history.list_runs():
        for job in run.jobs:
            if (
                job.status == "success"
                and job.cleanup_state == "review_pending"
                and _replacement_allowed_for_job(run.settings, job)
            ):
                candidates.append(
                    {
                        "run_id": run.id,
                        "job_id": job.job_id,
                        "source_path": job.source_path,
                        "output_path": job.output_path,
                        "source_codec_label": job.source_codec_label,
                        "original_size_bytes": job.original_size_bytes,
                        "output_size_bytes": job.output_size_bytes,
                        "savings_bytes": job.savings_bytes,
                        "savings_ratio": job.savings_ratio,
                        "cleanup_action": "replace_original",
                    }
                )
    return candidates


def cleanup_actions_for_job(settings: dict[str, object], job: RunJobRecord) -> dict[str, object]:
    replace_allowed = (
        job.status == "success"
        and job.cleanup_state in {"review_pending", "refused"}
        and _replacement_allowed_for_job(settings, job)
    )
    delete_allowed = (
        job.status == "success"
        and job.cleanup_state != "output_deleted"
        and _is_generated_default_output(job)
    )
    return {
        "cleanup_action": "replace_original" if replace_allowed else None,
        "can_replace_original": replace_allowed,
        "can_delete_output": delete_allowed,
        "cleanup_unavailable_reason": _cleanup_unavailable_reason(settings, job),
    }


def cleanup_original(
    run_id: str,
    job_id: str,
    *,
    history: HistoryStore,
    probe=None,
    replace_output: ReplaceFn | None = None,
    source_path: str | None = None,
    output_path: str | None = None,
) -> CleanupResult:
    from .path_safety import cleanup_path_refusal

    run = history.get_run(run_id)
    if run is None:
        return CleanupResult(False, run_id, job_id, "refused", "Run was not found")
    job = _find_job(run.jobs, job_id, source_path=source_path, output_path=output_path)
    if job is None:
        return CleanupResult(False, run_id, job_id, "refused", "Job was not found")

    protected = cleanup_path_refusal(
        job.source_path,
        job.output_path,
        job.replacement_target_path,
        source_path,
        output_path,
    )
    if protected:
        return CleanupResult(False, run_id, job_id, "refused", protected)

    if not _replacement_allowed_for_job(run.settings, job):
        return _record_cleanup_result(
            history,
            run_id,
            job_id,
            job,
            False,
            "Cleanup is only available for replacement jobs or beside-original transcode outputs",
        )

    refusal = _cleanup_refusal(job)
    if refusal:
        return _record_cleanup_result(history, run_id, job_id, job, False, refusal)

    source = Path(job.source_path)
    output = Path(job.output_path)
    final_target = _replacement_final_path(source)
    if not source.exists():
        already_replaced = _validate_already_replaced_source(final_target, job, probe=probe)
        if already_replaced:
            return _record_cleanup_result(
                history,
                run_id,
                job_id,
                job,
                True,
                "Original already replaced",
                final_output_path=str(final_target),
            )
        return _record_cleanup_result(history, run_id, job_id, job, False, "Original file is missing")
    if not output.exists():
        already_replaced = _validate_already_replaced_source(final_target, job, probe=probe)
        if already_replaced:
            return _record_cleanup_result(
                history,
                run_id,
                job_id,
                job,
                True,
                "Original already replaced",
                final_output_path=str(final_target),
            )
        return _record_cleanup_result(
            history,
            run_id,
            job_id,
            job,
            False,
            "Output file is missing",
        )

    try:
        original_size_bytes = source.stat().st_size
    except OSError as exc:
        return _record_cleanup_result(
            history,
            run_id,
            job_id,
            job,
            False,
            f"Could not read original file size: {exc}",
        )

    validation = validate_output(
        source,
        output,
        original_size_bytes=original_size_bytes,
        probe=probe if probe is not None else None,
    )
    if not validation.valid:
        return _record_cleanup_result(history, run_id, job_id, job, False, validation.reason)
    if validation.savings_ratio is None or validation.savings_ratio < MIN_REPLACEMENT_SAVINGS_RATIO:
        return _record_cleanup_result(
            history,
            run_id,
            job_id,
            job,
            False,
            "Savings is below 20 percent",
            cleanup_state="not_enough_savings",
        )

    target = Path(job.replacement_target_path or job.source_path)
    if target != source:
        return _record_cleanup_result(
            history,
            run_id,
            job_id,
            job,
            False,
            "Replacement target does not match the original path",
        )
    if final_target != source and final_target.exists() and final_target != output:
        if not _can_replace_existing_beside_target(source, output, job):
            return _record_cleanup_result(
                history,
                run_id,
                job_id,
                job,
                False,
                "Replacement MP4 target already exists",
            )

    replacer = replace_output or _replace_path
    try:
        if output != final_target:
            replacer(output, final_target)
        if final_target != source:
            source.unlink()
    except OSError as exc:
        return _record_cleanup_result(
            history,
            run_id,
            job_id,
            job,
            False,
            f"Could not replace original: {exc}",
        )
    _remove_empty_work_dir(output.parent)
    return _record_cleanup_result(
        history,
        run_id,
        job_id,
        job,
        True,
        "Original replaced after validation and savings check",
        final_output_path=str(final_target),
    )


def _cleanup_refusal(job: RunJobRecord) -> str | None:
    if job.status != "success":
        return "Job did not complete successfully"
    if job.cleanup_state not in {"review_pending", "refused"}:
        return "Job is not pending cleanup review"
    if not job.source_path or not job.output_path:
        return "Job does not contain an original/output pair"
    return None


def _cleanup_unavailable_reason(settings: dict[str, object], job: RunJobRecord) -> str:
    if job.cleanup_state == "cleaned":
        return "Original replaced"
    if job.cleanup_state == "output_deleted":
        return "Output deleted"
    if job.cleanup_state == "refused":
        return job.cleanup_result or job.reason or "Replacement refused"
    if not _replacement_allowed_for_job(settings, job):
        return ""
    if job.cleanup_state == "not_enough_savings":
        return "Not enough savings"
    if job.cleanup_state == "validation_failed":
        return "Validation failed"
    return ""


def _find_job(
    jobs: list[RunJobRecord],
    job_id: str,
    *,
    source_path: str | None = None,
    output_path: str | None = None,
) -> RunJobRecord | None:
    return next(
        (
            job
            for job in jobs
            if _job_matches(
                job,
                job_id,
                source_path=source_path,
                output_path=output_path,
            )
        ),
        None,
    )


def _job_matches(
    job: RunJobRecord,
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


def _validate_already_replaced_source(
    source: Path,
    job: RunJobRecord,
    *,
    probe=None,
) -> bool:
    if not source.exists() or not source.is_file():
        return False
    validation = validate_output(
        source,
        source,
        original_size_bytes=job.original_size_bytes,
        probe=probe,
    )
    return validation.cleanup_eligible


def _replacement_allowed_for_job(settings: dict[str, object], job: RunJobRecord) -> bool:
    output_mode = job.output_mode or _run_output_mode(settings)
    if output_mode == OUTPUT_REPLACE:
        return True
    if output_mode != OUTPUT_BESIDE:
        return False
    source = Path(job.source_path)
    output = Path(job.output_path)
    return bool(
        _is_beside_original_output(source, output)
        and output.suffix.lower() == _expected_default_output_suffix(source)
    )


def _is_beside_original_output(source: Path, output: Path) -> bool:
    return source.parent == output.parent and source != output


def _is_default_beside_output(source: Path, output: Path) -> bool:
    if source.parent != output.parent:
        return False
    if source == output:
        return False
    if output.suffix != _expected_default_output_suffix(source):
        return False
    for codec_suffix in ("hevc", "av1"):
        default_stem = f"{source.stem}.{codec_suffix}"
        if output.stem == default_stem:
            return True
        if output.stem.startswith(f"{default_stem}-"):
            suffix = output.stem.removeprefix(f"{default_stem}-")
            if suffix.isdigit():
                return True
    return False


def _is_generated_default_output(job: RunJobRecord) -> bool:
    source = Path(job.source_path)
    output = Path(job.output_path)
    if (job.output_mode or "") == OUTPUT_BESIDE:
        return _is_default_beside_output(source, output)
    if (job.output_mode or "") == OUTPUT_REPLACE:
        work_dir = source.parent / ".media-transcode-work"
        if output.parent != work_dir:
            return False
        if output == source:
            return False
        if output.suffix.lower() != _expected_default_output_suffix(source):
            return False
        return output.stem in {
            f"{source.stem}.hevc",
            f"{source.stem}.av1",
        }
    return False


def _expected_default_output_suffix(source: Path) -> str:
    if source.suffix.lower() in {".wmv", ".avi"}:
        return ".mp4"
    return source.suffix.lower()


def _replacement_final_path(source: Path) -> Path:
    expected_suffix = _expected_default_output_suffix(source)
    if source.suffix.lower() == expected_suffix:
        return source
    return source.with_suffix(expected_suffix)


def _can_replace_existing_beside_target(source: Path, output: Path, job: RunJobRecord) -> bool:
    if (job.output_mode or "") == OUTPUT_BESIDE:
        return bool(
            _is_beside_original_output(source, output)
            and output.suffix.lower() == _expected_default_output_suffix(source)
        )
    if (job.output_mode or "") == OUTPUT_REPLACE:
        work_dir = source.parent / ".media-transcode-work"
        return bool(
            output.parent == work_dir
            and output.suffix.lower() == _expected_default_output_suffix(source)
        )
    return False


def _record_cleanup_result(
    history: HistoryStore,
    run_id: str,
    job_id: str,
    job: RunJobRecord,
    allowed: bool,
    reason: str,
    final_output_path: str | None = None,
    cleanup_state: str | None = None,
) -> CleanupResult:
    final_cleanup_state = cleanup_state or ("cleaned" if allowed else "refused")
    run = history.get_run(run_id)
    if run is not None:
        for item in run.jobs:
            if _job_matches(
                item,
                job_id,
                source_path=job.source_path,
                output_path=job.output_path,
            ):
                item.cleanup_state = final_cleanup_state
                item.cleanup_result = reason
                item.reason = reason
                if final_output_path:
                    item.output_path = final_output_path
                break
        history.upsert_run(run)
    return CleanupResult(
        allowed=allowed,
        run_id=run_id,
        job_id=job_id,
        status="cleaned" if allowed else "refused",
        reason=reason,
        source_path=job.source_path,
        output_path=final_output_path or job.output_path,
        cleanup_state=final_cleanup_state,
    )


def _run_output_mode(settings: dict[str, object]) -> str:
    return str(settings.get("output_mode") or "")


def _replace_path(output: Path, target: Path) -> None:
    output.replace(target)


def _remove_empty_work_dir(work_dir: Path) -> None:
    if work_dir.name != ".media-transcode-work":
        return
    try:
        work_dir.rmdir()
    except OSError:
        pass
