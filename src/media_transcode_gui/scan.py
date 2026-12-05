from __future__ import annotations

from collections.abc import Callable, Iterable
from pathlib import Path

from .constants import AV1_CODECS, HEVC_CODECS, SUPPORTED_EXTENSIONS
from .models import ScanItem, ScanResult, VideoProbe
from .inventory import normalize_path_identity
from .probe import ProbeError, probe_file
from .scan_filters import ScanFilters

ProbeFn = Callable[[Path], VideoProbe]
ProgressCallback = Callable[[dict[str, int | str]], None]
CancelCheck = Callable[[], bool]


class ScanCanceled(RuntimeError):
    pass


def scan_paths(
    input_paths: Iterable[str | Path],
    *,
    include_subfolders: bool = False,
    skip_hevc: bool = True,
    skip_av1: bool = True,
    filters: ScanFilters | None = None,
    probe: ProbeFn = probe_file,
    progress_callback: ProgressCallback | None = None,
    should_cancel: CancelCheck | None = None,
) -> ScanResult:
    paths = [Path(normalize_path_identity(path)) for path in input_paths]
    items: list[ScanItem] = []
    excluded_count = 0
    entries: list[tuple[Path, Path, Path]] = []

    for entry in iter_input_files(paths, include_subfolders):
        _raise_if_canceled(should_cancel)
        entries.append(entry)
        _emit_progress(progress_callback, "discovering", len(entries), 0)

    total = len(entries)
    _emit_progress(progress_callback, "probing", 0, total)

    for done, (source, root_path, relative_path) in enumerate(entries, start=1):
        _raise_if_canceled(should_cancel)
        extension = source.suffix.lower()
        if extension and filters and filters.active() and not filters.matches_extension(extension):
            excluded_count += 1
            _emit_progress(progress_callback, "probing", done, total)
            continue
        if not source.exists():
            items.append(
                _item_for_error(
                    source,
                    root_path,
                    relative_path,
                    "Path does not exist",
                )
            )
            _emit_progress(progress_callback, "probing", done, total)
            continue
        if not source.is_file():
            _emit_progress(progress_callback, "probing", done, total)
            continue
        size_bytes = source.stat().st_size
        if filters and filters.active() and not filters.matches_size(size_bytes):
            excluded_count += 1
            _emit_progress(progress_callback, "probing", done, total)
            continue

        if extension and extension not in SUPPORTED_EXTENSIONS:
            item = ScanItem(
                path=str(source),
                root_path=str(root_path),
                relative_path=str(relative_path),
                extension=extension,
                size_bytes=size_bytes,
                codec_name=None,
                codec_label=None,
                width=None,
                height=None,
                duration_seconds=None,
                bit_rate=None,
                action="skip",
                reason="Unsupported file type",
            )
            if filters and filters.active() and not filters.matches_item(item):
                excluded_count += 1
                _emit_progress(progress_callback, "probing", done, total)
                continue
            items.append(item)
            _emit_progress(progress_callback, "probing", done, total)
            continue

        try:
            video = probe(source)
        except (OSError, ProbeError) as exc:
            items.append(_item_for_error(source, root_path, relative_path, str(exc)))
            _emit_progress(progress_callback, "probing", done, total)
            continue

        action = "convert"
        reason = "Needs transcode"
        codec_name = video.codec_name.lower()
        if skip_av1 and codec_name in AV1_CODECS:
            action = "skip"
            reason = "Already AV1"
        elif skip_hevc and codec_name in HEVC_CODECS:
            action = "skip"
            reason = "Already HEVC"

        item = ScanItem(
            path=str(source),
            root_path=str(root_path),
            relative_path=str(relative_path),
            extension=extension or ".mp4",
            size_bytes=video.size_bytes,
            codec_name=video.codec_name,
            codec_label=video.codec_label,
            width=video.width,
            height=video.height,
            duration_seconds=video.duration_seconds,
            bit_rate=video.bit_rate,
            action=action,
            reason=reason,
            audio_codecs=video.audio_codecs,
        )
        if filters and filters.active() and not filters.matches_item(item):
            excluded_count += 1
            _emit_progress(progress_callback, "probing", done, total)
            continue
        items.append(item)
        _emit_progress(progress_callback, "probing", done, total)

    items.sort(key=lambda item: item.path)
    filter_summary = None
    if filters and filters.active():
        filter_summary = {
            "excluded": excluded_count,
            "matched": len(items),
            "filters": filters.to_dict(),
        }
    return ScanResult(
        input_paths=[str(path) for path in paths],
        include_subfolders=include_subfolders,
        skip_hevc=skip_hevc,
        skip_av1=skip_av1,
        items=items,
        filters=filters.to_dict() if filters and filters.active() else None,
        filter_summary=filter_summary,
    )


def _raise_if_canceled(should_cancel: CancelCheck | None) -> None:
    if should_cancel and should_cancel():
        raise ScanCanceled("Scan canceled")


def _emit_progress(
    progress_callback: ProgressCallback | None,
    phase: str,
    done: int,
    total: int,
) -> None:
    if progress_callback:
        progress_callback({"phase": phase, "done": done, "total": total})


def is_video_extension(path: Path) -> bool:
    """True for known container extensions this app transcodes."""
    return path.suffix.lower() in SUPPORTED_EXTENSIONS


def iter_input_files(
    input_paths: Iterable[Path],
    include_subfolders: bool,
) -> Iterable[tuple[Path, Path, Path]]:
    for input_path in input_paths:
        path = input_path.expanduser()
        if not path.exists():
            yield path, path.parent, Path(path.name)
            continue
        if path.is_file():
            # Explicit file picks are kept even without a known extension so a
            # user-selected path still gets probed or reported.
            yield path, path.parent, Path(path.name)
            continue
        if not path.is_dir():
            continue

        files = path.rglob("*") if include_subfolders else path.iterdir()
        for child in files:
            # Folder walks only include video containers. Images and other
            # sidecar files must not enter discovery, probe, or scan cache.
            if child.is_file() and is_video_extension(child):
                yield child, path, child.relative_to(path)


def _item_for_error(
    source: Path,
    root_path: Path,
    relative_path: Path,
    message: str,
) -> ScanItem:
    size = source.stat().st_size if source.exists() and source.is_file() else 0
    return ScanItem(
        path=str(source),
        root_path=str(root_path),
        relative_path=str(relative_path),
        extension=source.suffix.lower(),
        size_bytes=size,
        codec_name=None,
        codec_label=None,
        width=None,
        height=None,
        duration_seconds=None,
        bit_rate=None,
        action="error",
        reason=message,
        errors=[message],
    )
