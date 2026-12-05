"""Tests for history pagination, session slimming, pruning, path safety and user-facing messages."""

from __future__ import annotations

import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from media_transcode_gui.analysis_decisions import AnalysisDecisionStore
from media_transcode_gui.analysis_queue import (
    ANALYSIS_KIND_BULK,
    ANALYSIS_STATUS_COMPLETE,
    AnalysisQueueStore,
)
from media_transcode_gui.history import HistoryStore
from media_transcode_gui.models import PlanJob, PlanResult, PlanSettings, RunJobRecord, RunRecord
from media_transcode_gui.operator_copy import operator_message_for_reason
from media_transcode_gui.path_safety import cleanup_path_refusal, is_protected_library_path
from media_transcode_gui.payload_compact import compact_run_dict
from media_transcode_gui.session import normalize_session
from media_transcode_gui.validation import verify_plan_source
from media_transcode_gui.worker import TranscodeWorker
from media_transcode_gui.run import ExecutionResult


class HistoryPaginationTest(unittest.TestCase):
    def test_select_runs_prefers_newest_and_protects_active(self) -> None:
        with TemporaryDirectory() as temp:
            history = HistoryStore(Path(temp) / "history.json")
            for index in range(5):
                history.upsert_run(
                    RunRecord(
                        id=f"run-{index}",
                        created_at=f"2026-07-0{index + 1}T00:00:00+00:00",
                        status="success",
                        plan_summary={"jobs": 1},
                        jobs=[
                            RunJobRecord(
                                job_id="job-0001",
                                source_path=f"/media/a{index}.mp4",
                                output_path=f"/media/a{index}.av1.mp4",
                                status="success",
                                cleanup_state="cleaned",
                                original_size_bytes=1000,
                                output_size_bytes=400,
                                output_mode="beside_original",
                            )
                        ],
                    )
                )
            selected = history.select_runs(limit=2, protect_run_id="run-0")
            ids = [run.id for run in selected]
            self.assertIn("run-0", ids)
            self.assertEqual(len(ids), 2)
            self.assertEqual(ids[0], "run-0")

    def test_hide_settled_jobs_soft_archives(self) -> None:
        with TemporaryDirectory() as temp:
            history = HistoryStore(Path(temp) / "history.json")
            history.upsert_run(
                RunRecord(
                    id="run-old",
                    created_at="2020-01-01T00:00:00+00:00",
                    completed_at="2020-01-01T01:00:00+00:00",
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
                            output_size_bytes=400,
                            output_mode="beside_original",
                            ended_at="2020-01-01T01:00:00+00:00",
                        )
                    ],
                )
            )
            hidden = history.hide_settled_jobs(older_than_days=30)
            self.assertEqual(hidden, 1)
            run = history.get_run("run-old")
            assert run is not None
            self.assertTrue(run.jobs[0].hidden_from_history)


class SessionSlimTest(unittest.TestCase):
    def test_normalize_session_strips_scan_noise_and_plan_analysis_fat(self) -> None:
        session = normalize_session(
            {
                "scan_result": {
                    "items": [
                        {
                            "path": "/videos/a.mp4",
                            "size_bytes": 100,
                            "action": "convert",
                            "unexpected_blob": {"x": 1},
                        }
                    ],
                    "input_paths": ["/data"],
                },
                "plan_result": {
                    "settings": {
                        "preset": "efficient",
                        "output_mode": "beside_original",
                        "analysis_recommendations": {
                            "/videos/a.mp4": {
                                "source_path": "/videos/a.mp4",
                                "recommended_cq": 32,
                                "windows": [1],
                                "candidates": [
                                    {"quality_value": 32, "encoder": "av1_nvenc"},
                                    {"quality_value": 40, "encoder": "av1_nvenc"},
                                ],
                            },
                            "/videos/other.mp4": {"source_path": "/videos/other.mp4"},
                        },
                    },
                    "jobs": [{"source_path": "/videos/a.mp4", "id": "job-0001"}],
                    "skipped": [],
                },
                "analysis_result": {
                    "recommendations": [
                        {
                            "source_path": "/videos/a.mp4",
                            "windows": [1],
                            "recommended_cq": 32,
                            "candidates": [
                                {"quality_value": 32, "encoder": "av1_nvenc"},
                                {"quality_value": 40, "encoder": "av1_nvenc"},
                            ],
                        }
                    ]
                },
            }
        )
        self.assertNotIn("unexpected_blob", session["scan_result"]["items"][0])
        recs = session["plan_result"]["settings"]["analysis_recommendations"]
        self.assertEqual(set(recs), {"/videos/a.mp4"})
        self.assertNotIn("windows", recs["/videos/a.mp4"])
        self.assertEqual(len(recs["/videos/a.mp4"]["candidates"]), 1)
        analysis = session["analysis_result"]["recommendations"][0]
        self.assertEqual(analysis["windows"], [1])
        self.assertEqual(len(analysis["candidates"]), 2)


