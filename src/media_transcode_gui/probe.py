from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from .models import VideoProbe


class ProbeError(RuntimeError):
    pass


def probe_file(path: str | Path, ffprobe_bin: str = "ffprobe") -> VideoProbe:
    source = Path(path)
    command = [
        ffprobe_bin,
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(source),
    ]
    completed = subprocess.run(
        command,
        check=False,
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        message = completed.stderr.strip() or "ffprobe failed"
        raise ProbeError(message)
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise ProbeError(f"ffprobe returned invalid JSON: {exc}") from exc
    return parse_ffprobe_payload(payload, source)


def parse_ffprobe_payload(payload: dict[str, Any], source: str | Path) -> VideoProbe:
    source_path = Path(source)
    streams = payload.get("streams") or []
    video_stream = next(
        (stream for stream in streams if stream.get("codec_type") == "video"),
        None,
    )
    if not video_stream:
        raise ProbeError("No video stream found")

    format_data = payload.get("format") or {}
    size_bytes = _int_or_none(format_data.get("size"))
    if size_bytes is None:
        try:
            size_bytes = source_path.stat().st_size
        except OSError:
            size_bytes = 0

    codec_name = str(video_stream.get("codec_name") or "unknown").lower()
    audio_codecs = tuple(
        str(stream.get("codec_name") or "unknown").lower()
        for stream in streams
        if stream.get("codec_type") == "audio"
    )
    return VideoProbe(
        codec_name=codec_name,
        codec_label=codec_label(codec_name, video_stream),
        width=_int_or_none(video_stream.get("width")),
        height=_int_or_none(video_stream.get("height")),
        duration_seconds=_float_or_none(
            video_stream.get("duration") or format_data.get("duration")
        ),
        bit_rate=_int_or_none(video_stream.get("bit_rate") or format_data.get("bit_rate")),
        size_bytes=size_bytes,
        audio_codecs=audio_codecs,
    )


def codec_label(codec_name: str, stream: dict[str, Any] | None = None) -> str:
    profile = ""
    if stream:
        profile = str(stream.get("profile") or "").strip()
    labels = {
        "h264": "H.264",
        "hevc": "HEVC",
        "h265": "HEVC",
        "mpeg4": "MPEG-4",
        "prores": "ProRes",
        "wmv3": "WMV3",
    }
    label = labels.get(codec_name.lower(), codec_name.upper())
    if codec_name.lower() == "hevc" and profile:
        return f"{label} ({profile})"
    return label


def _int_or_none(value: Any) -> int | None:
    if value in (None, "N/A", ""):
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _float_or_none(value: Any) -> float | None:
    if value in (None, "N/A", ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
