from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from media_transcode_gui.analysis import SampleWindow
from media_transcode_gui.compare_preview import (
    COMPARE_MODE_AB_LOOP,
    COMPARE_MODE_SIDE_BY_SIDE,
    COMPARE_PREVIEW_KEYFRAMES,
    ComparePreviewError,
    ab_loop_reveal,
    build_ab_loop_half_ffmpeg_command,
    build_compare_preview,
    build_compare_segment_ffmpeg_command,
    build_concat_ffmpeg_command,
    compare_preview_digest,
    compare_preview_path,
    concat_file_line,
    rendered_half_duration,
)
from media_transcode_gui.models import ScanItem
from media_transcode_gui.presets import ENCODER_AV1_NVENC


class ComparePreviewTest(unittest.TestCase):
    def test_side_by_side_command_stacks_original_and_encoded_video(self) -> None:
        item = scan_item(Path("/tmp/Movie File.mp4"))

        command = build_compare_segment_ffmpeg_command(
            item,
            window=SampleWindow(12.5, 8.0),
            encoded_path=Path("/tmp/encoded sample.mkv"),
            output_path=Path("/tmp/compare sample.mp4"),
            frame_rate="30000/1001",
        )

        self.assertIn("-filter_complex", command)
        filter_complex = command[command.index("-filter_complex") + 1]
        self.assertIn("fps=30000/1001", filter_complex)
        self.assertIn("hstack=inputs=2:shortest=1", filter_complex)
        self.assertInSequence(command, ["-ss", "12.500"])
        self.assertInSequence(command, ["-t", "8.000"])
        self.assertInSequence(command, ["-i", "/tmp/Movie File.mp4"])
        self.assertInSequence(command, ["-i", "/tmp/encoded sample.mkv"])
        self.assertInSequence(command, ["-map", "[v]"])
        self.assertInSequence(command, ["-fps_mode", "cfr"])
        self.assertInSequence(command, ["-r", "30000/1001"])
        self.assertInSequence(command, ["-force_key_frames", COMPARE_PREVIEW_KEYFRAMES])
        self.assertInSequence(command, ["-crf", "16"])
        self.assertEqual(command[-1], "/tmp/compare sample.mp4")

    def test_ab_loop_source_half_uses_absolute_source_time(self) -> None:
        item = scan_item(Path("/tmp/Movie File.mp4"))

        command = build_ab_loop_half_ffmpeg_command(
            item,
            window=SampleWindow(16.5, 8.0),
            kind="source",
            encoded_path=Path("/tmp/encoded sample.mkv"),
            output_path=Path("/tmp/source half.mp4"),
            frame_rate="30000/1001",
        )

        self.assertInSequence(command, ["-ss", "16.500"])
        self.assertInSequence(command, ["-t", "8.000"])
        self.assertInSequence(command, ["-i", "/tmp/Movie File.mp4"])
        self.assertNotIn("/tmp/encoded sample.mkv", command)
        self.assertInSequence(command, ["-force_key_frames", COMPARE_PREVIEW_KEYFRAMES])
        self.assertInSequence(command, ["-crf", "16"])
        filter_complex = command[command.index("-filter_complex") + 1]
        self.assertIn("fps=30000/1001", filter_complex)
        self.assertIn("scale=w=-2:h='min(1080,ih)':flags=bicubic", filter_complex)
        self.assertIn("setsar=1,format=yuv420p", filter_complex)

    def test_ab_loop_encoded_half_uses_sample_start(self) -> None:
        item = scan_item(Path("/tmp/Movie File.mp4"))

        command = build_ab_loop_half_ffmpeg_command(
            item,
            window=SampleWindow(16.5, 8.0),
            kind="encoded",
            encoded_path=Path("/tmp/encoded sample.mkv"),
            output_path=Path("/tmp/encoded half.mp4"),
            frame_rate="30000/1001",
        )

        self.assertInSequence(command, ["-ss", "0.000"])
        self.assertInSequence(command, ["-t", "8.000"])
        self.assertInSequence(command, ["-i", "/tmp/encoded sample.mkv"])
        self.assertNotIn("/tmp/Movie File.mp4", command)

    def test_concat_command_regenerates_timestamps_and_dense_keyframes(self) -> None:
        command = build_concat_ffmpeg_command(
            list_path=Path("/tmp/list.txt"),
            output_path=Path("/tmp/output.mp4"),
            frame_rate="30000/1001",
        )

        self.assertInSequence(command, ["-fflags", "+genpts"])
        self.assertInSequence(command, ["-fps_mode", "cfr"])
        self.assertInSequence(command, ["-r", "30000/1001"])
        self.assertInSequence(command, ["-force_key_frames", COMPARE_PREVIEW_KEYFRAMES])
        self.assertInSequence(command, ["-c:v", "libx264"])
        self.assertInSequence(command, ["-crf", "16"])
        self.assertIn("-an", command)

    def test_concat_file_line_quotes_paths_with_spaces(self) -> None:
        line = concat_file_line(Path("/tmp/movie samples/one sample.mp4"))

        self.assertEqual(line, "file '/tmp/movie samples/one sample.mp4'\n")

    def test_compare_preview_path_changes_with_frame_rate_cache_version(self) -> None:
        item = scan_item(Path("/tmp/Movie File.mp4"))
        windows = [SampleWindow(2.0, 1.0)]

        low = compare_preview_path(
            Path("/tmp/previews"),
            item,
            windows,
            35,
            ENCODER_AV1_NVENC,
            frame_rate="30000/1001",
        )
        high = compare_preview_path(
            Path("/tmp/previews"),
            item,
            windows,
            35,
            ENCODER_AV1_NVENC,
            frame_rate="120/1",
        )

        self.assertNotEqual(low, high)

    def test_compare_preview_path_differs_by_mode_and_window_index(self) -> None:
        item = scan_item(Path("/tmp/Movie File.mp4"))
        windows = [SampleWindow(2.0, 1.0)]

        ab_loop = compare_preview_path(
            Path("/tmp/previews"),
            item,
            windows,
            35,
            ENCODER_AV1_NVENC,
            mode=COMPARE_MODE_AB_LOOP,
            window_index=0,
        )
        side_by_side = compare_preview_path(
            Path("/tmp/previews"),
            item,
            windows,
            35,
            ENCODER_AV1_NVENC,
            mode=COMPARE_MODE_SIDE_BY_SIDE,
            window_index=0,
        )
        second_window = compare_preview_path(
            Path("/tmp/previews"),
            item,
            windows,
            35,
            ENCODER_AV1_NVENC,
            mode=COMPARE_MODE_AB_LOOP,
            window_index=1,
        )

        self.assertNotEqual(ab_loop, side_by_side)
        self.assertNotEqual(ab_loop, second_window)
        self.assertIn("-w0-", ab_loop.name)
        self.assertIn("-w1-", second_window.name)

    def test_ab_loop_reveal_is_deterministic_and_uses_both_orders(self) -> None:
        encoded_first = ab_loop_reveal("00000000000000000000")
        source_first = ab_loop_reveal("00000001000000000000")

        self.assertEqual(encoded_first, ab_loop_reveal("00000000000000000000"))
        self.assertEqual(encoded_first, {"first_half": "encoded", "second_half": "source"})
        self.assertEqual(source_first, {"first_half": "source", "second_half": "encoded"})

    def test_half_duration_uses_rendered_cfr_frame_count_for_ntsc_rates(self) -> None:
        half_duration = rendered_half_duration(SampleWindow(2.0, 8.0), "24000/1001")
        fps = 24000 / 1001

        self.assertAlmostEqual(half_duration, 192 / fps, places=9)
        self.assertNotEqual(half_duration, 8.0)
        self.assertAlmostEqual(half_duration * fps, 192.0, places=9)

    def test_build_ab_loop_preview_writes_per_window_reveals_and_regenerates_on_cache_hit(self) -> None:
        with TemporaryDirectory() as temp:
            source = Path(temp) / "Movie File.mp4"
            source.write_bytes(b"source")
            item = scan_item(source)
            windows = [SampleWindow(2.0, 8.0), SampleWindow(20.0, 8.0)]
            encoded_calls: list[tuple[float, int]] = []
            commands: list[list[str]] = []

            def fake_encoder(item, window, quality_value, output_path, encoder):
                encoded_calls.append((window.start_seconds, quality_value))
                output_path.write_bytes(b"encoded")
                return output_path.stat().st_size

            def fake_runner(command, **_kwargs):
                commands.append(command)
                Path(command[-1]).write_bytes(b"video")
                return FakeCompleted()

            first = build_compare_preview(
                item,
                windows=windows,
                quality_value=35,
                encoder=ENCODER_AV1_NVENC,
                state_dir=temp,
                sample_window_encoder=fake_encoder,
                runner=fake_runner,
            )
            first_sidecar_payloads = [
                json.loads(Path(preview.path).with_suffix(".json").read_text(encoding="utf-8"))
                for preview in first.previews
            ]
            for preview in first.previews:
                Path(preview.path).with_suffix(".json").unlink()
            second = build_compare_preview(
                item,
                windows=windows,
                quality_value=35,
                encoder=ENCODER_AV1_NVENC,
                state_dir=temp,
                sample_window_encoder=fake_encoder,
                runner=fake_runner,
            )
            second_sidecar_payloads = [
                json.loads(Path(preview.path).with_suffix(".json").read_text(encoding="utf-8"))
                for preview in second.previews
            ]

        self.assertFalse(first.reused)
        self.assertTrue(second.reused)
        self.assertEqual(first.mode, COMPARE_MODE_AB_LOOP)
        self.assertEqual([preview.path for preview in first.previews], [preview.path for preview in second.previews])
        self.assertEqual([preview.reveal for preview in first.previews], [preview.reveal for preview in second.previews])
        self.assertEqual(first_sidecar_payloads, [preview.reveal for preview in first.previews])
        self.assertEqual(second_sidecar_payloads, [preview.reveal for preview in first.previews])
        self.assertEqual([preview.window_index for preview in first.previews], [0, 1])
        self.assertEqual([preview.half_duration for preview in first.previews], [8.0, 8.0])
        self.assertEqual(encoded_calls, [(2.0, 35), (20.0, 35)])
        self.assertEqual(len(commands), 6)
        for command in commands:
            self.assertInSequence(command, ["-force_key_frames", COMPARE_PREVIEW_KEYFRAMES])

    def test_build_side_by_side_preview_returns_per_window_entries_without_reveal(self) -> None:
        with TemporaryDirectory() as temp:
            source = Path(temp) / "Movie File.mp4"
            source.write_bytes(b"source")
            item = scan_item(source)
            windows = [SampleWindow(2.0, 1.0), SampleWindow(8.0, 1.0)]
            encoded_calls: list[tuple[float, int]] = []
            commands: list[list[str]] = []

            def fake_encoder(item, window, quality_value, output_path, encoder):
                encoded_calls.append((window.start_seconds, quality_value))
                output_path.write_bytes(b"encoded")
                return output_path.stat().st_size

            def fake_runner(command, **_kwargs):
                commands.append(command)
                Path(command[-1]).write_bytes(b"video")
                return FakeCompleted()

            result = build_compare_preview(
                item,
                windows=windows,
                quality_value=35,
                encoder=ENCODER_AV1_NVENC,
                state_dir=temp,
                sample_window_encoder=fake_encoder,
                runner=fake_runner,
                mode=COMPARE_MODE_SIDE_BY_SIDE,
            )

        self.assertFalse(result.reused)
        self.assertEqual(result.mode, COMPARE_MODE_SIDE_BY_SIDE)
        self.assertEqual(encoded_calls, [(2.0, 35), (8.0, 35)])
        self.assertEqual(len(commands), 2)
        self.assertEqual(len(result.previews), 2)
        self.assertTrue(all(preview.reveal is None for preview in result.previews))
        self.assertTrue(all(not Path(preview.path).with_suffix(".json").exists() for preview in result.previews))

    def test_compare_preview_digest_is_mode_and_window_aware(self) -> None:
        item = scan_item(Path("/tmp/Movie File.mp4"))
        windows = [SampleWindow(2.0, 1.0)]

        self.assertNotEqual(
            compare_preview_digest(item, windows, 35, ENCODER_AV1_NVENC, mode=COMPARE_MODE_AB_LOOP),
            compare_preview_digest(item, windows, 35, ENCODER_AV1_NVENC, mode=COMPARE_MODE_SIDE_BY_SIDE),
        )
        self.assertNotEqual(
            compare_preview_digest(item, windows, 35, ENCODER_AV1_NVENC, window_index=0),
            compare_preview_digest(item, windows, 35, ENCODER_AV1_NVENC, window_index=1),
        )

    def test_build_compare_preview_reports_encoder_failure_cleanly(self) -> None:
        with TemporaryDirectory() as temp:
            source = Path(temp) / "Movie File.mp4"
            source.write_bytes(b"source")
            item = scan_item(source)

            def broken_encoder(*_args):
                raise RuntimeError("sample encode failed")

            with self.assertRaisesRegex(ComparePreviewError, "sample encode failed"):
                build_compare_preview(
                    item,
                    windows=[SampleWindow(2.0, 1.0)],
                    quality_value=35,
                    encoder=ENCODER_AV1_NVENC,
                    state_dir=temp,
                    sample_window_encoder=broken_encoder,
                    runner=lambda *_args, **_kwargs: FakeCompleted(),
                )

    def assertInSequence(self, values: list[str], sequence: list[str]) -> None:
        for index in range(len(values) - len(sequence) + 1):
            if values[index : index + len(sequence)] == sequence:
                return
        self.fail(f"{sequence!r} not found in {values!r}")


class FakeCompleted:
    returncode = 0
    stderr = ""


def scan_item(path: Path) -> ScanItem:
    return ScanItem(
        path=str(path),
        root_path=str(path.parent),
        relative_path=path.name,
        extension=path.suffix,
        size_bytes=1000,
        codec_name="h264",
        codec_label="H.264",
        width=1920,
        height=1080,
        duration_seconds=100.0,
        bit_rate=1_000_000,
        action="convert",
        reason="Needs transcode",
    )


if __name__ == "__main__":
    unittest.main()
