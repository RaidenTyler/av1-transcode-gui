from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from media_transcode_gui.analysis import ANALYSIS_STATUS_NOT_WORTH
from media_transcode_gui.analysis_decisions import AnalysisDecisionStore
from media_transcode_gui.cleanup import (
    backfill_not_worth_from_low_savings_deletes,
    cleanup_candidates,
    cleanup_original,
    delete_generated_output,
)
from media_transcode_gui.history import HistoryStore
from media_transcode_gui.models import RunJobRecord, RunRecord, VideoProbe


class CleanupTest(unittest.TestCase):
    def test_unknown_run_is_refused(self) -> None:
        with TemporaryDirectory() as temp:
            history = HistoryStore(Path(temp) / "history.json")
            result = cleanup_original("missing", "job-0001", history=history)

        self.assertFalse(result.allowed)
        self.assertEqual(result.reason, "Run was not found")

    def test_low_savings_is_refused(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            output = root / "movie.hevc.mp4"
            source.write_bytes(b"x" * 1000)
            output.write_bytes(b"x" * 900)
            history = history_with_job(root, source, output)

            result = cleanup_original(
                "run-1",
                "job-0001",
                history=history,
                probe=fake_hevc_probe,
            )
            stored = history.get_run("run-1")

        self.assertFalse(result.allowed)
        self.assertEqual(result.reason, "Savings is below 20 percent")
        self.assertEqual(result.cleanup_state, "not_enough_savings")
        assert stored is not None
        self.assertEqual(stored.jobs[0].cleanup_state, "not_enough_savings")

    def test_invalid_output_is_refused(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            output = root / "movie.hevc.mp4"
            source.write_bytes(b"x" * 1000)
            output.write_bytes(b"x" * 400)
            history = history_with_job(root, source, output)

            result = cleanup_original(
                "run-1",
                "job-0001",
                history=history,
                probe=fake_h264_probe,
            )

        self.assertFalse(result.allowed)
        self.assertEqual(result.reason, "Output is not HEVC or AV1")

    def test_missing_output_is_refused(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            output = root / "missing.hevc.mp4"
            source.write_bytes(b"x" * 1000)
            history = history_with_job(root, source, output)

            result = cleanup_original(
                "run-1",
                "job-0001",
                history=history,
                probe=fake_hevc_probe,
            )

        self.assertFalse(result.allowed)
        self.assertEqual(result.reason, "Output file is missing")

    def test_missing_output_marks_cleaned_when_original_already_replaced(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            output = root / "movie.av1.mp4"
            source.write_bytes(b"x" * 400)
            history = history_with_job(
                root,
                source,
                output,
                output_mode="beside_original",
                cleanup_review_required=False,
            )

            result = cleanup_original(
                "run-1",
                "job-0001",
                history=history,
                probe=fake_av1_probe,
            )
            stored = history.get_run("run-1")

        self.assertTrue(result.allowed)
        self.assertEqual(result.reason, "Original already replaced")
        self.assertEqual(result.cleanup_state, "cleaned")
        assert stored is not None
        self.assertEqual(stored.jobs[0].cleanup_state, "cleaned")
        self.assertEqual(stored.jobs[0].output_path, str(source))

    def test_valid_cleanup_replaces_original_from_history_pair_only(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            work_dir = root / ".media-transcode-work"
            work_dir.mkdir()
            output = work_dir / "movie.hevc.mp4"
            source.write_bytes(b"x" * 1000)
            output.write_bytes(b"x" * 400)
            history = history_with_job(root, source, output)

            candidates = cleanup_candidates(history)
            result = cleanup_original(
                "run-1",
                "job-0001",
                history=history,
                probe=fake_hevc_probe,
            )
            stored = history.get_run("run-1")
            source_exists = source.exists()
            source_size = source.stat().st_size if source.exists() else None
            output_exists = output.exists()
            work_dir_exists = work_dir.exists()

        self.assertEqual(len(candidates), 1)
        self.assertTrue(result.allowed)
        self.assertTrue(source_exists)
        self.assertEqual(source_size, 400)
        self.assertFalse(output_exists)
        self.assertFalse(work_dir_exists)
        assert stored is not None
        self.assertEqual(stored.jobs[0].cleanup_state, "cleaned")
        self.assertEqual(stored.jobs[0].output_path, str(source))

    def test_custom_beside_output_can_replace_original_after_review(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            output = root / "custom-name.mp4"
            source.write_bytes(b"x" * 1000)
            output.write_bytes(b"x" * 400)
            history = history_with_job(
                root,
                source,
                output,
                output_mode="beside_original",
                cleanup_review_required=False,
            )

            candidates = cleanup_candidates(history)
            result = cleanup_original(
                "run-1",
                "job-0001",
                history=history,
                probe=fake_hevc_probe,
            )
            source_exists = source.exists()
            source_size = source.stat().st_size if source.exists() else None
            output_exists = output.exists()

        self.assertEqual(len(candidates), 1)
        self.assertTrue(result.allowed)
        self.assertTrue(source_exists)
        self.assertEqual(source_size, 400)
        self.assertFalse(output_exists)

    def test_custom_beside_output_with_different_container_cannot_replace_original(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            output = root / "custom-name.mkv"
            source.write_bytes(b"x" * 1000)
            output.write_bytes(b"x" * 400)
            history = history_with_job(
                root,
                source,
                output,
                output_mode="beside_original",
                cleanup_review_required=False,
            )

            candidates = cleanup_candidates(history)
            result = cleanup_original(
                "run-1",
                "job-0001",
                history=history,
                probe=fake_hevc_probe,
            )
            source_exists = source.exists()
            source_size = source.stat().st_size if source.exists() else None
            output_exists = output.exists()
            output_size = output.stat().st_size if output.exists() else None

        self.assertEqual(candidates, [])
        self.assertFalse(result.allowed)
        self.assertEqual(
            result.reason,
            "Cleanup is only available for replacement jobs or beside-original transcode outputs",
        )
        self.assertTrue(source_exists)
        self.assertEqual(source_size, 1000)
        self.assertTrue(output_exists)
        self.assertEqual(output_size, 400)

    def test_custom_beside_output_matches_original_container_case_insensitively(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.MP4"
            output = root / "custom-name.MP4"
            source.write_bytes(b"x" * 1000)
            output.write_bytes(b"x" * 400)
            history = history_with_job(
                root,
                source,
                output,
                output_mode="beside_original",
                cleanup_review_required=False,
            )

            result = cleanup_original(
                "run-1",
                "job-0001",
                history=history,
                probe=fake_hevc_probe,
            )
            source_exists = source.exists()
            source_size = source.stat().st_size if source.exists() else None
            output_exists = output.exists()

        self.assertTrue(result.allowed)
        self.assertTrue(source_exists)
        self.assertEqual(source_size, 400)
        self.assertFalse(output_exists)

    def test_beside_output_in_different_folder_is_refused(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            output_root = root / "outputs"
            output_root.mkdir()
            output = output_root / "movie.av1.mp4"
            source.write_bytes(b"x" * 1000)
            output.write_bytes(b"x" * 400)
            history = history_with_job(
                root,
                source,
                output,
                output_mode="beside_original",
                cleanup_review_required=False,
            )

            candidates = cleanup_candidates(history)
            result = cleanup_original(
                "run-1",
                "job-0001",
                history=history,
                probe=fake_av1_probe,
            )
            source_exists = source.exists()
            output_exists = output.exists()

        self.assertEqual(candidates, [])
        self.assertFalse(result.allowed)
        self.assertEqual(
            result.reason,
            "Cleanup is only available for replacement jobs or beside-original transcode outputs",
        )
        self.assertTrue(source_exists)
        self.assertTrue(output_exists)

    def test_default_beside_output_can_replace_original_after_review(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            output = root / "movie.hevc.mp4"
            source.write_bytes(b"x" * 1000)
            output.write_bytes(b"x" * 400)
            history = history_with_job(
                root,
                source,
                output,
                output_mode="beside_original",
                cleanup_review_required=False,
            )

            candidates = cleanup_candidates(history)
            result = cleanup_original(
                "run-1",
                "job-0001",
                history=history,
                probe=fake_hevc_probe,
            )
            stored = history.get_run("run-1")
            source_size = source.stat().st_size if source.exists() else None
            output_exists = output.exists()

        self.assertEqual(len(candidates), 1)
        self.assertTrue(result.allowed)
        self.assertEqual(source_size, 400)
        self.assertFalse(output_exists)
        assert stored is not None
        self.assertEqual(stored.jobs[0].cleanup_state, "cleaned")
        self.assertEqual(stored.jobs[0].output_path, str(source))

    def test_deduped_default_beside_output_can_replace_original_after_review(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            output = root / "movie.hevc-1.mp4"
            source.write_bytes(b"x" * 1000)
            output.write_bytes(b"x" * 400)
            history = history_with_job(
                root,
                source,
                output,
                output_mode="beside_original",
                cleanup_review_required=False,
            )

            result = cleanup_original(
                "run-1",
                "job-0001",
                history=history,
                probe=fake_hevc_probe,
            )

        self.assertTrue(result.allowed)

    def test_default_av1_beside_output_can_replace_original_after_review(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            output = root / "movie.av1.mp4"
            source.write_bytes(b"x" * 1000)
            output.write_bytes(b"x" * 400)
            history = history_with_job(
                root,
                source,
                output,
                output_mode="beside_original",
                cleanup_review_required=False,
            )

            candidates = cleanup_candidates(history)
            result = cleanup_original(
                "run-1",
                "job-0001",
                history=history,
                probe=fake_av1_probe,
            )
            stored = history.get_run("run-1")
            source_size = source.stat().st_size if source.exists() else None
            output_exists = output.exists()

        self.assertEqual(len(candidates), 1)
        self.assertTrue(result.allowed)
        self.assertEqual(source_size, 400)
        self.assertFalse(output_exists)
        assert stored is not None
        self.assertEqual(stored.jobs[0].cleanup_state, "cleaned")
        self.assertEqual(stored.jobs[0].output_path, str(source))

    def test_duplicate_job_id_cleanup_uses_source_output_match(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            first_source = root / "first.mp4"
            first_output = root / "first.av1.mp4"
            second_source = root / "second.mp4"
            second_output = root / "second.av1.mp4"
            first_source.write_bytes(b"x" * 1000)
            first_output.write_bytes(b"x" * 400)
            second_source.write_bytes(b"x" * 1000)
            second_output.write_bytes(b"x" * 400)
            history = HistoryStore(root / "history.json")
            history.upsert_run(
                RunRecord(
                    id="run-1",
                    created_at="2026-06-06T00:00:00+00:00",
                    status="running",
                    plan_summary={"jobs": 2},
                    settings={"output_mode": "beside_original"},
                    jobs=[
                        RunJobRecord(
                            job_id="job-0002",
                            source_path=str(first_source),
                            output_path=str(first_output),
                            status="success",
                            cleanup_state="review_pending",
                            original_size_bytes=1000,
                            output_mode="beside_original",
                            output_size_bytes=400,
                            savings_ratio=0.6,
                        ),
                        RunJobRecord(
                            job_id="job-0002",
                            source_path=str(second_source),
                            output_path=str(second_output),
                            status="success",
                            cleanup_state="review_pending",
                            original_size_bytes=1000,
                            output_mode="beside_original",
                            output_size_bytes=400,
                            savings_ratio=0.6,
                        ),
                    ],
                )
            )

            result = cleanup_original(
                "run-1",
                "job-0002",
                history=history,
                probe=fake_av1_probe,
                replace_output=lambda _output, _target: None,
                source_path=str(second_source),
                output_path=str(second_output),
            )
            stored = history.get_run("run-1")

        self.assertTrue(result.allowed)
        assert stored is not None
        self.assertEqual(stored.jobs[0].cleanup_state, "review_pending")
        self.assertEqual(stored.jobs[0].output_path, str(first_output))
        self.assertEqual(stored.jobs[1].cleanup_state, "cleaned")
        self.assertEqual(stored.jobs[1].output_path, str(second_source))

    def test_default_av1_beside_output_from_wmv_can_replace_original_after_review(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.wmv"
            output = root / "movie.av1.mp4"
            final_output = root / "movie.mp4"
            source.write_bytes(b"x" * 1000)
            output.write_bytes(b"x" * 400)
            history = history_with_job(
                root,
                source,
                output,
                output_mode="beside_original",
                cleanup_review_required=False,
            )

            candidates = cleanup_candidates(history)
            result = cleanup_original(
                "run-1",
                "job-0001",
                history=history,
                probe=fake_av1_probe,
            )
            stored = history.get_run("run-1")
            source_exists = source.exists()
            output_exists = output.exists()
            final_exists = final_output.exists()

            self.assertEqual(len(candidates), 1)
            self.assertTrue(result.allowed)
            self.assertFalse(source_exists)
            self.assertFalse(output_exists)
            self.assertTrue(final_exists)
            assert stored is not None
            self.assertEqual(stored.jobs[0].output_path, str(final_output))

    def test_replace_mode_wmv_work_output_can_replace_original_after_review(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.wmv"
            work_dir = root / ".media-transcode-work"
            work_dir.mkdir()
            output = work_dir / "movie.av1.mp4"
            final_output = root / "movie.mp4"
            source.write_bytes(b"x" * 1000)
            output.write_bytes(b"x" * 400)
            history = history_with_job(
                root,
                source,
                output,
                output_mode="replace_after_validation",
                cleanup_review_required=True,
            )

            result = cleanup_original(
                "run-1",
                "job-0001",
                history=history,
                probe=fake_av1_probe,
            )
            stored = history.get_run("run-1")
            source_exists = source.exists()
            output_exists = output.exists()
            final_exists = final_output.exists()

        self.assertTrue(result.allowed)
        self.assertFalse(source_exists)
        self.assertFalse(output_exists)
        self.assertTrue(final_exists)
        assert stored is not None
        self.assertEqual(stored.jobs[0].cleanup_state, "cleaned")
        self.assertEqual(stored.jobs[0].output_path, str(final_output))

    def test_replace_error_is_recorded_as_refused_cleanup(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            output = root / "movie.av1.mp4"
            source.write_bytes(b"x" * 1000)
            output.write_bytes(b"x" * 400)
            history = history_with_job(
                root,
                source,
                output,
                output_mode="beside_original",
                cleanup_review_required=False,
            )

            def fail_replace(_output: Path, _target: Path) -> None:
                raise OSError("disk busy")

            result = cleanup_original(
                "run-1",
                "job-0001",
                history=history,
                probe=fake_av1_probe,
                replace_output=fail_replace,
            )
            stored = history.get_run("run-1")
            source_exists = source.exists()
            output_exists = output.exists()

        self.assertFalse(result.allowed)
        self.assertIn("Could not replace original", result.reason)
        self.assertTrue(source_exists)
        self.assertTrue(output_exists)
        assert stored is not None
        self.assertEqual(stored.jobs[0].cleanup_state, "refused")

    def test_wmv_av1_beside_output_replaces_existing_bare_mp4(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.wmv"
            output = root / "movie.av1.mp4"
            existing_mp4 = root / "movie.mp4"
            source.write_bytes(b"x" * 1000)
            output.write_bytes(b"x" * 400)
            existing_mp4.write_bytes(b"y" * 700)
            history = history_with_job(
                root,
                source,
                output,
                output_mode="beside_original",
                cleanup_review_required=False,
                cleanup_state="refused",
            )

            result = cleanup_original(
                "run-1",
                "job-0001",
                history=history,
                probe=fake_av1_probe,
            )
            stored = history.get_run("run-1")
            source_exists = source.exists()
            output_exists = output.exists()
            existing_mp4_size = existing_mp4.stat().st_size

        self.assertTrue(result.allowed)
        self.assertEqual(result.reason, "Original replaced after validation and savings check")
        self.assertFalse(source_exists)
        self.assertFalse(output_exists)
        self.assertEqual(existing_mp4_size, 400)
        assert stored is not None
        self.assertEqual(stored.jobs[0].cleanup_state, "cleaned")
        self.assertEqual(stored.jobs[0].output_path, str(existing_mp4))

    def test_existing_wmv_mp4_beside_output_can_replace_by_deleting_original(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.wmv"
            output = root / "movie.mp4"
            source.write_bytes(b"x" * 1000)
            output.write_bytes(b"x" * 400)
            history = history_with_job(
                root,
                source,
                output,
                output_mode="beside_original",
                cleanup_review_required=False,
                cleanup_state="refused",
            )

            candidates = cleanup_candidates(history)
            result = cleanup_original(
                "run-1",
                "job-0001",
                history=history,
                probe=fake_av1_probe,
            )
            stored = history.get_run("run-1")
            source_exists = source.exists()
            output_exists = output.exists()

        self.assertEqual(candidates, [])
        self.assertTrue(result.allowed)
        self.assertFalse(source_exists)
        self.assertTrue(output_exists)
        assert stored is not None
        self.assertEqual(stored.jobs[0].cleanup_state, "cleaned")
        self.assertEqual(stored.jobs[0].output_path, str(output))

    def test_deduped_default_av1_beside_output_can_replace_original_after_review(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            output = root / "movie.av1-1.mp4"
            source.write_bytes(b"x" * 1000)
            output.write_bytes(b"x" * 400)
            history = history_with_job(
                root,
                source,
                output,
                output_mode="beside_original",
                cleanup_review_required=False,
            )

            result = cleanup_original(
                "run-1",
                "job-0001",
                history=history,
                probe=fake_av1_probe,
            )

        self.assertTrue(result.allowed)

    def test_default_beside_output_can_be_deleted(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            output = root / "movie.hevc-1.mp4"
            source.write_bytes(b"x" * 1000)
            output.write_bytes(b"x" * 1200)
            history = history_with_job(
                root,
                source,
                output,
                output_mode="beside_original",
                cleanup_review_required=False,
                cleanup_state="not_enough_savings",
                savings_ratio=0.10,
            )
            decisions = AnalysisDecisionStore(root / "decisions.json")

            result = delete_generated_output(
                "run-1",
                "job-0001",
                history=history,
                analysis_decisions=decisions,
            )
            stored = history.get_run("run-1")
            source_exists = source.exists()
            output_exists = output.exists()
            stored_decisions = decisions.list_decisions()

        self.assertTrue(result.allowed)
        self.assertEqual(result.reason, "Generated output deleted")
        self.assertTrue(result.marked_not_worth)
        self.assertTrue(source_exists)
        self.assertFalse(output_exists)
        assert stored is not None
        self.assertEqual(stored.jobs[0].cleanup_state, "output_deleted")
        self.assertEqual(len(stored_decisions), 1)
        self.assertEqual(stored_decisions[0]["status"], ANALYSIS_STATUS_NOT_WORTH)
        self.assertEqual(stored_decisions[0]["identity"]["path"], str(source))
        self.assertEqual(stored_decisions[0]["identity"]["size_bytes"], 1000)
        self.assertIn("not enough savings", stored_decisions[0]["reason"].lower())

    def test_deleting_high_savings_output_does_not_mark_not_worth(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            output = root / "movie.av1.mp4"
            source.write_bytes(b"x" * 1000)
            output.write_bytes(b"x" * 400)
            history = history_with_job(
                root,
                source,
                output,
                output_mode="beside_original",
                cleanup_review_required=False,
                cleanup_state="review_pending",
                savings_ratio=0.60,
            )
            decisions = AnalysisDecisionStore(root / "decisions.json")

            result = delete_generated_output(
                "run-1",
                "job-0001",
                history=history,
                analysis_decisions=decisions,
            )

        self.assertTrue(result.allowed)
        self.assertFalse(result.marked_not_worth)
        self.assertEqual(decisions.list_decisions(), [])

    def test_backfill_marks_historical_low_savings_deletes(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            output = root / "movie.av1.mp4"
            source.write_bytes(b"x" * 1000)
            history = history_with_job(
                root,
                source,
                output,
                output_mode="beside_original",
                cleanup_review_required=False,
                cleanup_state="output_deleted",
                savings_ratio=0.12,
            )
            decisions = AnalysisDecisionStore(root / "decisions.json")

            summary = backfill_not_worth_from_low_savings_deletes(history, decisions)
            stored = decisions.list_decisions()

        self.assertEqual(summary["considered"], 1)
        self.assertEqual(summary["recorded"], 1)
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0]["status"], ANALYSIS_STATUS_NOT_WORTH)

    def test_default_replacement_temp_output_can_be_deleted(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            output = root / ".media-transcode-work" / "movie.av1.mp4"
            source.write_bytes(b"x" * 1000)
            output.parent.mkdir()
            output.write_bytes(b"x" * 900)
            history = history_with_job(
                root,
                source,
                output,
                output_mode="replace_after_validation",
                cleanup_review_required=True,
                cleanup_state="not_enough_savings",
            )

            result = delete_generated_output("run-1", "job-0001", history=history)
            stored = history.get_run("run-1")
            source_exists = source.exists()
            output_exists = output.exists()

        self.assertTrue(result.allowed)
        self.assertEqual(result.reason, "Generated output deleted")
        self.assertTrue(source_exists)
        self.assertFalse(output_exists)
        assert stored is not None
        self.assertEqual(stored.jobs[0].cleanup_state, "output_deleted")

    def test_custom_beside_output_delete_is_refused(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            output = root / "custom-name.mp4"
            source.write_bytes(b"x" * 1000)
            output.write_bytes(b"x" * 1200)
            history = history_with_job(
                root,
                source,
                output,
                output_mode="beside_original",
                cleanup_review_required=False,
                cleanup_state="not_enough_savings",
            )

            result = delete_generated_output("run-1", "job-0001", history=history)
            source_exists = source.exists()
            output_exists = output.exists()

        self.assertFalse(result.allowed)
        self.assertTrue(source_exists)
        self.assertTrue(output_exists)


def history_with_job(
    root: Path,
    source: Path,
    output: Path,
    *,
    output_mode: str = "replace_after_validation",
    cleanup_review_required: bool = True,
    cleanup_state: str = "review_pending",
    savings_ratio: float = 0.6,
    encoder: str = "av1_nvenc",
) -> HistoryStore:
    history = HistoryStore(root / "history.json")
    history.upsert_run(
        RunRecord(
            id="run-1",
            created_at="2026-06-06T00:00:00+00:00",
            status="success",
            plan_summary={"jobs": 1},
            settings={"output_mode": output_mode, "preset": "efficient"},
            jobs=[
                RunJobRecord(
                    job_id="job-0001",
                    source_path=str(source),
                    output_path=str(output),
                    status="success",
                    cleanup_state=cleanup_state,
                    original_size_bytes=1000,
                    output_mode=output_mode,
                    cleanup_review_required=cleanup_review_required,
                    replacement_target_path=(
                        str(source) if output_mode == "replace_after_validation" else None
                    ),
                    encoder=encoder,
                    output_size_bytes=output.stat().st_size if output.exists() else None,
                    savings_ratio=savings_ratio,
                )
            ],
        )
    )
    return history


def fake_hevc_probe(path: Path) -> VideoProbe:
    return VideoProbe("hevc", "HEVC", 16, 16, 1.0, 1_000, path.stat().st_size)


def fake_av1_probe(path: Path) -> VideoProbe:
    return VideoProbe("av1", "AV1", 16, 16, 1.0, 1_000, path.stat().st_size)


def fake_h264_probe(path: Path) -> VideoProbe:
    return VideoProbe("h264", "H.264", 16, 16, 1.0, 1_000, path.stat().st_size)


if __name__ == "__main__":
    unittest.main()
