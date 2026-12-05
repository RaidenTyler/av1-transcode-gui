from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from .constants import OUTPUT_BESIDE, OUTPUT_FOLDER, OUTPUT_REPLACE
from .models import PlanSettings, ScanItem
from .presets import ENCODER_LIBX265, ENCODER_NVENC

PathExists = Callable[[Path], bool]


class OutputPathError(ValueError):
    pass


def output_paths_for_item(
    item: ScanItem,
    settings: PlanSettings,
    *,
    path_exists: PathExists | None = None,
    reserved_paths: set[Path] | None = None,
) -> tuple[Path, Path | None, Path | None]:
    exists = path_exists or Path.exists
    reserved = reserved_paths if reserved_paths is not None else set()
    source = Path(item.path)
    output_name = _output_name_for_item(item, settings)

    if settings.output_mode == OUTPUT_BESIDE:
        candidate = source.with_name(output_name)
        output = dedupe_path(candidate, exists, reserved)
        reserved.add(output)
        return output, None, None

    if settings.output_mode == OUTPUT_FOLDER:
        if not settings.output_root:
            raise OutputPathError("Output folder mode requires output_root")
        output_root = Path(settings.output_root).expanduser()
        relative_parent = _safe_relative_parent(item.relative_path)
        candidate = output_root / relative_parent / output_name
        _ensure_contained(output_root, candidate)
        output = dedupe_path(candidate, exists, reserved)
        reserved.add(output)
        return output, None, None

    if settings.output_mode == OUTPUT_REPLACE:
        work_dir = source.parent / ".media-transcode-work"
        candidate = work_dir / output_name
        temp_output = dedupe_path(candidate, exists, reserved)
        reserved.add(temp_output)
        return temp_output, temp_output, source

    raise OutputPathError(f"Unsupported output mode: {settings.output_mode}")


def ensure_output_folder_allowed(scan_root: Path, output_root: Path) -> None:
    scan_root_resolved = scan_root.expanduser().resolve()
    output_root_resolved = output_root.expanduser().resolve()
    if output_root_resolved == scan_root_resolved:
        raise OutputPathError("Output folder cannot be the recursive input folder")
    if scan_root_resolved in output_root_resolved.parents:
        raise OutputPathError("Output folder cannot be inside a recursive input folder")


def _safe_relative_parent(relative_path: str) -> Path:
    relative = Path(relative_path)
    if relative.is_absolute() or any(part == ".." for part in relative.parts):
        raise OutputPathError("Scan relative path must stay inside the input folder")
    return relative.parent


def _ensure_contained(root: Path, candidate: Path) -> None:
    root_resolved = root.expanduser().resolve(strict=False)
    candidate_resolved = candidate.expanduser().resolve(strict=False)
    if candidate_resolved != root_resolved and root_resolved not in candidate_resolved.parents:
        raise OutputPathError("Output path must stay inside the output folder")


def dedupe_path(
    candidate: Path,
    path_exists: PathExists,
    reserved_paths: set[Path],
) -> Path:
    if not path_exists(candidate) and candidate not in reserved_paths:
        return candidate

    parent = candidate.parent
    suffix = candidate.suffix
    stem = candidate.stem
    counter = 1
    while True:
        next_candidate = parent / f"{stem}-{counter}{suffix}"
        if not path_exists(next_candidate) and next_candidate not in reserved_paths:
            return next_candidate
        counter += 1


def _codec_name(source: Path, codec_suffix: str) -> str:
    return f"{source.stem}.{codec_suffix}{_output_extension(source)}"


def _output_extension(source: Path) -> str:
    if source.suffix.lower() in {".wmv", ".avi"}:
        return ".mp4"
    return source.suffix


def _output_name_for_item(item: ScanItem, settings: PlanSettings) -> str:
    source = Path(item.path)
    custom_name = (settings.output_names or {}).get(item.path, "").strip()
    if not custom_name:
        recommendation = (settings.analysis_recommendations or {}).get(item.path) or {}
        codec_suffix = "hevc" if recommendation.get("recommended_encoder") in {ENCODER_NVENC, ENCODER_LIBX265} else "av1"
        return _codec_name(source, codec_suffix)

    candidate = Path(custom_name)
    if candidate.name != custom_name or candidate.name in {"", ".", ".."}:
        raise OutputPathError("Output name must be a filename, not a path")
    if any(part == ".." for part in candidate.parts):
        raise OutputPathError("Output name cannot contain parent directory segments")
    if not candidate.suffix:
        return f"{candidate.name}{_output_extension(source)}"
    return candidate.name
