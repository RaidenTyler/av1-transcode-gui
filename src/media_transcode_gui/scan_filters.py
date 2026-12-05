from __future__ import annotations

from dataclasses import dataclass

from .constants import SUPPORTED_EXTENSIONS
from .models import ScanItem

RESOLUTION_720 = "720"
RESOLUTION_1080 = "1080"
RESOLUTION_4K = "4k"
RESOLUTION_UNKNOWN = "unknown"
RESOLUTION_BUCKETS = frozenset(
    {RESOLUTION_720, RESOLUTION_1080, RESOLUTION_4K, RESOLUTION_UNKNOWN},
)


@dataclass(frozen=True)
class ScanFilters:
    max_size_bytes: int | None = None
    min_size_bytes: int | None = None
    min_size_per_minute_mib: float | None = None
    resolution_buckets: frozenset[str] = frozenset()
    extensions: frozenset[str] = frozenset()
    convert_only: bool = False

    @classmethod
    def from_dict(cls, data: dict | None) -> ScanFilters | None:
        if not data:
            return None
        buckets = data.get("resolution_buckets") or []
        normalized_buckets = {
            str(bucket).lower()
            for bucket in buckets
            if str(bucket).lower() in RESOLUTION_BUCKETS
        }
        extensions = data.get("extensions") or []
        normalized_extensions = {
            normalized_extension
            for extension in extensions
            for normalized_extension in [
                (str(extension) if str(extension).startswith(".") else f".{extension}").lower()
            ]
            if normalized_extension in SUPPORTED_EXTENSIONS
        }
        max_size = data.get("max_size_bytes")
        min_size = data.get("min_size_bytes")
        min_size_per_minute = data.get("min_size_per_minute_mib")
        return cls(
            max_size_bytes=_optional_positive_int(max_size),
            min_size_bytes=_optional_positive_int(min_size),
            min_size_per_minute_mib=_optional_positive_float(min_size_per_minute),
            resolution_buckets=frozenset(normalized_buckets),
            extensions=frozenset(normalized_extensions),
            convert_only=bool(data.get("convert_only", False)),
        )

    def to_dict(self) -> dict:
        return {
            "max_size_bytes": self.max_size_bytes,
            "min_size_bytes": self.min_size_bytes,
            "min_size_per_minute_mib": self.min_size_per_minute_mib,
            "resolution_buckets": sorted(self.resolution_buckets),
            "extensions": sorted(self.extensions),
            "convert_only": self.convert_only,
        }

    def active(self) -> bool:
        return bool(
            self.max_size_bytes is not None
            or self.min_size_bytes is not None
            or self.min_size_per_minute_mib is not None
            or self.resolution_buckets
            or self.extensions
            or self.convert_only,
        )

    def matches_extension(self, extension: str) -> bool:
        if not self.extensions:
            return True
        return extension.lower() in self.extensions

    def matches_size(self, size_bytes: int) -> bool:
        if self.max_size_bytes is not None and size_bytes > self.max_size_bytes:
            return False
        if self.min_size_bytes is not None and size_bytes < self.min_size_bytes:
            return False
        return True

    def matches_resolution(self, height: int | None) -> bool:
        if not self.resolution_buckets:
            return True
        bucket = resolution_bucket_for_height(height)
        return bucket in self.resolution_buckets

    def matches_size_per_minute(self, item: ScanItem) -> bool:
        if self.min_size_per_minute_mib is None:
            return True
        if item.size_per_minute_mib is None:
            return False
        return item.size_per_minute_mib >= self.min_size_per_minute_mib

    def matches_item(self, item: ScanItem) -> bool:
        if not self.matches_extension(item.extension):
            return False
        if not self.matches_size(item.size_bytes):
            return False
        if not self.matches_size_per_minute(item):
            return False
        if not self.matches_resolution(item.height):
            return False
        if self.convert_only and item.action != "convert":
            return False
        return True


def _optional_positive_int(value: object) -> int | None:
    if value in (None, ""):
        return None
    parsed = int(value)
    if parsed <= 0:
        return None
    return parsed


def _optional_positive_float(value: object) -> float | None:
    if value in (None, ""):
        return None
    parsed = float(value)
    if parsed <= 0:
        return None
    return parsed


def resolution_bucket_for_height(height: int | None) -> str:
    if height is None:
        return RESOLUTION_UNKNOWN
    if height <= 720:
        return RESOLUTION_720
    if height >= 2160:
        return RESOLUTION_4K
    return RESOLUTION_1080
