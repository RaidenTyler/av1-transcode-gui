from __future__ import annotations

import hashlib
import json
import math
import random
import re
import shutil
import subprocess
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from uuid import uuid4

from .analysis import SampleWindow, encode_sample_window, source_fps_filter
from .constants import default_state_dir
from .models import ScanItem


class ComparePreviewError(ValueError):
    pass


COMPARE_MODE_AB_LOOP = "ab_loop"
COMPARE_MODE_SIDE_BY_SIDE = "side_by_side"
COMPARE_PREVIEW_MODES = {COMPARE_MODE_AB_LOOP, COMPARE_MODE_SIDE_BY_SIDE}
COMPARE_PREVIEW_VERSION = 4
COMPARE_PREVIEW_CRF = "16"
COMPARE_PREVIEW_KEYFRAMES = "expr:gte(t,n_forced*0.5)"


@dataclass(frozen=True)
class WindowPreview:
    path: str
    window_index: int
    source_start: float
    half_duration: float
    reveal: dict[str, str] | None = None
    reused: bool = False

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "path": self.path,
            "window_index": self.window_index,
            "source_start": round(self.source_start, 3),
            "half_duration": self.half_duration,
            "reused": self.reused,
        }
        if self.reveal is not None:
            payload["reveal"] = self.reveal
        return payload


@dataclass(frozen=True)
class ComparePreviewResult:
    mode: str
    previews: list[WindowPreview]
    reused: bool = False

    @property
    def path(self) -> str:
        return self.previews[0].path if self.previews else ""

    def to_dict(self) -> dict[str, object]:
        return {
            "path": self.path,
            "mode": self.mode,
            "previews": [preview.to_dict() for preview in self.previews],
            "reused": self.reused,
        }


def build_compare_preview(
    item: ScanItem,
    *,
    windows: list[SampleWindow],
    quality_value: int,
    encoder: str,
    state_dir: str | Path | None = None,
    sample_window_encoder=encode_sample_window,
    runner=subprocess.run,
    ffmpeg_bin: str = "ffmpeg",
    mode: str = COMPARE_MODE_AB_LOOP,
) -> ComparePreviewResult:
    if mode not in COMPARE_PREVIEW_MODES:
        raise ComparePreviewError(f"Unsupported compare preview mode: {mode}")
    if not windows:
        raise ComparePreviewError("Analyze this file before comparing samples")
    source = Path(item.path).expanduser()
    if not source.exists():
        raise ComparePreviewError("Source file does not exist")

    compare_dir = (Path(state_dir).expanduser() if state_dir else default_state_dir()) / "compare-previews"
    compare_dir.mkdir(parents=True, exist_ok=True)
    frame_rate = compare_preview_frame_rate(item.path)
    temp_dir = compare_dir / f"tmp-{uuid4().hex[:12]}"
    temp_dir.mkdir(parents=True, exist_ok=False)
    previews: list[WindowPreview] = []
    try:
        for window_index, window in enumerate(windows):
            output_path = compare_preview_path(
                compare_dir,
                item,
                [window],
                quality_value,
                encoder,
                frame_rate=frame_rate,
                mode=mode,
                window_index=window_index,
            )
            digest = compare_preview_digest(
                item,
                [window],
                quality_value,
                encoder,
                frame_rate=frame_rate,
                mode=mode,
                window_index=window_index,
            )
            reveal = ab_loop_reveal(digest) if mode == COMPARE_MODE_AB_LOOP else None
            half_duration = rendered_half_duration(window, frame_rate)
            if output_path.exists() and output_path.stat().st_size > 0:
                if reveal is not None:
                    write_reveal_sidecar(output_path, reveal)
                previews.append(
                    WindowPreview(
                        path=str(output_path),
                        window_index=window_index,
                        source_start=window.start_seconds,
                        half_duration=half_duration,
                        reveal=reveal,
                        reused=True,
                    )
                )
                continue

            encoded_path = temp_dir / f"encoded-{window_index}.mkv"
            try:
                sample_window_encoder(item, window, quality_value, encoded_path, encoder)
            except (OSError, RuntimeError, ValueError) as exc:
                raise ComparePreviewError(str(exc)) from exc

            if mode == COMPARE_MODE_SIDE_BY_SIDE:
                final_temp_path = temp_dir / f"preview-{window_index}.mp4"
                command = build_compare_segment_ffmpeg_command(
                    item,
                    window=window,
                    encoded_path=encoded_path,
                    output_path=final_temp_path,
                    ffmpeg_bin=ffmpeg_bin,
                    frame_rate=frame_rate,
                )
                run_ffmpeg(command, final_temp_path, runner, "ffmpeg could not build a compare segment")
            else:
                half_paths: list[Path] = []
                assert reveal is not None
                for half_position, kind in enumerate((reveal["first_half"], reveal["second_half"])):
                    segment_path = temp_dir / f"ab-{window_index}-{half_position}-{kind}.mp4"
                    command = build_ab_loop_half_ffmpeg_command(
                        item,
                        window=window,
                        kind=kind,
                        encoded_path=encoded_path,
                        output_path=segment_path,
                        ffmpeg_bin=ffmpeg_bin,
                        frame_rate=frame_rate,
                    )
                    run_ffmpeg(command, segment_path, runner, "ffmpeg could not build a compare segment")
                    half_paths.append(segment_path)
                list_path = temp_dir / f"segments-{window_index}.txt"
                list_path.write_text(
                    "".join(concat_file_line(path) for path in half_paths),
                    encoding="utf-8",
                )
                final_temp_path = temp_dir / f"preview-{window_index}.mp4"
                command = build_concat_ffmpeg_command(
                    list_path=list_path,
                    output_path=final_temp_path,
                    ffmpeg_bin=ffmpeg_bin,
                    frame_rate=frame_rate,
                )
                run_ffmpeg(command, final_temp_path, runner, "ffmpeg could not stitch compare samples")

            final_temp_path.replace(output_path)
            if reveal is not None:
                write_reveal_sidecar(output_path, reveal)
            previews.append(
                WindowPreview(
                    path=str(output_path),
                    window_index=window_index,
                    source_start=window.start_seconds,
                    half_duration=half_duration,
                    reveal=reveal,
                    reused=False,
                )
            )
        return ComparePreviewResult(
            mode=mode,
            previews=previews,
            reused=all(preview.reused for preview in previews),
        )
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def run_ffmpeg(command: list[str], output_path: Path, runner, fallback_error: str) -> None:
    try:
        completed = runner(command, check=False, capture_output=True, text=True)
    except OSError as exc:
        raise ComparePreviewError(f"ffmpeg could not start: {exc}") from exc
    if completed.returncode != 0 or not output_path.exists():
        detail = completed.stderr.strip() or fallback_error
        raise ComparePreviewError(detail)


