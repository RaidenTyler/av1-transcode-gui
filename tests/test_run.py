from __future__ import annotations

from dataclasses import replace
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from media_transcode_gui.history import HistoryStore
from media_transcode_gui.models import PlanJob, PlanResult, PlanSettings, VideoProbe
from media_transcode_gui.run import (
    ExecutionResult,
    RunControl,
    _handle_progress_line,
    execute_ffmpeg_job,
    run_plan_sync,
)


class RunTest(unittest.TestCase):
    def test_run_updates_history_with_success_and_cleanup_candidate(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            output = root / "movie.hevc.mp4"
            source.write_bytes(b"x" * 1000)
            history = HistoryStore(root / "history.json")

            run = run_plan_sync(
                plan_for(source, output),
                history=history,
                state_dir=root / "state",
                executor=successful_executor,
                probe=fake_hevc_probe,
                encoder="libx265",
            )
            stored = history.get_run(run.id)

        self.assertEqual(run.status, "success")
        self.assertIsNotNone(stored)
        assert stored is not None
        self.assertEqual(stored.jobs[0].status, "success")
        self.assertEqual(stored.jobs[0].source_codec_label, "H.264")
        self.assertEqual(stored.jobs[0].cleanup_state, "review_pending")
        self.assertEqual(stored.jobs[0].output_size_bytes, 500)
        self.assertEqual(stored.jobs[0].savings_ratio, 0.5)

    def test_run_fails_when_validation_fails(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            output = root / "movie.hevc.mp4"
            source.write_bytes(b"x" * 1000)

            run = run_plan_sync(
                plan_for(source, output),
                state_dir=root / "state",
                executor=successful_executor,
                probe=fake_h264_probe,
                encoder="libx265",
            )

        self.assertEqual(run.status, "failed")
        self.assertEqual(run.jobs[0].status, "failed")
        self.assertEqual(run.jobs[0].validation_status, "invalid")

    def test_run_skips_encode_when_source_size_changed_since_plan(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            output = root / "movie.hevc.mp4"
            source.write_bytes(b"x" * 1000)
            plan = plan_for(source, output)
            # Stale plan: claim the source was twice as large (e.g. pre-pack-replace).
            plan = replace(
                plan,
                jobs=[replace(plan.jobs[0], original_size_bytes=2000)],
            )
            calls: list[str] = []

            def tracking_executor(job, log_path, control, progress_callback, encoder):
                calls.append(job.source_path)
                return successful_executor(job, log_path, control, progress_callback, encoder)

            run = run_plan_sync(
                plan,
                state_dir=root / "state",
                executor=tracking_executor,
                probe=fake_hevc_probe,
                encoder="libx265",
            )

        self.assertEqual(calls, [])
        self.assertEqual(run.jobs[0].status, "failed")
        self.assertIn("changed since plan", run.jobs[0].reason or "")
        self.assertFalse(output.exists())

    def test_failed_run_removes_partial_output_created_by_attempt(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            output = root / "movie.hevc.mp4"
            source.write_bytes(b"x" * 1000)

            run = run_plan_sync(
                plan_for(source, output),
                state_dir=root / "state",
                executor=failed_executor_with_partial_output,
                encoder="libx265",
            )

        self.assertEqual(run.status, "failed")
        self.assertFalse(output.exists())

    def test_failed_run_keeps_output_that_existed_before_attempt(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            output = root / "movie.hevc.mp4"
            source.write_bytes(b"x" * 1000)
            output.write_bytes(b"existing output")

            run = run_plan_sync(
                plan_for(source, output),
                state_dir=root / "state",
                executor=failed_executor_without_touching_output,
                encoder="libx265",
            )
            output_bytes = output.read_bytes()

        self.assertEqual(run.status, "failed")
        self.assertEqual(output_bytes, b"existing output")

    def test_executor_uses_job_encoder_before_global_encoder(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            output = root / "movie.av1.mp4"
            source.write_bytes(b"x" * 1000)
            job = plan_for(source, output).jobs[0]
            job = replace(job, encoder="av1_nvenc", audio_codecs=())
            popen = FakePopen()

            with patch("media_transcode_gui.run.subprocess.Popen", popen):
                result = execute_ffmpeg_job(
                    job,
                    root / "run.log",
                    RunControl(),
                    lambda _progress: None,
                    encoder="hevc_nvenc",
                )

        self.assertEqual(result.encoder, "av1_nvenc")
        self.assertIn("av1_nvenc", popen.command)
        self.assertNotIn("hevc_nvenc", popen.command)

    def test_legacy_job_probes_audio_before_building_command(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            output = root / "movie.av1.mp4"
            source.write_bytes(b"x" * 1000)
            job = plan_for(source, output).jobs[0]
            probe = VideoProbe(
                "h264",
                "H.264",
                16,
                16,
                1.0,
                1_000,
                source.stat().st_size,
                audio_codecs=("aac",),
            )
            popen = FakePopen()

            with (
                patch("media_transcode_gui.run.probe_file", return_value=probe),
                patch("media_transcode_gui.run.subprocess.Popen", popen),
            ):
                execute_ffmpeg_job(
                    job,
                    root / "run.log",
                    RunControl(),
                    lambda _progress: None,
                )

        self.assertNotIn("-c:a", popen.command)
        self.assertNotIn("-b:a", popen.command)

    def test_progress_parser_reports_percent_speed_and_eta(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            output = root / "movie.av1.mp4"
            source.write_bytes(b"x" * 1000)
            job = plan_for(source, output).jobs[0]
            updates = []
            state = {}

            _handle_progress_line("out_time_ms=500000", job, updates.append, state)
            _handle_progress_line("speed=2.0x", job, updates.append, state)

        self.assertAlmostEqual(updates[0]["percent"], 50.0)
        self.assertEqual(updates[1]["speed"], 2.0)
        self.assertEqual(updates[1]["eta_seconds"], 0)

    def test_progress_parser_marks_unknown_duration_indeterminate(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            output = root / "movie.av1.mp4"
            source.write_bytes(b"x" * 1000)
            job = replace(plan_for(source, output).jobs[0], duration_seconds=None)
            updates = []

            _handle_progress_line("speed=1.5x", job, updates.append, {})
            _handle_progress_line("out_time_us=500000", job, updates.append, {})

        self.assertEqual(updates, [{"speed": 1.5, "indeterminate": True}, {"indeterminate": True}])


def plan_for(source: Path, output: Path) -> PlanResult:
    return PlanResult(
        settings=PlanSettings("efficient", "beside_original"),
        jobs=[
            PlanJob(
                id="job-0001",
                source_path=str(source),
                output_path=str(output),
                temp_output_path=None,
                replacement_target_path=None,
                preset="efficient",
                output_mode="beside_original",
                original_size_bytes=source.stat().st_size,
                width=16,
                height=16,
                codec_name="h264",
                codec_label="H.264",
                reason="Needs transcode",
                cleanup_review_required=False,
                duration_seconds=1.0,
            )
        ],
        skipped=[],
    )


def successful_executor(
    job: PlanJob,
    log_path: Path,
    control: RunControl,
    progress_callback,
    encoder: str,
) -> ExecutionResult:
    Path(job.output_path).write_bytes(b"x" * 500)
    progress_callback(100.0)
    log_path.write_text("fake ffmpeg\n", encoding="utf-8")
    return ExecutionResult(0, "Transcode complete", encoder)


def failed_executor_with_partial_output(
    job: PlanJob,
    log_path: Path,
    control: RunControl,
    progress_callback,
    encoder: str,
) -> ExecutionResult:
    del control, progress_callback
    Path(job.output_path).write_bytes(b"partial")
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text("fake ffmpeg failed\n", encoding="utf-8")
    return ExecutionResult(1, "ffmpeg failed", encoder)


def failed_executor_without_touching_output(
    job: PlanJob,
    log_path: Path,
    control: RunControl,
    progress_callback,
    encoder: str,
) -> ExecutionResult:
    del job, control, progress_callback
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text("fake ffmpeg failed\n", encoding="utf-8")
    return ExecutionResult(1, "ffmpeg failed", encoder)


class FakePopen:
    def __init__(self) -> None:
        self.command: list[str] = []

    def __call__(self, command, **_kwargs):
        self.command = list(command)
        return FakeProcess()


class FakeProcess:
    def __init__(self) -> None:
        self.stdout = StringIO("progress=end\n")

    def wait(self) -> int:
        return 0

    def terminate(self) -> None:
        pass


def fake_hevc_probe(path: Path) -> VideoProbe:
    return VideoProbe("hevc", "HEVC", 16, 16, 1.0, 1_000, path.stat().st_size)


def fake_h264_probe(path: Path) -> VideoProbe:
    return VideoProbe("h264", "H.264", 16, 16, 1.0, 1_000, path.stat().st_size)


if __name__ == "__main__":
    unittest.main()
