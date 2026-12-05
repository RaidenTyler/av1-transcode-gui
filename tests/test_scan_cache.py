from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from media_transcode_gui.models import VideoProbe
from media_transcode_gui.scan_cache import ScanCacheStore
from media_transcode_gui.scan_filters import ScanFilters


class ScanCacheTest(unittest.TestCase):
    def test_folder_scan_reuses_cached_probe_results(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp) / "movies"
            root.mkdir()
            movie = root / "movie.mp4"
            movie.write_bytes(b"video")
            calls = []
            store = ScanCacheStore(Path(temp) / "state" / "cache.json")

            first = store.scan(
                [root],
                include_subfolders=False,
                skip_hevc=True,
                filters=None,
                probe=probe_counter(calls),
            )
            second = store.scan(
                [root],
                include_subfolders=False,
                skip_hevc=True,
                filters=None,
                probe=probe_counter(calls),
            )

        self.assertEqual(len(first.items), 1)
        self.assertEqual(len(second.items), 1)
        self.assertEqual(calls, [str(movie)])

    def test_cached_scan_applies_new_filters_without_reprobing(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp) / "movies"
            root.mkdir()
            movie = root / "movie.mp4"
            movie.write_bytes(b"video")
            calls = []
            store = ScanCacheStore(Path(temp) / "state" / "cache.json")
            store.scan(
                [root],
                include_subfolders=False,
                skip_hevc=True,
                filters=None,
                probe=probe_counter(calls),
            )

            result = store.scan(
                [root],
                include_subfolders=False,
                skip_hevc=True,
                filters=ScanFilters(min_size_bytes=10),
                probe=probe_counter(calls),
            )

        self.assertEqual(result.items, [])
        self.assertEqual(result.filter_summary["excluded"], 1)
        self.assertEqual(calls, [str(movie)])

    def test_changed_file_is_reprobed_without_reprobing_unchanged_files(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp) / "movies"
            root.mkdir()
            movie = root / "movie.mp4"
            other = root / "other.mp4"
            movie.write_bytes(b"video")
            other.write_bytes(b"other video")
            calls = []
            store = ScanCacheStore(Path(temp) / "state" / "cache.json")
            store.scan(
                [root],
                include_subfolders=False,
                skip_hevc=True,
                filters=None,
                probe=probe_counter(calls),
            )
            movie.write_bytes(b"different video")

            result = store.scan(
                [root],
                include_subfolders=False,
                skip_hevc=True,
                filters=None,
                probe=probe_counter(calls),
            )

        self.assertEqual(len(result.items), 2)
        self.assertEqual(calls, [str(movie), str(other), str(movie)])

    def test_new_file_is_probed_without_reprobing_cached_files(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp) / "movies"
            root.mkdir()
            movie = root / "movie.mp4"
            new_movie = root / "new.mp4"
            movie.write_bytes(b"video")
            calls = []
            store = ScanCacheStore(Path(temp) / "state" / "cache.json")
            store.scan(
                [root],
                include_subfolders=False,
                skip_hevc=True,
                filters=None,
                probe=probe_counter(calls),
            )
            new_movie.write_bytes(b"new video")

            result = store.scan(
                [root],
                include_subfolders=False,
                skip_hevc=True,
                filters=None,
                probe=probe_counter(calls),
            )

        self.assertEqual(len(result.items), 2)
        self.assertEqual(calls, [str(movie), str(new_movie)])

    def test_removed_file_drops_from_cached_result_without_reprobing(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp) / "movies"
            root.mkdir()
            movie = root / "movie.mp4"
            removed = root / "removed.mp4"
            movie.write_bytes(b"video")
            removed.write_bytes(b"removed video")
            calls = []
            store = ScanCacheStore(Path(temp) / "state" / "cache.json")
            store.scan(
                [root],
                include_subfolders=False,
                skip_hevc=True,
                filters=None,
                probe=probe_counter(calls),
            )
            removed.unlink()

            result = store.scan(
                [root],
                include_subfolders=False,
                skip_hevc=True,
                filters=None,
                probe=probe_counter(calls),
            )

        self.assertEqual([Path(item.path).name for item in result.items], ["movie.mp4"])
        self.assertEqual(calls, [str(movie), str(removed)])

    def test_folder_scan_ignores_images_without_probing(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp) / "movies"
            root.mkdir()
            movie = root / "movie.mp4"
            image = root / "cover.jpg"
            movie.write_bytes(b"video")
            image.write_bytes(b"jpeg-bytes")
            calls = []
            store = ScanCacheStore(Path(temp) / "state" / "cache.json")

            result = store.scan(
                [root],
                include_subfolders=False,
                skip_hevc=True,
                filters=None,
                probe=probe_counter(calls),
            )

        self.assertEqual([Path(item.path).name for item in result.items], ["movie.mp4"])
        self.assertEqual(calls, [str(movie)])

    def test_stale_non_video_cache_entries_are_dropped_without_probing(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp) / "movies"
            root.mkdir()
            movie = root / "movie.mp4"
            image = root / "cover.jpg"
            movie.write_bytes(b"video")
            image.write_bytes(b"jpeg-bytes")
            state = Path(temp) / "state"
            cache_path = state / "cache.json"
            state.mkdir()
            movie_stat = movie.stat()
            image_stat = image.stat()
            cache_path.write_text(
                json.dumps(
                    {
                        "entries": {
                            f"{root}|recursive=0": {
                                "root": str(root),
                                "include_subfolders": False,
                                "identities": [
                                    {
                                        "path": str(image),
                                        "size_bytes": image_stat.st_size,
                                        "mtime_ns": image_stat.st_mtime_ns,
                                    },
                                    {
                                        "path": str(movie),
                                        "size_bytes": movie_stat.st_size,
                                        "mtime_ns": movie_stat.st_mtime_ns,
                                    },
                                ],
                                "scan_result": {
                                    "input_paths": [str(root)],
                                    "include_subfolders": False,
                                    "skip_hevc": False,
                                    "items": [
                                        {
                                            "path": str(image),
                                            "root_path": str(root),
                                            "relative_path": image.name,
                                            "extension": ".jpg",
                                            "size_bytes": image_stat.st_size,
                                            "codec_name": None,
                                            "codec_label": None,
                                            "width": None,
                                            "height": None,
                                            "duration_seconds": None,
                                            "bit_rate": None,
                                            "action": "skip",
                                            "reason": "Unsupported file type",
                                            "errors": [],
                                        },
                                        {
                                            "path": str(movie),
                                            "root_path": str(root),
                                            "relative_path": movie.name,
                                            "extension": ".mp4",
                                            "size_bytes": movie_stat.st_size,
                                            "codec_name": "h264",
                                            "codec_label": "H.264",
                                            "width": 1920,
                                            "height": 1080,
                                            "duration_seconds": 10.0,
                                            "bit_rate": 8_000_000,
                                            "action": "convert",
                                            "reason": "Needs transcode",
                                            "errors": [],
                                        },
                                    ],
                                },
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            calls = []
            store = ScanCacheStore(cache_path)

            result = store.scan(
                [root],
                include_subfolders=False,
                skip_hevc=True,
                filters=None,
                probe=probe_counter(calls),
            )

        self.assertEqual([Path(item.path).name for item in result.items], ["movie.mp4"])
        self.assertEqual(calls, [])


def probe_counter(calls: list[str]):
    def probe(path: Path) -> VideoProbe:
        calls.append(str(path))
        return VideoProbe(
            codec_name="h264",
            codec_label="H.264",
            width=1920,
            height=1080,
            duration_seconds=60.0,
            bit_rate=1_000_000,
            size_bytes=path.stat().st_size,
        )

    return probe


if __name__ == "__main__":
    unittest.main()
