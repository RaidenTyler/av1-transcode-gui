from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from media_transcode_gui.models import VideoProbe
from media_transcode_gui.scan import ScanCanceled, scan_paths


class ScanTest(unittest.TestCase):
    def test_scan_converts_non_target_codec_and_skips_existing_target_codecs(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            h264 = root / "movie.mp4"
            hevc = root / "already.mkv"
            av1 = root / "already-av1.mp4"
            ignored = root / "notes.txt"
            image = root / "poster.jpg"
            h264.write_bytes(b"h264")
            hevc.write_bytes(b"hevc")
            av1.write_bytes(b"av1")
            ignored.write_text("nope", encoding="utf-8")
            image.write_bytes(b"jpeg")

            result = scan_paths([root], probe=fake_probe)

        by_name = {Path(item.path).name: item for item in result.items}
        self.assertEqual(by_name["movie.mp4"].action, "convert")
        self.assertEqual(by_name["movie.mp4"].reason, "Needs transcode")
        self.assertEqual(by_name["already.mkv"].action, "skip")
        self.assertEqual(by_name["already.mkv"].reason, "Already HEVC")
        self.assertEqual(by_name["already-av1.mp4"].action, "skip")
        self.assertEqual(by_name["already-av1.mp4"].reason, "Already AV1")
        self.assertNotIn("notes.txt", by_name)
        self.assertNotIn("poster.jpg", by_name)
        self.assertEqual(result.summary["convert"], 1)
        self.assertEqual(result.summary["skip"], 2)

    def test_recursive_scan_preserves_relative_path(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            nested = root / "shows" / "pilot.mp4"
            nested.parent.mkdir()
            nested.write_bytes(b"h264")

            result = scan_paths([root], include_subfolders=True, probe=fake_probe)

        self.assertEqual(len(result.items), 1)
        self.assertEqual(result.items[0].relative_path, "shows/pilot.mp4")
        self.assertEqual(result.items[0].root_path, str(root))

    def test_extensionless_probeable_video_is_scanned_as_mp4(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie"
            source.write_bytes(b"h264")

            # Explicit file selection still probes extensionless paths.
            result = scan_paths([source], probe=fake_probe)

        self.assertEqual(len(result.items), 1)
        self.assertEqual(result.items[0].action, "convert")
        self.assertEqual(result.items[0].extension, ".mp4")

    def test_folder_scan_ignores_images_and_extensionless_files(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            video = root / "clip.mp4"
            image = root / "thumb.png"
            sidecar = root / "nfo.xml"
            extensionless = root / "rawdump"
            video.write_bytes(b"h264")
            image.write_bytes(b"png")
            sidecar.write_text("<nfo/>", encoding="utf-8")
            extensionless.write_bytes(b"h264")
            calls: list[str] = []

            def counting_probe(path: Path) -> VideoProbe:
                calls.append(str(path))
                return fake_probe(path)

            result = scan_paths([root], probe=counting_probe)

        self.assertEqual([Path(item.path).name for item in result.items], ["clip.mp4"])
        self.assertEqual(calls, [str(video)])

    def test_hevc_and_av1_skip_flags_are_independent(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            hevc = root / "already.mkv"
            av1 = root / "already-av1.mp4"
            hevc.write_bytes(b"hevc")
            av1.write_bytes(b"av1")

            keep_hevc = scan_paths([root], skip_hevc=False, skip_av1=True, probe=fake_probe)
            keep_av1 = scan_paths([root], skip_hevc=True, skip_av1=False, probe=fake_probe)

        keep_hevc_by_name = {Path(item.path).name: item for item in keep_hevc.items}
        keep_av1_by_name = {Path(item.path).name: item for item in keep_av1.items}
        self.assertEqual(keep_hevc_by_name["already.mkv"].action, "convert")
        self.assertEqual(keep_hevc_by_name["already-av1.mp4"].action, "skip")
        self.assertEqual(keep_av1_by_name["already.mkv"].action, "skip")
        self.assertEqual(keep_av1_by_name["already-av1.mp4"].action, "convert")

    def test_scan_reports_discovery_and_probe_progress(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            movie = root / "movie.mp4"
            movie.write_bytes(b"h264")
            progress = []

            scan_paths([root], probe=fake_probe, progress_callback=progress.append)

        self.assertIn({"phase": "discovering", "done": 1, "total": 0}, progress)
        self.assertIn({"phase": "probing", "done": 0, "total": 1}, progress)
        self.assertIn({"phase": "probing", "done": 1, "total": 1}, progress)

    def test_explicit_non_video_file_is_reported_as_unsupported(self) -> None:
        with TemporaryDirectory() as temp:
            image = Path(temp) / "still.jpg"
            image.write_bytes(b"jpeg")

            result = scan_paths([image], probe=fake_probe)

        self.assertEqual(len(result.items), 1)
        self.assertEqual(result.items[0].action, "skip")
        self.assertEqual(result.items[0].reason, "Unsupported file type")

    def test_scan_cancel_stops_before_more_work(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "one.mp4").write_bytes(b"h264")
            (root / "two.mp4").write_bytes(b"h264")
            progress = []

            with self.assertRaises(ScanCanceled):
                scan_paths(
                    [root],
                    probe=fake_probe,
                    progress_callback=progress.append,
                    should_cancel=lambda: bool(progress),
                )

        self.assertEqual(progress, [{"phase": "discovering", "done": 1, "total": 0}])


def fake_probe(path: Path) -> VideoProbe:
    codec = "av1" if path.name.startswith("already-av1") else "hevc" if path.name.startswith("already") else "h264"
    return VideoProbe(
        codec_name=codec,
        codec_label="AV1" if codec == "av1" else "HEVC" if codec == "hevc" else "H.264",
        width=1920,
        height=1080,
        duration_seconds=10.0,
        bit_rate=8_000_000,
        size_bytes=path.stat().st_size,
    )


if __name__ == "__main__":
    unittest.main()