def ab_loop_reveal(digest: str) -> dict[str, str]:
    seed = int(digest[:8], 16)
    rng = random.Random(seed)
    first_half = "source" if rng.random() < 0.5 else "encoded"
    second_half = "encoded" if first_half == "source" else "source"
    return {
        "first_half": first_half,
        "second_half": second_half,
    }


def rendered_half_duration(window: SampleWindow, frame_rate: str | None) -> float:
    fps = parse_frame_rate(frame_rate)
    if fps is None:
        return window.duration_seconds
    frame_count = max(1, math.floor(window.duration_seconds * fps + 0.5))
    return frame_count / fps


def parse_frame_rate(value: str | None) -> float | None:
    if not value:
        return None
    try:
        rate = Fraction(value)
    except (ValueError, ZeroDivisionError):
        return None
    if rate <= 0:
        return None
    return float(rate)


def write_reveal_sidecar(output_path: Path, reveal: dict[str, object]) -> None:
    output_path.with_suffix(".json").write_text(
        json.dumps(reveal, indent=2),
        encoding="utf-8",
    )


def compare_preview_path(
    compare_dir: Path,
    item: ScanItem,
    windows: list[SampleWindow],
    quality_value: int,
    encoder: str,
    frame_rate: str | None = None,
    mode: str = COMPARE_MODE_AB_LOOP,
    window_index: int = 0,
) -> Path:
    digest = compare_preview_digest(
        item,
        windows,
        quality_value,
        encoder,
        frame_rate=frame_rate,
        mode=mode,
        window_index=window_index,
    )
    stem = safe_filename(Path(item.path).expanduser().stem)[:56] or "sample"
    return compare_dir / f"{stem}-{encoder}-cq{int(quality_value)}-{mode}-w{window_index}-{digest}.mp4"


