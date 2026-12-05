from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
import unittest

from media_transcode_gui.cleanup import cleanup_original
from media_transcode_gui.history import HistoryStore
from media_transcode_gui.models import PlanJob, PlanSettings, ScanItem, ScanResult, VideoProbe
from media_transcode_gui.plan import build_plan
from media_transcode_gui.queue_store import WorkerQueueStore
from media_transcode_gui.run import ExecutionResult, RunControl
from media_transcode_gui.worker import TranscodeWorker
from media_transcode_gui.worker_queue import WorkerQueueManager


class OperatorWorkflowTest(unittest.TestCase):
    def test_plan_worker_history_and_cleanup_replace_temp_fixture(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            source.write_bytes(b"x" * 1000)
            scan = scan_for(source)
            plan = build_plan(
                scan,
                PlanSettings(
                    preset="efficient",
                    output_mode="beside_original",
                    analysis_recommendations={
                        str(source): {
                            "status": "recommended",
                            "recommended_cq": 40,
                            "recommended_encoder": "av1_nvenc",
                            "estimated_output_size_bytes": 400,
                            "estimated_savings_ratio": 0.6,
                        },
                    },
                ),
            )
            history = HistoryStore(root / "history.json")
            queue_store = WorkerQueueStore(root / "worker-queue.sqlite3")
            manager = WorkerQueueManager(history=history, queue_store=queue_store, state_dir=root)
            run = manager.start(plan, encoder="av1_nvenc")
            worker = TranscodeWorker(
                history=history,
                queue_store=queue_store,
                state_dir=root,
                executor=successful_executor,
                probe=fake_av1_probe,
                poll_interval=0.01,
            )
            thread = threading.Thread(target=worker.run_forever, daemon=True)

            thread.start()
            for _ in range(150):
                stored = history.get_run(run.id)
                if stored and stored.status == "success":
                    break
                time.sleep(0.02)
            worker.stop()
            thread.join(timeout=2)
            stored = history.get_run(run.id)
            assert stored is not None
            job = stored.jobs[0]

            cleanup = cleanup_original(
                stored.id,
                job.job_id,
                history=history,
                probe=fake_av1_probe,
                source_path=job.source_path,
                output_path=job.output_path,
            )
            final = history.get_run(run.id)
            output_path = Path(job.output_path)
            source_size = source.stat().st_size
            output_exists = output_path.exists()

        assert final is not None
        self.assertEqual(plan.jobs[0].output_path, str(source.with_name("movie.av1.mp4")))
        self.assertEqual(job.status, "success")
        self.assertEqual(job.cleanup_state, "review_pending")
        self.assertTrue(cleanup.allowed)
        self.assertEqual(final.jobs[0].cleanup_state, "cleaned")
        self.assertEqual(final.jobs[0].output_path, str(source))
        self.assertEqual(source_size, 400)
        self.assertFalse(output_exists)


def scan_for(source: Path) -> ScanResult:
    return ScanResult(
        input_paths=[str(source.parent)],
        include_subfolders=False,
        skip_hevc=True,
        items=[
            ScanItem(
                path=str(source),
                root_path=str(source.parent),
                relative_path=source.name,
                extension=source.suffix,
                size_bytes=source.stat().st_size,
                codec_name="h264",
                codec_label="H.264",
                width=1920,
                height=1080,
                duration_seconds=10.0,
                bit_rate=1_000_000,
                action="convert",
                reason="Needs transcode",
            )
        ],
    )


def successful_executor(
    job: PlanJob,
    log_path: Path,
    _control: RunControl,
    progress_callback,
    encoder: str,
) -> ExecutionResult:
    Path(job.output_path).write_bytes(b"x" * 400)
    progress_callback(100.0)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text(f"fake ffmpeg {encoder}\n", encoding="utf-8")
    return ExecutionResult(0, "Transcode complete", encoder)


def fake_av1_probe(path: Path) -> VideoProbe:
    return VideoProbe("av1", "AV1", 1920, 1080, 10.0, 1_000_000, path.stat().st_size)


if __name__ == "__main__":
    unittest.main()