class PlanImpactTest(unittest.TestCase):
    def test_plan_summary_includes_impact(self) -> None:
        plan = PlanResult(
            settings=PlanSettings(preset="efficient", output_mode="beside_original"),
            jobs=[
                PlanJob(
                    id="job-0001",
                    source_path="/media/a.mp4",
                    output_path="/media/a.av1.mp4",
                    temp_output_path=None,
                    replacement_target_path=None,
                    preset="efficient",
                    output_mode="beside_original",
                    original_size_bytes=1000,
                    width=16,
                    height=16,
                    codec_name="h264",
                    codec_label="H.264",
                    reason="Needs transcode",
                    cleanup_review_required=False,
                    duration_seconds=10.0,
                    estimated_output_size_bytes=400,
                    estimated_savings_ratio=0.6,
                )
            ],
            skipped=[],
        )
        impact = plan.summary["impact"]
        self.assertEqual(impact["total_original_size_bytes"], 1000)
        self.assertEqual(impact["estimated_output_size_bytes"], 400)
        self.assertEqual(impact["estimated_savings_bytes"], 600)
        self.assertAlmostEqual(impact["estimated_savings_ratio"], 0.6)
        self.assertEqual(impact["total_duration_seconds"], 10.0)


class OperatorCopyTest(unittest.TestCase):
    def test_stale_source_message_has_rescan_action(self) -> None:
        message = operator_message_for_reason(
            "Source file changed since plan (plan had 2000 bytes, file is now 1000 bytes). "
            "Re-scan and re-analyze before transcoding."
        )
        self.assertEqual(message["kind"], "stale_source")
        self.assertEqual(message["action"], "rescan")


class PathSafetyTest(unittest.TestCase):
    def test_protected_library_path_allowed_by_default(self) -> None:
        path = "/media/user/Videos/Protected Library/Demo/Demo.mp4"
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MEDIA_TRANSCODE_PROTECT_LIBRARY", None)
            self.assertFalse(is_protected_library_path(path))
            self.assertIsNone(cleanup_path_refusal(path))

    def test_opt_in_protection_blocks_protected_library(self) -> None:
        path = "/media/user/Videos/Protected Library/Demo/Demo.mp4"
        with mock.patch.dict(os.environ, {"MEDIA_TRANSCODE_PROTECT_LIBRARY": "1"}):
            self.assertTrue(is_protected_library_path(path))
            refusal = cleanup_path_refusal(path)
            self.assertIsNotNone(refusal)
            assert refusal is not None
            self.assertIn("PROTECT_LIBRARY", refusal)


class PayloadBudgetRegressionTest(unittest.TestCase):
    def test_fat_run_serializes_under_budget(self) -> None:
        fat_candidates = [
            {
                "quality_value": cq,
                "encoder": "av1_nvenc",
                "sample_vmaf_scores": list(range(20)),
                "windows": [{"start": i} for i in range(8)],
            }
            for cq in range(20, 45)
        ]
        recs = {
            f"/videos/movie-{index}.mp4": {
                "source_path": f"/videos/movie-{index}.mp4",
                "status": "recommended",
                "recommended_cq": 32,
                "recommended_encoder": "av1_nvenc",
                "windows": [{"start_seconds": i} for i in range(16)],
                "size_windows": [{"start_seconds": i} for i in range(16)],
                "phase_timings": {"probe": 1.2, "encode": 9.9},
                "matched_history": [{"id": f"h-{index}"}],
                "candidates": fat_candidates,
            }
            for index in range(40)
        }
        jobs = [
            {
                "job_id": f"job-{index:04d}",
                "source_path": f"/videos/movie-{index}.mp4",
                "output_path": f"/videos/movie-{index}.av1.mp4",
                "status": "success",
                "cleanup_state": "review_pending",
                "original_size_bytes": 1_000_000,
                "output_size_bytes": 400_000,
            }
            for index in range(5)
        ]
        run = {
            "id": "run-fat",
            "jobs": jobs,
            "settings": {"analysis_recommendations": recs},
        }
        compact = compact_run_dict(run)
        raw = json.dumps(run)
        slim = json.dumps(compact)
        self.assertLess(len(slim), 50_000)
        self.assertLess(len(slim), len(raw) * 0.2)
        kept = compact["settings"]["analysis_recommendations"]
        self.assertEqual(len(kept), 5)
        for rec in kept.values():
            self.assertNotIn("windows", rec)
            self.assertEqual(len(rec.get("candidates") or []), 1)


