from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from media_transcode_gui.history import HistoryStore
from media_transcode_gui.models import PlanJob, PlanResult, PlanSettings, RunJobRecord, RunRecord
from media_transcode_gui.run import create_queued_run


class HistoryTest(unittest.TestCase):
    def test_corrupt_history_file_is_preserved_before_reset(self) -> None:
        with TemporaryDirectory() as temp:
            path = Path(temp) / "history.json"
            path.write_text("{broken", encoding="utf-8")
            history = HistoryStore(path)

            runs = history.list_runs()
            backups = list(Path(temp).glob("history.json.corrupt-*"))

        self.assertEqual(runs, [])
        self.assertEqual(len(backups), 1)
        self.assertIn("History file was corrupt", history.last_warning or "")
        self.assertFalse(path.exists())

    def test_queue_record_is_persisted_without_cleanup_action(self) -> None:
        with TemporaryDirectory() as temp:
            history = HistoryStore(Path(temp) / "history.json")
            plan = PlanResult(
                settings=PlanSettings(
                    preset="efficient",
                    output_mode="replace_after_validation",
                ),
                jobs=[
                    PlanJob(
                        id="job-0001",
                        source_path="/media/movie.mp4",
                        output_path="/media/.media-transcode-work/movie.hevc.mp4",
                        temp_output_path="/media/.media-transcode-work/movie.hevc.mp4",
                        replacement_target_path="/media/movie.mp4",
                        preset="efficient",
                        output_mode="replace_after_validation",
                        original_size_bytes=1000,
                        width=1920,
                        height=1080,
                        codec_name="h264",
                        codec_label="H.264",
                        reason="Needs transcode",
                        cleanup_review_required=True,
                    )
                ],
                skipped=[],
            )

            record = create_queued_run(plan, history=history)
            runs = history.list_runs()

        self.assertEqual(runs[0].id, record.id)
        self.assertEqual(runs[0].status, "queued")
        self.assertEqual(runs[0].jobs[0].cleanup_state, "pending")
        self.assertEqual(runs[0].jobs[0].reason, "Queued")

    def test_clear_hides_history_rows_without_removing_log_records(self) -> None:
        with TemporaryDirectory() as temp:
            history = HistoryStore(Path(temp) / "history.json")
            plan = PlanResult(
                settings=PlanSettings(preset="efficient", output_mode="beside_original"),
                jobs=[
                    PlanJob(
                        id="job-0001",
                        source_path="/media/movie.mp4",
                        output_path="/media/movie.hevc.mp4",
                        temp_output_path=None,
                        replacement_target_path=None,
                        preset="efficient",
                        output_mode="beside_original",
                        original_size_bytes=1000,
                        width=1920,
                        height=1080,
                        codec_name="h264",
                        codec_label="H.264",
                        reason="Needs transcode",
                        cleanup_review_required=False,
                    )
                ],
                skipped=[],
            )
            create_queued_run(plan, history=history)
            run = history.list_runs()[0]
            run.jobs[0].status = "success"
            run.jobs[0].output_size_bytes = 500
            history.upsert_run(run)

            history.clear()

            runs = history.list_runs()
            self.assertEqual(len(runs), 1)
            self.assertTrue(runs[0].jobs[0].hidden_from_history)

    def test_remove_job_deletes_single_job_and_empty_run(self) -> None:
        with TemporaryDirectory() as temp:
            history = HistoryStore(Path(temp) / "history.json")
            plan = PlanResult(
                settings=PlanSettings(preset="efficient", output_mode="beside_original"),
                jobs=[
                    PlanJob(
                        id="job-0001",
                        source_path="/media/movie.mp4",
                        output_path="/media/movie.hevc.mp4",
                        temp_output_path=None,
                        replacement_target_path=None,
                        preset="efficient",
                        output_mode="beside_original",
                        original_size_bytes=1000,
                        width=1920,
                        height=1080,
                        codec_name="h264",
                        codec_label="H.264",
                        reason="Needs transcode",
                        cleanup_review_required=False,
                    )
                ],
                skipped=[],
            )
            record = create_queued_run(plan, history=history)

            removed = history.remove_job(record.id, "job-0001")

            self.assertTrue(removed)
            self.assertEqual(history.list_runs(), [])

    def test_remove_job_can_target_duplicate_job_id_by_paths(self) -> None:
        with TemporaryDirectory() as temp:
            history = HistoryStore(Path(temp) / "history.json")
            history.upsert_run(
                RunRecord(
                    id="run-1",
                    created_at="2026-06-13T00:00:00+00:00",
                    status="success",
                    plan_summary={"jobs": 2},
                    settings={"output_mode": "beside_original"},
                    jobs=[
                        RunJobRecord(
                            job_id="job-0002",
                            source_path="/media/first.mp4",
                            output_path="/media/first.av1.mp4",
                            status="success",
                            cleanup_state="review_pending",
                            original_size_bytes=1000,
                        ),
                        RunJobRecord(
                            job_id="job-0002",
                            source_path="/media/second.mp4",
                            output_path="/media/second.av1.mp4",
                            status="success",
                            cleanup_state="review_pending",
                            original_size_bytes=1000,
                        ),
                    ],
                )
            )

            removed = history.remove_job(
                "run-1",
                "job-0002",
                source_path="/media/second.mp4",
                output_path="/media/second.av1.mp4",
            )
            runs = history.list_runs()

        self.assertTrue(removed)
        self.assertEqual(len(runs), 1)
        self.assertEqual(len(runs[0].jobs), 1)
        self.assertEqual(runs[0].jobs[0].source_path, "/media/first.mp4")

    def test_clear_except_hides_non_active_history_rows(self) -> None:
        with TemporaryDirectory() as temp:
            history = HistoryStore(Path(temp) / "history.json")
            first = RunRecord(
                id="old-run",
                created_at="2026-06-13T00:00:00+00:00",
                status="success",
                plan_summary={"jobs": 1},
                jobs=[
                    RunJobRecord(
                        job_id="job-0001",
                        source_path="/media/old.mp4",
                        output_path="/media/old.av1.mp4",
                        status="success",
                        cleanup_state="review_pending",
                        original_size_bytes=1000,
                        output_size_bytes=500,
                    )
                ],
            )
            active = RunRecord(
                id="active-run",
                created_at="2026-06-13T01:00:00+00:00",
                status="running",
                plan_summary={"jobs": 0},
                jobs=[],
            )
            history.upsert_run(first)
            history.upsert_run(active)

            history.clear_except("active-run")

            runs = history.list_runs()
            self.assertEqual(len(runs), 2)
            old = next(run for run in runs if run.id == "old-run")
            active = next(run for run in runs if run.id == "active-run")
            self.assertTrue(old.jobs[0].hidden_from_history)
            self.assertEqual(active.id, "active-run")

    def test_clear_except_active_pending_hides_terminal_history_jobs(self) -> None:
        with TemporaryDirectory() as temp:
            history = HistoryStore(Path(temp) / "history.json")
            old = RunRecord(
                id="old-run",
                created_at="2026-06-13T00:00:00+00:00",
                status="success",
                plan_summary={"jobs": 1},
                jobs=[
                    RunJobRecord(
                        job_id="job-0001",
                        source_path="/media/old.mp4",
                        output_path="/media/old.av1.mp4",
                        status="success",
                        cleanup_state="cleaned",
                        original_size_bytes=1000,
                        output_size_bytes=500,
                    )
                ],
            )
            active = RunRecord(
                id="active-run",
                created_at="2026-06-13T01:00:00+00:00",
                status="running",
                plan_summary={"jobs": 3},
                jobs=[
                    RunJobRecord(
                        job_id="job-0001",
                        source_path="/media/replaced.mp4",
                        output_path="/media/replaced.mp4",
                        status="success",
                        cleanup_state="cleaned",
                        original_size_bytes=1000,
                        output_size_bytes=500,
                    ),
                    RunJobRecord(
                        job_id="job-0002",
                        source_path="/media/pending.mp4",
                        output_path="/media/pending.av1.mp4",
                        status="success",
                        cleanup_state="review_pending",
                        original_size_bytes=1000,
                        output_size_bytes=500,
                    ),
                    RunJobRecord(
                        job_id="job-0003",
                        source_path="/media/queued.mp4",
                        output_path="/media/queued.av1.mp4",
                        status="queued",
                        cleanup_state="pending",
                        original_size_bytes=1000,
                    ),
                ],
            )
            history.upsert_run(old)
            history.upsert_run(active)

            history.clear_except_active_pending("active-run")

            runs = history.list_runs()
            self.assertEqual(len(runs), 2)
            old = next(run for run in runs if run.id == "old-run")
            active = next(run for run in runs if run.id == "active-run")
            self.assertTrue(old.jobs[0].hidden_from_history)
            self.assertEqual(
                [(job.job_id, job.hidden_from_history) for job in active.jobs],
                [("job-0001", True), ("job-0002", False), ("job-0003", False)],
            )
            self.assertEqual(active.plan_summary["jobs"], 3)

    def test_upsert_preserves_cleaned_state_from_stale_active_run_snapshot(self) -> None:
        with TemporaryDirectory() as temp:
            history = HistoryStore(Path(temp) / "history.json")
            cleaned = RunRecord(
                id="active-run",
                created_at="2026-06-13T01:00:00+00:00",
                status="running",
                plan_summary={"jobs": 1},
                jobs=[
                    RunJobRecord(
                        job_id="job-0001",
                        source_path="/media/movie.mp4",
                        output_path="/media/movie.mp4",
                        status="success",
                        cleanup_state="cleaned",
                        cleanup_result="Original already replaced",
                        reason="Original already replaced",
                        original_size_bytes=1000,
                    )
                ],
            )
            stale = RunRecord(
                id="active-run",
                created_at="2026-06-13T01:00:00+00:00",
                status="running",
                plan_summary={"jobs": 1},
                jobs=[
                    RunJobRecord(
                        job_id="job-0001",
                        source_path="/media/movie.mp4",
                        output_path="/media/.media-transcode-work/movie.av1.mp4",
                        status="success",
                        cleanup_state="review_pending",
                        original_size_bytes=1000,
                    )
                ],
            )
            history.upsert_run(cleaned)

            history.upsert_run(stale)

            job = history.list_runs()[0].jobs[0]
            self.assertEqual(job.cleanup_state, "cleaned")
            self.assertEqual(job.cleanup_result, "Original already replaced")
            self.assertEqual(job.output_path, "/media/movie.mp4")

    def test_upsert_preserves_terminal_job_status_from_stale_active_run_snapshot(self) -> None:
        with TemporaryDirectory() as temp:
            history = HistoryStore(Path(temp) / "history.json")
            completed = RunRecord(
                id="active-run",
                created_at="2026-06-13T01:00:00+00:00",
                status="running",
                plan_summary={"jobs": 1},
                jobs=[
                    RunJobRecord(
                        job_id="job-0001",
                        source_path="/media/movie.mp4",
                        output_path="/media/movie.av1.mp4",
                        status="success",
                        cleanup_state="review_pending",
                        original_size_bytes=1000,
                        output_size_bytes=400,
                        savings_bytes=600,
                        savings_ratio=0.6,
                        progress_percent=100.0,
                        validation_status="valid",
                        reason="Output validated",
                    )
                ],
            )
            stale = RunRecord(
                id="active-run",
                created_at="2026-06-13T01:00:00+00:00",
                status="running",
                plan_summary={"jobs": 1},
                jobs=[
                    RunJobRecord(
                        job_id="job-0001",
                        source_path="/media/movie.mp4",
                        output_path="/media/movie.av1.mp4",
                        status="running",
                        cleanup_state="pending",
                        original_size_bytes=1000,
                        progress_percent=50.0,
                        reason="Running",
                    )
                ],
            )
            history.upsert_run(completed)

            history.upsert_run(stale)

            job = history.list_runs()[0].jobs[0]
            self.assertEqual(job.status, "success")
            self.assertEqual(job.progress_percent, 100.0)
            self.assertEqual(job.output_size_bytes, 400)
            self.assertEqual(job.savings_bytes, 600)
            self.assertEqual(job.validation_status, "valid")
            self.assertEqual(job.cleanup_state, "review_pending")

    def test_upsert_preserves_not_enough_savings_from_stale_active_run_snapshot(self) -> None:
        with TemporaryDirectory() as temp:
            history = HistoryStore(Path(temp) / "history.json")
            terminal = RunRecord(
                id="active-run",
                created_at="2026-06-13T01:00:00+00:00",
                status="running",
                plan_summary={"jobs": 1},
                jobs=[
                    RunJobRecord(
                        job_id="job-0001",
                        source_path="/media/movie.mp4",
                        output_path="/media/.media-transcode-work/movie.av1.mp4",
                        status="success",
                        cleanup_state="not_enough_savings",
                        cleanup_result="Savings is below 20 percent",
                        reason="Savings is below 20 percent",
                        original_size_bytes=1000,
                    )
                ],
            )
            stale = RunRecord(
                id="active-run",
                created_at="2026-06-13T01:00:00+00:00",
                status="running",
                plan_summary={"jobs": 1},
                jobs=[
                    RunJobRecord(
                        job_id="job-0001",
                        source_path="/media/movie.mp4",
                        output_path="/media/.media-transcode-work/movie.av1.mp4",
                        status="success",
                        cleanup_state="refused",
                        cleanup_result="Savings is below 20 percent",
                        reason="Savings is below 20 percent",
                        original_size_bytes=1000,
                    )
                ],
            )
            history.upsert_run(terminal)

            history.upsert_run(stale)

            job = history.list_runs()[0].jobs[0]
            self.assertEqual(job.cleanup_state, "not_enough_savings")
            self.assertEqual(job.cleanup_result, "Savings is below 20 percent")

    def test_upsert_preserves_newly_appended_queued_job_from_stale_worker_snapshot(self) -> None:
        with TemporaryDirectory() as temp:
            history = HistoryStore(Path(temp) / "history.json")
            appended = RunRecord(
                id="active-run",
                created_at="2026-06-13T01:00:00+00:00",
                status="running",
                plan_summary={"jobs": 2},
                jobs=[
                    RunJobRecord(
                        job_id="job-0001",
                        source_path="/media/running.mp4",
                        output_path="/media/running.av1.mp4",
                        status="running",
                        cleanup_state="pending",
                        original_size_bytes=1000,
                    ),
                    RunJobRecord(
                        job_id="job-0002",
                        source_path="/media/appended.mp4",
                        output_path="/media/appended.av1.mp4",
                        status="queued",
                        cleanup_state="pending",
                        original_size_bytes=1000,
                    ),
                ],
            )
            stale_worker = RunRecord(
                id="active-run",
                created_at="2026-06-13T01:00:00+00:00",
                status="running",
                plan_summary={"jobs": 1},
                jobs=[
                    RunJobRecord(
                        job_id="job-0001",
                        source_path="/media/running.mp4",
                        output_path="/media/running.av1.mp4",
                        status="running",
                        cleanup_state="pending",
                        original_size_bytes=1000,
                        progress_percent=25,
                    )
                ],
            )
            history.upsert_run(appended)

            history.upsert_run(stale_worker)

            run = history.list_runs()[0]
            self.assertEqual(
                [(job.job_id, job.source_path, job.status) for job in run.jobs],
                [
                    ("job-0001", "/media/running.mp4", "running"),
                    ("job-0002", "/media/appended.mp4", "queued"),
                ],
            )
            self.assertEqual(run.plan_summary["jobs"], 2)

    def test_clear_hides_stale_pending_job_when_source_already_matches_output_size(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            output = root / ".media-transcode-work" / "movie.av1.mp4"
            source.write_bytes(b"x" * 500)
            history = HistoryStore(root / "history.json")
            active = RunRecord(
                id="active-run",
                created_at="2026-06-13T01:00:00+00:00",
                status="running",
                plan_summary={"jobs": 1},
                jobs=[
                    RunJobRecord(
                        job_id="job-0001",
                        source_path=str(source),
                        output_path=str(output),
                        status="success",
                        cleanup_state="review_pending",
                        original_size_bytes=1000,
                        output_size_bytes=500,
                        output_mode="replace_after_validation",
                    )
                ],
            )
            history.upsert_run(active)

            history.clear_except_active_pending("active-run")

            job = history.list_runs()[0].jobs[0]
            self.assertTrue(job.hidden_from_history)

    def test_list_runs_compacts_fat_analysis_recommendations_on_disk(self) -> None:
        """Opportunistic migration: fat windows/extra candidates stripped on read."""
        import json

        with TemporaryDirectory() as temp:
            path = Path(temp) / "history.json"
            fat_run = {
                "id": "run-fat",
                "created_at": "2026-07-01T00:00:00+00:00",
                "status": "success",
                "plan_summary": {"jobs": 1},
                "settings": {
                    "preset": "efficient",
                    "output_mode": "beside_original",
                    "analysis_recommendations": {
                        "/media/keep.mp4": {
                            "source_path": "/media/keep.mp4",
                            "status": "recommended",
                            "recommended_cq": 32,
                            "recommended_encoder": "av1_nvenc",
                            "windows": [{"start_seconds": 1, "duration_seconds": 8}],
                            "size_windows": [{"start_seconds": 2}],
                            "phase_timings": {"probe": 1.0},
                            "candidates": [
                                {
                                    "quality_value": 32,
                                    "encoder": "av1_nvenc",
                                    "vmaf_score": 95.0,
                                    "sample_vmaf_scores": [94, 96],
                                },
                                {
                                    "quality_value": 40,
                                    "encoder": "av1_nvenc",
                                    "vmaf_score": 90.0,
                                },
                            ],
                        },
                        "/media/not-in-run.mp4": {
                            "source_path": "/media/not-in-run.mp4",
                            "recommended_cq": 40,
                            "windows": [1],
                        },
                    },
                },
                "jobs": [
                    {
                        "job_id": "job-0001",
                        "source_path": "/media/keep.mp4",
                        "output_path": "/media/keep.av1.mp4",
                        "status": "success",
                        "cleanup_state": "review_pending",
                        "original_size_bytes": 1000,
                        "output_size_bytes": 400,
                        "output_mode": "beside_original",
                    }
                ],
            }
            path.write_text(json.dumps({"runs": [fat_run]}, indent=2), encoding="utf-8")
            history = HistoryStore(path)

            runs = history.list_runs()
            recs = runs[0].settings["analysis_recommendations"]
            self.assertEqual(set(recs), {"/media/keep.mp4"})
            keep = recs["/media/keep.mp4"]
            self.assertNotIn("windows", keep)
            self.assertNotIn("size_windows", keep)
            self.assertNotIn("phase_timings", keep)
            self.assertEqual(len(keep["candidates"]), 1)
            self.assertEqual(keep["candidates"][0]["quality_value"], 32)
            self.assertNotIn("sample_vmaf_scores", keep["candidates"][0])

            # Disk rewritten compact so subsequent reads stay small.
            on_disk = json.loads(path.read_text(encoding="utf-8"))
            disk_recs = on_disk["runs"][0]["settings"]["analysis_recommendations"]
            self.assertEqual(set(disk_recs), {"/media/keep.mp4"})
            self.assertNotIn("windows", disk_recs["/media/keep.mp4"])


if __name__ == "__main__":
    unittest.main()
