from __future__ import annotations

import subprocess
from dataclasses import dataclass, replace
from pathlib import Path

from .constants import PRESET_BALANCED, PRESET_EFFICIENT, PRESET_QUALITY
from .models import PlanJob

ENCODER_NVENC = "hevc_nvenc"
ENCODER_AV1_NVENC = "av1_nvenc"
ENCODER_LIBX265 = "libx265"
ENCODERS = frozenset({ENCODER_NVENC, ENCODER_AV1_NVENC, ENCODER_LIBX265})


@dataclass(frozen=True)
class VideoPreset:
    quality_value: int
    nvenc_preset: str
    x265_preset: str
    pixel_format: str = "yuv420p"
    av1_nvenc_preset: str = "p7"


def preset_for_job(preset: str, height: int | None) -> VideoPreset:
    effective_height = height or 1080
    if preset == PRESET_EFFICIENT:
        if effective_height >= 2160:
            return VideoPreset(quality_value=30, nvenc_preset="p5", x265_preset="medium")
        if effective_height <= 720:
            return VideoPreset(quality_value=26, nvenc_preset="p5", x265_preset="medium")
        return VideoPreset(quality_value=28, nvenc_preset="p5", x265_preset="medium")
    if preset == PRESET_BALANCED:
        if effective_height >= 2160:
            return VideoPreset(quality_value=26, nvenc_preset="p5", x265_preset="medium")
        if effective_height <= 720:
            return VideoPreset(quality_value=24, nvenc_preset="p5", x265_preset="medium")
        return VideoPreset(quality_value=26, nvenc_preset="p5", x265_preset="medium")
    if preset == PRESET_QUALITY:
        if effective_height >= 2160:
            return VideoPreset(quality_value=24, nvenc_preset="p6", x265_preset="slow")
        return VideoPreset(quality_value=22, nvenc_preset="p6", x265_preset="slow")
    raise ValueError(f"Unsupported preset: {preset}")


def resolve_encoder(encoder: str, *, ffmpeg_bin: str = "ffmpeg") -> str:
    del ffmpeg_bin
    if encoder not in ENCODERS:
        raise ValueError(f"Unsupported encoder: {encoder}")
    return encoder


def available_encoders(ffmpeg_bin: str = "ffmpeg") -> set[str]:
    try:
        completed = subprocess.run(
            [ffmpeg_bin, "-hide_banner", "-encoders"],
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return set()
    if completed.returncode != 0:
        return set()
    return {
        encoder
        for encoder in (ENCODER_NVENC, ENCODER_AV1_NVENC, ENCODER_LIBX265)
        if encoder in completed.stdout
    }


def build_ffmpeg_command(
    job: PlanJob,
    *,
    encoder: str,
    ffmpeg_bin: str = "ffmpeg",
) -> list[str]:
    preset = preset_for_job(job.preset, job.height)
    if job.quality_value is not None:
        preset = replace(preset, quality_value=job.quality_value)
    output_path = Path(job.output_path)
    command = [
        ffmpeg_bin,
        "-hide_banner",
        "-nostdin",
        "-n",
        "-progress",
        "pipe:1",
        "-nostats",
        "-i",
        job.source_path,
        "-map",
        "0:v:0",
        "-map",
        "0:a?",
        "-map",
        "0:s?",
        "-map",
        "0:t?",
        "-c",
        "copy",
    ]
    selected_encoder = job.encoder or encoder
    command.extend(video_encoder_args(selected_encoder, preset))
    if output_path.suffix.lower() == ".mp4":
        command.extend(mp4_audio_args(job.audio_codecs))
    if selected_encoder == ENCODER_NVENC and output_path.suffix.lower() in {".mp4", ".mov"}:
        command.extend(["-tag:v", "hvc1"])
    command.append(str(output_path))
    return command


MP4_COPY_SAFE_AUDIO_CODECS = frozenset({"aac", "alac", "ac3", "eac3", "mp3"})


def mp4_audio_args(audio_codecs: tuple[str, ...] | None) -> list[str]:
    # Legacy plans do not identify their audio streams. Preserve the old safe
    # fallback until the source is rescanned instead of risking a mux failure.
    if audio_codecs is None:
        return ["-c:a", "aac", "-b:a", "192k"]

    args: list[str] = []
    for stream_index, codec in enumerate(audio_codecs):
        if codec.lower() in MP4_COPY_SAFE_AUDIO_CODECS:
            continue
        args.extend(
            [
                f"-c:a:{stream_index}",
                "aac",
                f"-b:a:{stream_index}",
                "192k",
            ]
        )
    return args


def video_encoder_args(encoder: str, preset: VideoPreset) -> list[str]:
    if encoder == ENCODER_NVENC:
        args = [
            "-c:v",
            "hevc_nvenc",
            "-preset",
            preset.nvenc_preset,
            "-tune",
            "hq",
            "-rc",
            "vbr",
            "-cq",
            str(preset.quality_value),
            "-b:v",
            "0",
            "-rc-lookahead",
            "32",
            "-spatial-aq",
            "1",
            "-temporal-aq",
            "1",
            "-aq-strength",
            "8",
            "-pix_fmt",
            preset.pixel_format,
        ]
        return args
    if encoder == ENCODER_AV1_NVENC:
        args = [
            "-c:v",
            "av1_nvenc",
            "-preset",
            preset.av1_nvenc_preset,
            "-tune",
            "hq",
            "-rc",
            "vbr",
            "-cq",
            str(preset.quality_value),
            "-b:v",
            "0",
            "-rc-lookahead",
            "32",
            "-spatial-aq",
            "1",
            "-temporal-aq",
            "1",
            "-aq-strength",
            "8",
            "-pix_fmt",
            preset.pixel_format,
        ]
        return args
    if encoder == ENCODER_LIBX265:
        args = [
            "-c:v",
            "libx265",
            "-preset",
            preset.x265_preset,
            "-crf",
            str(preset.quality_value),
            "-pix_fmt",
            preset.pixel_format,
        ]
        return args
    raise ValueError(f"Unsupported encoder: {encoder}")
