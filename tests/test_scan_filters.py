from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from media_transcode_gui.models import VideoProbe
from media_transcode_gui.scan import scan_paths
from media_transcode_gui.scan_filters import ScanFilters


class ScanFilterTest(unittest.TestCase):
    def test_max_size_excludes_large_files_before_probe(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            small = root / "small.mp4"
            large = root / "large.mp4"
            small.write_bytes(b"x" * 100)
            large.write_bytes(b"x" * 500)

            result = scan_paths(
                [root],
                probe=fake_probe,
                filters=ScanFilters(max_size_bytes=200),
            )

        names = {Path(item.path).name for item in result.items}
        self.assertEqual(names, {"small.mp4"})
        self.assertEqual(result.filter_summary["excluded"], 1)

    def test_resolution_buckets_filter_after_probe(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            hd = root / "hd.mp4"
            uhd = root / "uhd.mp4"
            hd.write_bytes(b"hd")
            uhd.write_bytes(b"uhd")

            result = scan_paths(
                [root],
                probe=lambda path: fake_probe_for_resolution(path),
                filters=ScanFilters(resolution_buckets=frozenset({"1080"})),
            )

        names = {Path(item.path).name for item in result.items}
        self.assertEqual(names, {"hd.mp4"})

    def test_extension_filter_limits_supported_types(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            mp4 = root / "movie.mp4"
            mkv = root / "movie.mkv"
            mp4.write_bytes(b"h264")
            mkv.write_bytes(b"h264")

            result = scan_paths(
                [root],
                probe=fake_probe,
                filters=ScanFilters(extensions=frozenset({".mp4"})),
            )

        names = {Path(item.path).name for item in result.items}
        self.assertEqual(names, {"movie.mp4"})

    def test_extension_filter_normalizes_case(self) -> None:
        filters = ScanFilters.from_dict({"extensions": ["MP4"]})

        self.assertIsNotNone(filters)
        assert filters is not None
        self.assertTrue(filters.matches_extension(".mp4"))

    def test_convert_only_hides_skips(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            h264 = root / "movie.mp4"
            hevc = root / "already.mkv"
            h264.write_bytes(b"h264")
            hevc.write_bytes(b"hevc")

            result = scan_paths(
                [root],
                probe=fake_probe,
                filters=ScanFilters(convert_only=True),
            )

        self.assertEqual(len(result.items), 1)
        self.assertEqual(Path(result.items[0].path).name, "movie.mp4")

    def test_min_size_per_minute_filter_uses_duration_ratio(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            short = root / "short.mp4"
            long = root / "long.mp4"
            short.write_bytes(b"x" * 100)
            long.write_bytes(b"x" * 100)

            result = scan_paths(
                [root],
                probe=lambda path: fake_probe_for_duration(path),
                filters=ScanFilters(min_size_per_minute_mib=0.00008),
            )

        names = {Path(item.path).name for item in result.items}
        self.assertEqual(names, {"short.mp4"})


def fake_probe(path: Path) -> VideoProbe:
    codec = "hevc" if path.name.startswith("already") else "h264"
    return VideoProbe(
        codec_name=codec,
        codec_label="HEVC" if codec == "hevc" else "H.264",
        width=1920,
        height=1080,
        duration_seconds=10.0,
        bit_rate=8_000_000,
        size_bytes=path.stat().st_size,
    )


def fake_probe_for_duration(path: Path) -> VideoProbe:
    duration = 60.0 if path.name.startswith("short") else 600.0
    return VideoProbe(
        codec_name="h264",
        codec_label="H.264",
        width=1920,
        height=1080,
        duration_seconds=duration,
        bit_rate=8_000_000,
        size_bytes=path.stat().st_size,
    )


def fake_probe_for_resolution(path: Path) -> VideoProbe:
    if path.name.startswith("uhd"):
        width, height = 3840, 2160
    else:
        width, height = 1920, 1080
    return VideoProbe(
        codec_name="h264",
        codec_label="H.264",
        width=width,
        height=height,
        duration_seconds=10.0,
        bit_rate=8_000_000,
        size_bytes=path.stat().st_size,
    )


if __name__ == "__main__":
    unittest.main()
