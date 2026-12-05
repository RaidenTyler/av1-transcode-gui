"""Optional path guards for destructive cleanup/replace.

Default: **allow** cleanup on your real library.

Opt-in protection for automated/fixture runs:
  MEDIA_TRANSCODE_PROTECT_LIBRARY=1
blocks cleanup when a path matches protected markers (default: a folder named "Protected Library").
Override markers with MEDIA_TRANSCODE_PROTECTED_PATH_MARKERS (pipe-separated).
"""

from __future__ import annotations

import os
from pathlib import Path

DEFAULT_PROTECTED_MARKERS = (
    "/Protected Library/",
    "/Protected Library",
    "\\Protected Library\\",
    "\\Protected Library",
)


def library_protection_enabled() -> bool:
    return os.environ.get("MEDIA_TRANSCODE_PROTECT_LIBRARY", "").strip() in {
        "1",
        "true",
        "TRUE",
        "yes",
        "YES",
    }


def is_protected_library_path(path: str | Path | None) -> bool:
    if path is None or not library_protection_enabled():
        return False
    text = str(Path(str(path)).expanduser())
    markers = os.environ.get("MEDIA_TRANSCODE_PROTECTED_PATH_MARKERS")
    if markers:
        parts = tuple(part for part in markers.split("|") if part)
    else:
        parts = DEFAULT_PROTECTED_MARKERS
    return any(marker in text for marker in parts)


def cleanup_path_refusal(*paths: str | Path | None) -> str | None:
    for path in paths:
        if is_protected_library_path(path):
            return (
                "Cleanup blocked: MEDIA_TRANSCODE_PROTECT_LIBRARY is enabled and "
                "this path matches a protected library marker. Unset the env var "
                "for normal library replace, or use fixture media in tests."
            )
    return None
