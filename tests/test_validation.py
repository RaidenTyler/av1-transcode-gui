from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from media_transcode_gui.models import PlanJob, VideoProbe
from media_transcode_gui.validation import (
    cleanup_state_for_validation,
    validate_output,
    verify_plan_source,
)


class ValidationTest(unittest.TestCase):
    def test_valid_hevc_output_reports_cleanup_eligible_savings(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "source.mp4"
            output = root / "source.hevc.mp4"
            source.write_bytes(b"x" * 1000)
            output.write_bytes(b"x" * 500)

            result = validate_output(source, output, probe=fake_hevc_probe)

        self.assertTrue(result.valid)
        self.assertEqual(result.savings_bytes, 500)
        self.assertEqual(result.savings_ratio, 0.5)
        self.assertTrue(result.cleanup_eligible)
        self.assertEqual(cleanup_state_for_validation(result), "review_pending")

    def test_valid_av1_output_is_accepted(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "source.mp4"
            output = root / "source.av1.mp4"
            source.write_bytes(b"x" * 1000)
            output.write_bytes(b"x" * 600)

            result = validate_output(source, output, probe=fake_av1_probe)

        self.assertTrue(result.valid)
        self.assertEqual(result.codec_name, "av1")

    def test_non_transcode_codec_output_is_invalid(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "source.mp4"
            output = root / "source.hevc.mp4"
            source.write_bytes(b"x" * 1000)
            output.write_bytes(b"x" * 500)

            result = validate_output(source, output, probe=fake_h264_probe)

        self.assertFalse(result.valid)
        self.assertEqual(result.reason, "Output is not HEVC or AV1")

    def test_missing_output_is_invalid(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            result = validate_output(root / "source.mp4", root / "missing.mp4")

        self.assertFalse(result.valid)
        self.assertEqual(result.reason, "Output file is missing")

    def test_validate_output_prefers_live_source_size_over_stale_plan_bytes(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "source.mp4"
            output = root / "source.av1.mp4"
            source.write_bytes(b"x" * 1000)
            output.write_bytes(b"x" * 900)

            # Stale plan claimed a 2x larger original; live file is 1000 bytes.
            result = validate_output(
                source,
                output,
                original_size_bytes=2000,
                probe=fake_av1_probe,
            )

        self.assertTrue(result.valid)
        self.assertEqual(result.savings_bytes, 100)
        self.assertAlmostEqual(result.savings_ratio or 0.0, 0.1)
        self.assertFalse(result.cleanup_eligible)

    def test_validate_output_same_path_uses_plan_original_for_already_replaced(self) -> None:
        """When original was replaced in place, path holds the encode; plan size is baseline."""
        with TemporaryDirectory() as temp:
            root = Path(temp)
            replaced = root / "source.mp4"
            replaced.write_bytes(b"x" * 400)

            result = validate_output(
                replaced,
                replaced,
                original_size_bytes=1000,
                probe=fake_av1_probe,
            )

        self.assertTrue(result.valid)
        self.assertEqual(result.savings_bytes, 600)
        self.assertAlmostEqual(result.savings_ratio or 0.0, 0.6)
        self.assertTrue(result.cleanup_eligible)

    def test_verify_plan_source_accepts_matching_size(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "source.mp4"
            source.write_bytes(b"x" * 1000)
            job = plan_job(source, original_size_bytes=1000)
            check = verify_plan_source(job)
        self.assertTrue(check.ok)
        self.assertEqual(check.live_size_bytes, 1000)

    def test_verify_plan_source_rejects_size_drift(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "source.mp4"
            source.write_bytes(b"x" * 800)
            job = plan_job(source, original_size_bytes=2000)
            check = verify_plan_source(job)
        self.assertFalse(check.ok)
        self.assertIn("changed since plan", check.reason)
        self.assertEqual(check.live_size_bytes, 800)

    def test_verify_plan_source_rejects_missing_file(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "missing.mp4"
            job = plan_job(source, original_size_bytes=1000)
            check = verify_plan_source(job)
        self.assertFalse(check.ok)
        self.assertIn("missing", check.reason.lower())


def plan_job(source: Path, *, original_size_bytes: int) -> PlanJob:
    return PlanJob(
        id="job-0001",
        source_path=str(source),
        output_path=str(source.with_suffix(".av1.mp4")),
        temp_output_path=None,
        replacement_target_path=None,
        preset="efficient",
        output_mode="beside_original",
        original_size_bytes=original_size_bytes,
        width=16,
        height=16,
        codec_name="h264",
        codec_label="H.264",
        reason="Needs transcode",
        cleanup_review_required=False,
        duration_seconds=1.0,
    )


def fake_hevc_probe(path: Path) -> VideoProbe:
    return VideoProbe("hevc", "HEVC", 16, 16, 1.0, 1_000, path.stat().st_size)


def fake_av1_probe(path: Path) -> VideoProbe:
    return VideoProbe("av1", "AV1", 16, 16, 1.0, 1_000, path.stat().st_size)


def fake_h264_probe(path: Path) -> VideoProbe:
    return VideoProbe("h264", "H.264", 16, 16, 1.0, 1_000, path.stat().st_size)


if __name__ == "__main__":
    unittest.main()
