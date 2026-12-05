from __future__ import annotations

import unittest

from media_transcode_gui.models import PlanJob
from media_transcode_gui.presets import build_ffmpeg_command, preset_for_job, resolve_encoder


class PresetTest(unittest.TestCase):
    def test_efficient_matches_legacy_aggression_boundaries(self) -> None:
        self.assertEqual(preset_for_job("efficient", 720).quality_value, 26)
        self.assertEqual(preset_for_job("efficient", 1080).quality_value, 28)
        self.assertEqual(preset_for_job("efficient", 2160).quality_value, 30)

    def test_quality_is_less_aggressive_than_efficient(self) -> None:
        self.assertLess(preset_for_job("quality", 1080).quality_value, 28)
        self.assertLess(preset_for_job("quality", 2160).quality_value, 30)

    def test_quality_uses_slower_encoder_presets(self) -> None:
        preset = preset_for_job("quality", 1080)

        self.assertEqual(preset.nvenc_preset, "p6")
        self.assertEqual(preset.x265_preset, "slow")

    def test_efficient_uses_yuv420p_for_4k_sdr(self) -> None:
        preset = preset_for_job("efficient", 2160)

        self.assertEqual(preset.pixel_format, "yuv420p")

    def test_nvenc_command_includes_quality_helpers(self) -> None:
        command = build_ffmpeg_command(
            plan_job("efficient", 720),
            encoder="hevc_nvenc",
        )

        self.assertNotInSequence(command, ["-map", "0"])
        self.assertInSequence(command, ["-map", "0:v:0"])
        self.assertInSequence(command, ["-map", "0:a?"])
        self.assertInSequence(command, ["-map", "0:s?"])
        self.assertInSequence(command, ["-map", "0:t?"])
        self.assertInSequence(command, ["-preset", "p5"])
        self.assertInSequence(command, ["-tune", "hq"])
        self.assertInSequence(command, ["-rc", "vbr"])
        self.assertInSequence(command, ["-cq", "26"])
        self.assertInSequence(command, ["-rc-lookahead", "32"])
        self.assertInSequence(command, ["-spatial-aq", "1"])
        self.assertInSequence(command, ["-temporal-aq", "1"])
        self.assertInSequence(command, ["-aq-strength", "8"])
        self.assertInSequence(command, ["-pix_fmt", "yuv420p"])
        self.assertNotIn("-maxrate", command)
        self.assertNotIn("-qmin", command)
        self.assertNotIn("-qmax", command)

    def test_quality_nvenc_command_uses_p6(self) -> None:
        command = build_ffmpeg_command(
            plan_job("quality", 1080),
            encoder="hevc_nvenc",
        )

        self.assertInSequence(command, ["-preset", "p6"])
        self.assertInSequence(command, ["-cq", "22"])

    def test_quality_x265_command_uses_slow(self) -> None:
        command = build_ffmpeg_command(
            plan_job("quality", 1080),
            encoder="libx265",
        )

        self.assertInSequence(command, ["-preset", "slow"])
        self.assertInSequence(command, ["-crf", "22"])
        self.assertInSequence(command, ["-pix_fmt", "yuv420p"])

    def test_per_file_quality_value_overrides_preset_cq(self) -> None:
        job = plan_job("balanced", 1080, quality_value=31)

        nvenc_command = build_ffmpeg_command(job, encoder="hevc_nvenc")
        x265_command = build_ffmpeg_command(job, encoder="libx265")

        self.assertInSequence(nvenc_command, ["-cq", "31"])
        self.assertInSequence(x265_command, ["-crf", "31"])

    def test_per_file_encoder_can_select_av1_nvenc(self) -> None:
        job = plan_job("efficient", 1080, quality_value=28, encoder="av1_nvenc")

        command = build_ffmpeg_command(job, encoder="hevc_nvenc")

        self.assertInSequence(command, ["-c:v", "av1_nvenc"])
        self.assertInSequence(command, ["-preset", "p7"])
        self.assertInSequence(command, ["-tune", "hq"])
        self.assertInSequence(command, ["-cq", "28"])
        self.assertNotInSequence(command, ["-tag:v", "hvc1"])

    def test_mp4_output_copies_compatible_audio(self) -> None:
        job = plan_job(
            "efficient",
            1080,
            quality_value=34,
            encoder="av1_nvenc",
            audio_codecs=("aac",),
        )

        command = build_ffmpeg_command(job, encoder="av1_nvenc")

        self.assertNotIn("-c:a", command)
        self.assertNotIn("-b:a", command)

    def test_mp4_output_only_reencodes_incompatible_audio_tracks(self) -> None:
        job = plan_job(
            "efficient",
            1080,
            quality_value=34,
            encoder="av1_nvenc",
            audio_codecs=("aac", "vorbis"),
        )

        command = build_ffmpeg_command(job, encoder="av1_nvenc")

        self.assertNotIn("-c:a:0", command)
        self.assertInSequence(command, ["-c:a:1", "aac"])
        self.assertInSequence(command, ["-b:a:1", "192k"])

    def test_legacy_plan_without_audio_metadata_keeps_safe_aac_fallback(self) -> None:
        job = plan_job("efficient", 1080, quality_value=34, encoder="av1_nvenc")

        command = build_ffmpeg_command(job, encoder="av1_nvenc")

        self.assertInSequence(command, ["-c:a", "aac"])
        self.assertInSequence(command, ["-b:a", "192k"])

    def test_auto_encoder_is_not_supported(self) -> None:
        with self.assertRaises(ValueError):
            resolve_encoder("auto")

    def assertInSequence(self, values: list[str], sequence: list[str]) -> None:
        for index in range(len(values) - len(sequence) + 1):
            if values[index : index + len(sequence)] == sequence:
                return
        self.fail(f"{sequence!r} not found in {values!r}")

    def assertNotInSequence(self, values: list[str], sequence: list[str]) -> None:
        for index in range(len(values) - len(sequence) + 1):
            if values[index : index + len(sequence)] == sequence:
                self.fail(f"{sequence!r} unexpectedly found in {values!r}")


def plan_job(
    preset: str,
    height: int,
    quality_value: int | None = None,
    encoder: str | None = None,
    audio_codecs: tuple[str, ...] | None = None,
) -> PlanJob:
    return PlanJob(
        id="job-0001",
        source_path="/tmp/input.mp4",
        output_path="/tmp/output.mp4",
        temp_output_path=None,
        replacement_target_path=None,
        preset=preset,
        output_mode="beside_original",
        original_size_bytes=1024,
        width=1280,
        height=height,
        codec_name="h264",
        codec_label="H.264",
        reason="Needs transcode",
        cleanup_review_required=False,
        duration_seconds=10.0,
        quality_value=quality_value,
        encoder=encoder,
        audio_codecs=audio_codecs,
    )


if __name__ == "__main__":
    unittest.main()
