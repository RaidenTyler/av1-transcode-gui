from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .constants import MIN_REPLACEMENT_SAVINGS_RATIO, TRANSCODE_OUTPUT_CODECS
from .models import PlanJob, VideoProbe
from .probe import ProbeError, probe_file


@dataclass(frozen=True)
class OutputValidation:
    valid: bool
    reason: str
    output_size_bytes: int | None = None
    savings_bytes: int | None = None
    savings_ratio: float | None = None
    codec_name: str | None = None

    @property
    def cleanup_eligible(self) -> bool:
        return bool(
            self.valid
            and self.savings_ratio is not None
            and self.savings_ratio >= MIN_REPLACEMENT_SAVINGS_RATIO
        )


@dataclass(frozen=True)
class SourcePlanCheck:
    """Pre-encode gate: plan snapshot must still match the on-disk source."""

    ok: bool
    reason: str
    live_size_bytes: int | None = None


def verify_plan_source(job: PlanJob) -> SourcePlanCheck:
    """Refuse encode when the source file is missing or no longer the planned bytes.

    Plans freeze ``original_size_bytes`` at scan/plan time. If the library file was
    replaced (pack upgrade, manual overwrite, etc.) the plan is stale — encoding
    would waste GPU time and report misleading savings vs the old snapshot.
    """
    source = Path(job.source_path)
    if not source.exists():
        return SourcePlanCheck(
            ok=False,
            reason=f"Source file is missing: {source}",
            live_size_bytes=None,
        )
    if not source.is_file():
        return SourcePlanCheck(
            ok=False,
            reason=f"Source path is not a file: {source}",
            live_size_bytes=None,
        )
    try:
        live_size = int(source.stat().st_size)
    except OSError as exc:
        return SourcePlanCheck(
            ok=False,
            reason=f"Could not read source file size: {exc}",
            live_size_bytes=None,
        )
    if live_size <= 0:
        return SourcePlanCheck(
            ok=False,
            reason="Source file is empty",
            live_size_bytes=live_size,
        )
    planned = int(job.original_size_bytes or 0)
    if planned > 0 and live_size != planned:
        return SourcePlanCheck(
            ok=False,
            reason=(
                "Source file changed since plan "
                f"(plan had {planned} bytes, file is now {live_size} bytes). "
                "Re-scan and re-analyze before transcoding."
            ),
            live_size_bytes=live_size,
        )
    return SourcePlanCheck(
        ok=True,
        reason="Source matches plan",
        live_size_bytes=live_size,
    )


def validate_output(
    source_path: str | Path,
    output_path: str | Path,
    *,
    original_size_bytes: int | None = None,
    probe=None,
) -> OutputValidation:
    source = Path(source_path)
    output = Path(output_path)
    if not output.exists():
        return OutputValidation(valid=False, reason="Output file is missing")
    if not output.is_file():
        return OutputValidation(valid=False, reason="Output path is not a file")
    output_size = output.stat().st_size
    if output_size <= 0:
        return OutputValidation(valid=False, reason="Output file is empty")

    probe_fn = probe or probe_file
    try:
        output_probe: VideoProbe = probe_fn(output)
    except (OSError, ProbeError) as exc:
        return OutputValidation(
            valid=False,
            reason=f"Output validation failed: {exc}",
            output_size_bytes=output_size,
        )
    if output_probe.codec_name.lower() not in TRANSCODE_OUTPUT_CODECS:
        return OutputValidation(
            valid=False,
            reason="Output is not HEVC or AV1",
            output_size_bytes=output_size,
            codec_name=output_probe.codec_name,
        )

    # Prefer live source size so savings match the replace gate (not a stale plan snapshot).
    # Exception: when source and output are the same path (already-replaced detection),
    # the file at that path is the encoded replacement — use the plan original size.
    same_path = False
    try:
        same_path = source.resolve() == output.resolve()
    except OSError:
        same_path = str(source) == str(output)

    source_size: int | None = None
    if same_path and original_size_bytes:
        source_size = int(original_size_bytes)
    elif source.exists() and source.is_file():
        try:
            source_size = int(source.stat().st_size)
        except OSError:
            source_size = None
    if source_size is None:
        source_size = original_size_bytes
    savings_bytes = None
    savings_ratio = None
    if source_size and source_size > 0:
        savings_bytes = source_size - output_size
        savings_ratio = savings_bytes / source_size

    return OutputValidation(
        valid=True,
        reason="Output validated",
        output_size_bytes=output_size,
        savings_bytes=savings_bytes,
        savings_ratio=savings_ratio,
        codec_name=output_probe.codec_name,
    )


def cleanup_state_for_validation(validation: OutputValidation) -> str:
    if not validation.valid:
        return "validation_failed"
    if validation.cleanup_eligible:
        return "review_pending"
    return "not_enough_savings"
