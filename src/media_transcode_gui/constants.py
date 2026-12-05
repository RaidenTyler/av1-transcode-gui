from __future__ import annotations

import os
from pathlib import Path

SUPPORTED_EXTENSIONS = frozenset({".mkv", ".mp4", ".mov", ".wmv", ".avi"})
HEVC_CODECS = frozenset({"hevc", "h265", "h.265"})
AV1_CODECS = frozenset({"av1"})
TRANSCODE_OUTPUT_CODECS = HEVC_CODECS | AV1_CODECS

PRESET_EFFICIENT = "efficient"
PRESET_BALANCED = "balanced"
PRESET_QUALITY = "quality"
PRESETS = frozenset({PRESET_EFFICIENT, PRESET_BALANCED, PRESET_QUALITY})

OUTPUT_BESIDE = "beside_original"
OUTPUT_FOLDER = "output_folder"
OUTPUT_REPLACE = "replace_after_validation"
OUTPUT_MODES = frozenset({OUTPUT_BESIDE, OUTPUT_FOLDER, OUTPUT_REPLACE})

MIN_REPLACEMENT_SAVINGS_RATIO = 0.20


def default_state_dir() -> Path:
    if os.environ.get("MEDIA_TRANSCODE_STATE_DIR"):
        return Path(os.environ["MEDIA_TRANSCODE_STATE_DIR"]).expanduser()
    return Path("~/.local/state/media-transcode-gui").expanduser()
