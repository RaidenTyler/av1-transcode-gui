from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
import unittest

from media_transcode_gui.analysis import AnalysisRecommendation
from media_transcode_gui.analysis_results import analysis_result_from_recommendations
from media_transcode_gui.analysis_queue import (
    ANALYSIS_KIND_BULK,
    ANALYSIS_KIND_MANUAL_CQ,
    ANALYSIS_STATUS_COMPLETE,
    ANALYSIS_STATUS_ERROR,
    ANALYSIS_STATUS_PAUSED,
    AnalysisQueueStore,
)
from media_transcode_gui.analysis_worker import AnalysisWorker
from media_transcode_gui.history import HistoryStore
from media_transcode_gui.models import ScanItem, ScanResult


class AnalysisQueueTest(unittest.TestCase):
    def test_queue_store_tracks_active_job_and_pause_request(self) -> None:
        with TemporaryDirectory() as temp:
            store = AnalysisQueueStore(Path(temp) / "analysis.sqlite3")
            job = store.create_job(
                kind=ANALYSIS_KIND_BULK,
                request={"scan_result": scan_result(Path(temp) / "one.mp4").to_dict()},
                preset="efficient",
                encoder="av1_nvenc",
            )

            paused = store.request_pause_after_current()
            status = store.status_payload()

        self.assertEqual(job.kind, ANALYSIS_KIND_BULK)
        self.assertIsNotNone(paused)
        self.assertTrue(status["running"])
        self.assertTrue(status["pause_after_current"])

    def test_queue_status_reads_saved_partial_result(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            one = root / "one.mp4"
            two = root / "two.mp4"
            one.write_bytes(b"x")
            two.write_bytes(b"x")
            store = AnalysisQueueStore(root / "analysis.sqlite3")
            scan = scan_result(one, two)
            queued = store.create_job(
                kind=ANALYSIS_KIND_BULK,
                request={"scan_result": scan.to_dict()},
                preset="efficient",
                encoder="av1_nvenc",
            )
            claimed = store.claim_next_job()
            self.assertIsNotNone(claimed)
            store.update_progress(
                queued.id,
                {
                    "running": True,
                    "preset": "efficient",
                    "encoder": "av1_nvenc",
                    "progress": {str(one): {"complete": True, "active": False}},
                },
            )
            store.update_job(
                queued.id,
                result=analysis_result_from_recommendations(
                    {str(one): recommendation_for(scan.items[0]).to_dict()},
                    preset="efficient",
                ),
            )
            status = store.status_payload()

        self.assertTrue(status["running"])
        self.assertIn(str(one), status["result"]["by_source"])
        self.assertNotIn(str(two), status["result"]["by_source"])

    def test_recover_interrupted_jobs_marks_running_jobs_failed(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            store = AnalysisQueueStore(root / "analysis.sqlite3")
            queued = store.create_job(
                kind=ANALYSIS_KIND_BULK,
                request={"scan_result": scan_result(root / "one.mp4").to_dict()},
                preset="efficient",
                encoder="av1_nvenc",
            )
            claimed = store.claim_next_job()
            self.assertIsNotNone(claimed)

            recovered_count = store.recover_interrupted_jobs("worker died")
            status = store.status_payload(store.get_job(queued.id))

        self.assertEqual(recovered_count, 1)
        self.assertEqual(status["status"], ANALYSIS_STATUS_ERROR)
        self.assertFalse(status["running"])
        self.assertEqual(status["error"], "worker died")

    def test_analysis_worker_pauses_after_current_file(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            one = root / "one.mp4"
            two = root / "two.mp4"
            one.write_bytes(b"x")
            two.write_bytes(b"x")
            scan = scan_result(one, two)
            store = AnalysisQueueStore(root / "analysis.sqlite3")
            history = HistoryStore(root / "history.json")
            store.create_job(
                kind=ANALYSIS_KIND_BULK,
                request={"scan_result": scan.to_dict(), "preset": "efficient", "encoder": "av1_nvenc"},
                preset="efficient",
                encoder="av1_nvenc",
            )
            store.request_pause_after_current()
            worker = AnalysisWorker(
                history=history,
                queue_store=store,
                state_dir=root,
                analyze_scan_fn=fake_bulk_analyze,
                poll_interval=0.01,
            )
            thread = threading.Thread(target=worker.run_forever, daemon=True)

            thread.start()
            for _ in range(100):
                status = store.status_payload()
                if status.get("status") == ANALYSIS_STATUS_PAUSED:
                    break
                time.sleep(0.02)
            worker.stop()
            thread.join(timeout=2)
            status = store.status_payload()

        self.assertEqual(status["status"], ANALYSIS_STATUS_PAUSED)
        self.assertFalse(status["running"])
        self.assertTrue(status["paused"])
        self.assertEqual(status["result"]["summary"]["total"], 1)
        self.assertIn(str(one), status["result"]["by_source"])
        self.assertIsNotNone(status["result"]["by_source"][str(one)].get("analyzed_at"))
        self.assertNotIn(str(two), status["result"]["by_source"])

    def test_analysis_worker_publishes_partial_result_while_running(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            one = root / "one.mp4"
            two = root / "two.mp4"
            one.write_bytes(b"x")
            two.write_bytes(b"x")
            scan = scan_result(one, two)
            store = AnalysisQueueStore(root / "analysis.sqlite3")
            history = HistoryStore(root / "history.json")
            store.create_job(
                kind=ANALYSIS_KIND_BULK,
                request={"scan_result": scan.to_dict(), "preset": "efficient", "encoder": "av1_nvenc"},
                preset="efficient",
                encoder="av1_nvenc",
            )
            first_complete = threading.Event()
            release_worker = threading.Event()

            def blocking_bulk_analyze(scan: ScanResult, **kwargs):
                progress_callback = kwargs["progress_callback"]
                progress_callback(
                    {
                        "type": "item_start",
                        "source_path": scan.items[0].path,
                        "file_index": 1,
                        "file_total": len(scan.items),
                        "candidate_total": 1,
                    }
                )
                progress_callback(
                    {
                        "type": "item_complete",
                        "source_path": scan.items[0].path,
                        "file_index": 1,
                        "file_total": len(scan.items),
                        "recommendation": recommendation_for(scan.items[0]).to_dict(),
                    }
                )
                first_complete.set()
                release_worker.wait(timeout=2)
                from media_transcode_gui.analysis import AnalysisResult

                return AnalysisResult(
                    preset=str(kwargs.get("preset") or "efficient"),
                    recommendations=[recommendation_for(item) for item in scan.items],
                )

            worker = AnalysisWorker(
                history=history,
                queue_store=store,
                state_dir=root,
                analyze_scan_fn=blocking_bulk_analyze,
                poll_interval=0.01,
            )
            thread = threading.Thread(target=worker.run_forever, daemon=True)

            thread.start()
            self.assertTrue(first_complete.wait(timeout=2))
            status = store.status_payload()
            release_worker.set()
            for _ in range(100):
                if store.status_payload().get("status") == ANALYSIS_STATUS_COMPLETE:
                    break
                time.sleep(0.02)
            worker.stop()
            thread.join(timeout=2)

        self.assertTrue(status["running"])
        self.assertIn(str(one), status["result"]["by_source"])
        self.assertNotIn(str(two), status["result"]["by_source"])

    def test_manual_cq_runs_in_analysis_worker(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            source.write_bytes(b"x")
            scan = scan_result(source)
            store = AnalysisQueueStore(root / "analysis.sqlite3")
            store.create_job(
                kind=ANALYSIS_KIND_MANUAL_CQ,
                request={
                    "scan_result": scan.to_dict(),
                    "source_path": str(source),
                    "quality_value": 36,
                    "preset": "efficient",
                    "encoder": "av1_nvenc",
                    "analysis_result": None,
                },
                preset="efficient",
                encoder="av1_nvenc",
            )
            worker = AnalysisWorker(
                queue_store=store,
                state_dir=root,
                analyze_manual_cq_fn=fake_manual_cq,
                poll_interval=0.01,
            )
            thread = threading.Thread(target=worker.run_forever, daemon=True)

            thread.start()
            for _ in range(100):
                status = store.status_payload()
                if status.get("status") == ANALYSIS_STATUS_COMPLETE:
                    break
                time.sleep(0.02)
            worker.stop()
            thread.join(timeout=2)
            status = store.status_payload()

        self.assertEqual(status["status"], ANALYSIS_STATUS_COMPLETE)
        self.assertEqual(status["result"]["by_source"][str(source)]["recommended_cq"], 36)
        self.assertIsNotNone(status["result"]["by_source"][str(source)].get("analyzed_at"))


def fake_bulk_analyze(scan: ScanResult, **kwargs):
    progress_callback = kwargs["progress_callback"]
    for index, item in enumerate(scan.items, start=1):
        progress_callback(
            {
                "type": "item_start",
                "source_path": item.path,
                "file_index": index,
                "file_total": len(scan.items),
                "candidate_total": 1,
            }
        )
        progress_callback(
            {
                "type": "item_complete",
                "source_path": item.path,
                "file_index": index,
                "file_total": len(scan.items),
                "recommendation": recommendation_for(item).to_dict(),
            }
        )
    from media_transcode_gui.analysis import AnalysisResult

    return AnalysisResult(
        preset=str(kwargs.get("preset") or "efficient"),
        recommendations=[recommendation_for(item) for item in scan.items],
    )


def fake_manual_cq(item: ScanItem, **kwargs) -> AnalysisRecommendation:
    return recommendation_for(item, quality_value=int(kwargs["quality_value"]))


def recommendation_for(item: ScanItem, quality_value: int = 36) -> AnalysisRecommendation:
    return AnalysisRecommendation(
        source_path=item.path,
        status="recommended",
        preset="efficient",
        target_savings_min=0.45,
        target_savings_max=0.60,
        windows=[],
        recommended_cq=quality_value,
        recommended_encoder="av1_nvenc",
        reason=f"Selected AV1 CQ {quality_value}",
    )


def scan_result(*paths: Path) -> ScanResult:
    items = [
        ScanItem(
            path=str(path),
            root_path=str(path.parent),
            relative_path=path.name,
            extension=path.suffix,
            size_bytes=path.stat().st_size if path.exists() else 1,
            codec_name="h264",
            codec_label="H.264",
            width=1920,
            height=1080,
            duration_seconds=60.0,
            bit_rate=1_000_000,
            action="convert",
            reason="Needs transcode",
        )
        for path in paths
    ]
    return ScanResult(
        input_paths=[str(path) for path in paths],
        include_subfolders=False,
        skip_hevc=True,
        skip_av1=True,
        items=items,
    )


if __name__ == "__main__":
    unittest.main()