class AnalysisQueuePruneTest(unittest.TestCase):
    def test_prune_terminal_keeps_latest(self) -> None:
        with TemporaryDirectory() as temp:
            store = AnalysisQueueStore(Path(temp) / "analysis-queue.sqlite3")
            ids = []
            for index in range(5):
                job = store.create_job(
                    kind=ANALYSIS_KIND_BULK,
                    request={"paths": [f"/videos/{index}.mp4"]},
                    preset="efficient",
                    encoder="av1_nvenc",
                )
                ids.append(job.id)
                store.update_job(
                    job.id,
                    status=ANALYSIS_STATUS_COMPLETE,
                    result={"ok": True},
                    completed=True,
                )
            result = store.prune_terminal_jobs(keep_latest=2)
            self.assertEqual(result["deleted_jobs"], 3)
            self.assertEqual(result["kept"], 2)
            remaining = [store.get_job(job_id) for job_id in ids]
            self.assertEqual(sum(1 for job in remaining if job is not None), 2)


class AnalysisDecisionsPruneTest(unittest.TestCase):
    def test_prune_drops_missing_and_caps(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            existing = root / "keep.mp4"
            existing.write_bytes(b"x")
            store = AnalysisDecisionStore(root / "decisions.json")
            decisions = []
            for index in range(5):
                path = str(existing if index == 4 else root / f"missing-{index}.mp4")
                decisions.append(
                    {
                        "identity": {"path": path, "size_bytes": 1},
                        "preset": "efficient",
                        "encoder": "av1_nvenc",
                        "status": "not_worth",
                        "recommendation": {"status": "not_worth", "source_path": path},
                    }
                )
            store.write_decisions(decisions)
            result = store.prune(max_entries=10, drop_missing_paths=True)
            self.assertEqual(result["dropped_missing"], 4)
            self.assertEqual(result["after"], 1)


class WorkerGateTest(unittest.TestCase):
    def test_worker_execute_refuses_stale_source_without_ffmpeg(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            output = root / "movie.av1.mp4"
            source.write_bytes(b"x" * 1000)
            history = HistoryStore(root / "history.json")
            plan = PlanResult(
                settings=PlanSettings(preset="efficient", output_mode="beside_original"),
                jobs=[
                    PlanJob(
                        id="job-0001",
                        source_path=str(source),
                        output_path=str(output),
                        temp_output_path=None,
                        replacement_target_path=None,
                        preset="efficient",
                        output_mode="beside_original",
                        original_size_bytes=2000,
                        width=16,
                        height=16,
                        codec_name="h264",
                        codec_label="H.264",
                        reason="Needs transcode",
                        cleanup_review_required=False,
                    )
                ],
                skipped=[],
            )
            run = RunRecord(
                id="run-stale",
                created_at="2026-07-13T00:00:00+00:00",
                status="queued",
                plan_summary=plan.summary,
                jobs=[
                    RunJobRecord(
                        job_id="job-0001",
                        source_path=str(source),
                        output_path=str(output),
                        status="queued",
                        cleanup_state="pending",
                        original_size_bytes=2000,
                        output_mode="beside_original",
                    )
                ],
            )
            history.upsert_run(run)
            calls: list[str] = []

            def fake_executor(job, log_path, control, progress_callback, encoder):
                calls.append(job.source_path)
                return ExecutionResult(returncode=0, reason="ok")

            worker = TranscodeWorker(
                history=history,
                state_dir=root / "state",
                executor=fake_executor,
            )
            worker._execute_job(run, run.jobs[0], plan.jobs[0], "libx265")
            stored = history.get_run("run-stale")
            assert stored is not None
            self.assertEqual(calls, [])
            self.assertEqual(stored.jobs[0].status, "failed")
            self.assertIn("changed since plan", stored.jobs[0].reason or "")
            check = verify_plan_source(plan.jobs[0])
            self.assertFalse(check.ok)


if __name__ == "__main__":
    unittest.main()