def compare_preview_digest(
    item: ScanItem,
    windows: list[SampleWindow],
    quality_value: int,
    encoder: str,
    *,
    frame_rate: str | None = None,
    mode: str = COMPARE_MODE_AB_LOOP,
    window_index: int = 0,
) -> str:
    source = Path(item.path).expanduser()
    stat_payload: dict[str, object] = {"size": item.size_bytes}
    try:
        source_stat = source.stat()
        stat_payload = {
            "size": source_stat.st_size,
            "mtime_ns": source_stat.st_mtime_ns,
        }
    except OSError:
        pass
    fingerprint = {
        "version": COMPARE_PREVIEW_VERSION,
        "mode": mode,
        "window_index": int(window_index),
        "source_path": str(source.resolve(strict=False)),
        "source": stat_payload,
        "quality_value": int(quality_value),
        "encoder": encoder,
        "frame_rate": frame_rate,
        "windows": [window.to_dict() for window in windows],
    }
    return hashlib.sha256(json.dumps(fingerprint, sort_keys=True).encode("utf-8")).hexdigest()[:20]


def build_compare_segment_ffmpeg_command(
    item: ScanItem,
    *,
    window: SampleWindow,
    encoded_path: Path,
    output_path: Path,
    ffmpeg_bin: str = "ffmpeg",
    frame_rate: str | None = None,
) -> list[str]:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    left_filter = compare_normalize_filter(frame_rate)
    right_filter = compare_normalize_filter(frame_rate)
    filter_complex = (
        f"[0:v]{left_filter}[left];"
        f"[1:v]{right_filter}[right];"
        "[left][right]hstack=inputs=2:shortest=1,format=yuv420p[v]"
    )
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
        "-i",
        str(encoded_path),
        "-filter_complex",
        filter_complex,
        "-map",
        "[v]",
        "-an",
        "-fps_mode",
        "cfr",
    ]
    if frame_rate:
        command.extend(["-r", frame_rate])
    command.extend(preview_encode_args())
    command.extend([
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        COMPARE_PREVIEW_CRF,
        "-movflags",
        "+faststart",
        str(output_path),
    ])
    return command


def build_ab_loop_half_ffmpeg_command(
    item: ScanItem,
    *,
    window: SampleWindow,
    kind: str,
    encoded_path: Path,
    output_path: Path,
    ffmpeg_bin: str = "ffmpeg",
    frame_rate: str | None = None,
) -> list[str]:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if kind not in {"source", "encoded"}:
        raise ComparePreviewError(f"Unsupported A/B preview half: {kind}")
    input_path = item.path if kind == "source" else str(encoded_path)
    start_seconds = window.start_seconds if kind == "source" else 0.0
    command = [
        ffmpeg_bin,
        "-hide_banner",
        "-nostdin",
        "-y",
        "-ss",
        f"{start_seconds:.3f}",
        "-t",
        f"{window.duration_seconds:.3f}",
        "-i",
        input_path,
        "-filter_complex",
        f"[0:v]{compare_normalize_filter(frame_rate)}[v]",
        "-map",
        "[v]",
        "-an",
        "-fps_mode",
        "cfr",
    ]
    if frame_rate:
        command.extend(["-r", frame_rate])
    command.extend(preview_encode_args())
    command.extend([
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        COMPARE_PREVIEW_CRF,
        "-movflags",
        "+faststart",
        str(output_path),
    ])
    return command


def build_concat_ffmpeg_command(
    *,
    list_path: Path,
    output_path: Path,
    ffmpeg_bin: str = "ffmpeg",
    frame_rate: str | None = None,
) -> list[str]:
    command = [
        ffmpeg_bin,
        "-hide_banner",
        "-nostdin",
        "-y",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(list_path),
        "-fflags",
        "+genpts",
        "-fps_mode",
        "cfr",
    ]
    if frame_rate:
        command.extend(["-r", frame_rate])
    command.extend(preview_encode_args())
    command.extend([
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        COMPARE_PREVIEW_CRF,
        "-an",
        "-movflags",
        "+faststart",
        str(output_path),
    ])
    return command


def preview_encode_args() -> list[str]:
    return ["-force_key_frames", COMPARE_PREVIEW_KEYFRAMES]


def compare_normalize_filter(frame_rate: str | None = None) -> str:
    fps_filter = f"fps={frame_rate}," if frame_rate else ""
    return (
        "settb=AVTB,setpts=PTS-STARTPTS,"
        f"{fps_filter}"
        "scale=w=-2:h='min(1080,ih)':flags=bicubic,"
        "setsar=1,format=yuv420p"
    )


def concat_file_line(path: Path) -> str:
    escaped = str(path.resolve(strict=False)).replace("'", "'\\''")
    return f"file '{escaped}'\n"


def safe_filename(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", value).strip(".-")


def compare_preview_frame_rate(path: str) -> str | None:
    fps_filter = source_fps_filter(path)
    if not fps_filter.startswith("fps="):
        return None
    return fps_filter.removeprefix("fps=")
