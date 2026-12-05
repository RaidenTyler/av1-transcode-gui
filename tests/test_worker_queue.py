from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import threading
import time
import unittest

from media_transcode_gui.history import HistoryStore
from media_transcode_gui.models import PlanJob, PlanResult, PlanSettings, VideoProbe
from media_transcode_gui.queue_store import COMMAND_PAUSE, WorkerQueueStore
from media_transcode_gui.run import ExecutionResult, RunControl, create_queued_run
from media_transcode_gui.worker import TranscodeWorker
from media_transcode_gui.worker_queue import WorkerQueueManager


class WorkerQueueTest(unittest.TestCase):
    def test_queue_store_round_trips_plan_and_commands(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            output = root / "movie.av1.mp4"
            source.write_bytes(b"x" * 1000)
            store = WorkerQueueStore(root / "queue.sqlite3")
            plan = plan_for(source, output)

            store.save_plan("run-1", plan, encoder="libx265")
            command = store.enqueue_command(COMMAND_PAUSE, run_id="run-1")
            loaded = store.load_plan("run-1")
            pending = store.pending_commands("run-1")
            store.mark_command_handled(command.id)
            pending_after_handle = store.pending_commands("run-1")

        self.assertIsNotNone(loaded)
        assert loaded is not None
        self.assertEqual(loaded[0].jobs[0].source_path, str(source))
        self.assertEqual(loaded[1], "libx265")
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending_after_handle, [])

    def test_manager_start_append_and_control_are_durable(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source_one = root / "movie-one.mp4"
            source_two = root / "movie-two.mp4"
            output_one = root / "movie-one.av1.mp4"
            output_two = root / "movie-two.av1.mp4"
            source_one.write_bytes(b"x" * 1000)
            source_two.write_bytes(b"x" * 1000)
            history = HistoryStore(root / "history.json")
            store = WorkerQueueStore(root / "queue.sqlite3")
            manager = WorkerQueueManager(history=history, queue_store=store)

            queued = manager.start(plan_for(source_one, output_one), encoder="libx265")
            appended = manager.append(queued.id, plan_for(source_two, output_two))
            paused = manager.pause(queued.id)
            with self.assertRaises(RuntimeError):
                manager.pause("other-run")
            pending = store.pending_commands(queued.id)
            has_plan = store.has_plan(queued.id)

        self.assertEqual([job.job_id for job in appended.jobs], ["job-0001", "job-0002"])
        self.assertIsNotNone(paused)
        assert paused is not None
        self.assertEqual(paused.status, "paused")
        self.assertTrue(has_plan)
        self.assertEqual([command.command for command in pending], ["pause"])

    def test_manager_append_allocates_after_saved_plan_jobs(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source_one = root / "movie-one.mp4"
            source_two = root / "movie-two.mp4"
            source_three = root / "movie-three.mp4"
            output_one = root / "movie-one.av1.mp4"
            output_two = root / "movie-two.av1.mp4"
            output_three = root / "movie-three.av1.mp4"
            for source in (source_one, source_two, source_three):
                source.write_bytes(b"x" * 1000)
            history = HistoryStore(root / "history.json")
            store = WorkerQueueStore(root / "queue.sqlite3")
            manager = WorkerQueueManager(history=history, queue_store=store)
            queued = manager.start(plan_for(source_one, output_one), encoder="libx265")
            stored_plan, encoder = store.load_plan(queued.id) or (None, "")
            assert stored_plan is not None
            stored_plan.jobs.append(replace(plan_for(source_two, output_two).jobs[0], id="job-0002"))
            store.save_plan(queued.id, stored_plan, encoder=encoder)

            appended = manager.append(queued.id, plan_for(source_three, output_three))
            saved_plan, _encoder = store.load_plan(queued.id) or (None, "")

        assert saved_plan is not None
        self.assertEqual(appended.jobs[-1].job_id, "job-0003")
        self.assertEqual(saved_plan.jobs[-1].id, "job-0003")

    def test_queue_store_rejects_duplicate_plan_job_ids(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source_one = root / "movie-one.mp4"
            source_two = root / "movie-two.mp4"
            output_one = root / "movie-one.av1.mp4"
            output_two = root / "movie-two.av1.mp4"
            source_one.write_bytes(b"x" * 1000)
            source_two.write_bytes(b"x" * 1000)
            store = WorkerQueueStore(root / "queue.sqlite3")
            plan = plan_for(source_one, output_one)
            plan.jobs.append(replace(plan_for(source_two, output_two).jobs[0], id="job-0001"))

            with self.assertRaisesRegex(ValueError, "duplicate id"):
                store.save_plan("run-1", plan, encoder="libx265")

    def test_queue_store_rejects_duplicate_plan_sources(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            output_one = root / "movie-one.av1.mp4"
            output_two = root / "movie-two.av1.mp4"
            source.write_bytes(b"x" * 1000)
            store = WorkerQueueStore(root / "queue.sqlite3")
            plan = plan_for(source, output_one)
            plan.jobs.append(replace(plan_for(source, output_two).jobs[0], id="job-0002"))

            with self.assertRaisesRegex(ValueError, "duplicate source_path"):
                store.save_plan("run-1", plan, encoder="libx265")

    def test_manager_append_duplicate_source_does_not_create_history_only_job(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            output_one = root / "movie-one.av1.mp4"
            output_two = root / "movie-two.av1.mp4"
            source.write_bytes(b"x" * 1000)
            history = HistoryStore(root / "history.json")
            store = WorkerQueueStore(root / "queue.sqlite3")
            manager = WorkerQueueManager(history=history, queue_store=store)
            queued = manager.start(plan_for(source, output_one), encoder="libx265")

            with self.assertRaisesRegex(ValueError, "duplicate source_path"):
                manager.append(queued.id, plan_for(source, output_two))
            stored_run = history.get_run(queued.id)
            saved_plan, _encoder = store.load_plan(queued.id) or (None, "")

        assert stored_run is not None
        assert saved_plan is not None
        self.assertEqual(len(stored_run.jobs), 1)
        self.assertEqual(len(saved_plan.jobs), 1)
        self.assertEqual(stored_run.jobs[0].output_path, str(output_one))
        self.assertEqual(saved_plan.jobs[0].output_path, str(output_one))

    def test_manager_append_preserves_running_job_and_weird_filenames(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source_one = root / "Movie [1080p] (final) #1's cut.wmv"
            source_two = root / "Next.File - [weird] #2.avi"
            output_one = root / "Movie [1080p] (final) #1's cut.av1.mp4"
            output_two = root / "Next.File - [weird] #2.av1.mp4"
            source_one.write_bytes(b"x" * 1000)
            source_two.write_bytes(b"x" * 1000)
            history = HistoryStore(root / "history.json")
            store = WorkerQueueStore(root / "queue.sqlite3")
            manager = WorkerQueueManager(history=history, queue_store=store)
            queued = manager.start(plan_for(source_one, output_one), encoder="libx265")
            running = history.get_run(queued.id)
            assert running is not None
            running.status = "running"
            running.jobs[0].status = "running"
            running.jobs[0].progress_percent = 42.0
            history.upsert_run(running)

            appended = manager.append(queued.id, plan_for(source_two, output_two))
            saved_plan, _encoder = store.load_plan(queued.id) or (None, "")

        assert saved_plan is not None
        self.assertEqual(appended.status, "running")
        self.assertEqual([job.job_id for job in appended.jobs], ["job-0001", "job-0002"])
        self.assertEqual([job.status for job in appended.jobs], ["running", "queued"])
        self.assertEqual([job.source_path for job in appended.jobs], [str(source_one), str(source_two)])
        self.assertEqual([job.output_path for job in appended.jobs], [str(output_one), str(output_two)])
        self.assertEqual([job.id for job in saved_plan.jobs], ["job-0001", "job-0002"])
        self.assertEqual([job.source_path for job in saved_plan.jobs], [str(source_one), str(source_two)])

    def test_manager_remove_waiting_job_while_first_job_is_running(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source_one = root / "running movie.mp4"
            source_two = root / "waiting movie.mp4"
            output_one = root / "running movie.av1.mp4"
            output_two = root / "waiting movie.av1.mp4"
            source_one.write_bytes(b"x" * 1000)
            source_two.write_bytes(b"x" * 1000)
            history = HistoryStore(root / "history.json")
            store = WorkerQueueStore(root / "queue.sqlite3")
            manager = WorkerQueueManager(history=history, queue_store=store)
            queued = manager.start(plan_for(source_one, output_one), encoder="libx265")
            manager.append(queued.id, plan_for(source_two, output_two))
            running = history.get_run(queued.id)
            assert running is not None
            running.status = "running"
            running.jobs[0].status = "running"
            running.jobs[0].progress_percent = 12.0
            running.jobs[1].status = "queued"
            history.upsert_run(running)

            updated = manager.remove_job(queued.id, "job-0002")
            saved_plan, _encoder = store.load_plan(queued.id) or (None, "")

        assert saved_plan is not None
        self.assertEqual(updated.status, "running")
        self.assertEqual([(job.job_id, job.status) for job in updated.jobs], [("job-0001", "running")])
        self.assertEqual([job.id for job in saved_plan.jobs], ["job-0001"])
        self.assertEqual(saved_plan.jobs[0].source_path, str(source_one))

    def test_manager_refuses_to_remove_running_job(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "running movie.mp4"
            output = root / "running movie.av1.mp4"
            source.write_bytes(b"x" * 1000)
            history = HistoryStore(root / "history.json")
            store = WorkerQueueStore(root / "queue.sqlite3")
            manager = WorkerQueueManager(history=history, queue_store=store)
            queued = manager.start(plan_for(source, output), encoder="libx265")
            running = history.get_run(queued.id)
            assert running is not None
            running.status = "running"
            running.jobs[0].status = "running"
            history.upsert_run(running)

            with self.assertRaisesRegex(RuntimeError, "Only waiting jobs"):
                manager.remove_job(queued.id, "job-0001")
            stored_run = history.get_run(queued.id)
            saved_plan, _encoder = store.load_plan(queued.id) or (None, "")

        assert stored_run is not None
        assert saved_plan is not None
        self.assertEqual([(job.job_id, job.status) for job in stored_run.jobs], [("job-0001", "running")])
        self.assertEqual([job.id for job in saved_plan.jobs], ["job-0001"])

    def test_worker_keeps_running_job_when_waiting_job_is_added_then_removed(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source_one = root / "Running [sample] #1's cut.mp4"
            source_two = root / "Waiting [sample] #2.avi"
            output_one = root / "Running [sample] #1's cut.av1.mp4"
            output_two = root / "Waiting [sample] #2.av1.mp4"
            source_one.write_bytes(b"x" * 1000)
            source_two.write_bytes(b"x" * 1000)
            history = HistoryStore(root / "history.json")
            store = WorkerQueueStore(root / "queue.sqlite3")
            manager = WorkerQueueManager(history=history, queue_store=store, state_dir=root)
            queued = manager.start(plan_for(source_one, output_one), encoder="libx265")
            job_started = threading.Event()
            release_job = threading.Event()
            executed: list[str] = []

            def blocking_executor(job, log_path, control, progress_callback, encoder):
                executed.append(job.source_path)
                progress_callback(25.0)
                job_started.set()
                if not release_job.wait(timeout=3):
                    return ExecutionResult(1, "Timed out waiting for test release", encoder)
                return successful_executor(job, log_path, control, progress_callback, encoder)

            worker = TranscodeWorker(
                history=history,
                queue_store=store,
                state_dir=root,
                executor=blocking_executor,
                probe=fake_av1_probe,
                poll_interval=0.01,
            )
            thread = threading.Thread(target=worker.run_forever, daemon=True)

            thread.start()
            self.assertTrue(job_started.wait(timeout=3))
            manager.append(queued.id, plan_for(source_two, output_two))
            removed = manager.remove_job(queued.id, "job-0002")
            release_job.set()
            for _ in range(150):
                stored = history.get_run(queued.id)
                if stored and stored.status == "success":
                    break
                time.sleep(0.02)
            worker.stop()
            thread.join(timeout=2)
            stored = history.get_run(queued.id)
            saved_plan, _encoder = store.load_plan(queued.id) or (None, "")
            stored_output_exists = Path(stored.jobs[0].output_path).exists() if stored else False
            removed_output_exists = output_two.exists()

        assert stored is not None
        assert saved_plan is not None
        self.assertEqual([(job.job_id, job.status) for job in removed.jobs], [("job-0001", "running")])
        self.assertEqual(executed, [str(source_one)])
        self.assertEqual(stored.status, "success")
        self.assertEqual([(job.job_id, job.status) for job in stored.jobs], [("job-0001", "success")])
        self.assertEqual([job.id for job in saved_plan.jobs], ["job-0001"])
        self.assertTrue(stored_output_exists)
        self.assertFalse(removed_output_exists)

    def test_manager_active_run_restores_jobs_missing_from_history(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source_one = root / "movie-one.mp4"
            source_two = root / "movie-two.mp4"
            output_one = root / "movie-one.av1.mp4"
            output_two = root / "movie-two.av1.mp4"
            source_one.write_bytes(b"x" * 1000)
            source_two.write_bytes(b"x" * 1000)
            history = HistoryStore(root / "history.json")
            store = WorkerQueueStore(root / "queue.sqlite3")
            manager = WorkerQueueManager(history=history, queue_store=store)
            queued = manager.start(plan_for(source_one, output_one), encoder="libx265")
            manager.append(queued.id, plan_for(source_two, output_two))
            stale_run = history.get_run(queued.id)
            assert stale_run is not None
            stale_run.jobs = stale_run.jobs[:1]
            stale_run.plan_summary = {**stale_run.plan_summary, "jobs": 1}
            history.upsert_run(stale_run, preserve_new_queued_jobs=False)

            active = manager.active_run()
            stored = history.get_run(queued.id)

        assert active is not None
        assert stored is not None
        self.assertEqual(len(active.jobs), 2)
        self.assertEqual(len(stored.jobs), 2)
        self.assertEqual(stored.jobs[1].source_path, str(source_two))

    def test_manager_append_repairs_stale_history_before_adding_job(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source_one = root / "movie-one.mp4"
            source_two = root / "movie-two.mp4"
            source_three = root / "movie-three.mp4"
            output_one = root / "movie-one.av1.mp4"
            output_two = root / "movie-two.av1.mp4"
            output_three = root / "movie-three.av1.mp4"
            for source in (source_one, source_two, source_three):
                source.write_bytes(b"x" * 1000)
            history = HistoryStore(root / "history.json")
            store = WorkerQueueStore(root / "queue.sqlite3")
            manager = WorkerQueueManager(history=history, queue_store=store)
            queued = manager.start(plan_for(source_one, output_one), encoder="libx265")
            manager.append(queued.id, plan_for(source_two, output_two))
            stale_run = history.get_run(queued.id)
            assert stale_run is not None
            stale_run.jobs = stale_run.jobs[:1]
            stale_run.plan_summary = {**stale_run.plan_summary, "jobs": 1}
            history.upsert_run(stale_run, preserve_new_queued_jobs=False)

            appended = manager.append(queued.id, plan_for(source_three, output_three))
            stored_run = history.get_run(queued.id)
            saved_plan, _encoder = store.load_plan(queued.id) or (None, "")

        assert stored_run is not None
        assert saved_plan is not None
        self.assertEqual(len(appended.jobs), 3)
        self.assertEqual(len(stored_run.jobs), 3)
        self.assertEqual(len(saved_plan.jobs), 3)
        self.assertEqual(stored_run.jobs[1].source_path, str(source_two))
        self.assertEqual(stored_run.jobs[2].source_path, str(source_three))
        self.assertEqual(saved_plan.jobs[2].id, "job-0003")

    def test_worker_matches_duplicate_plan_job_by_source_path(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            wrong_source = root / "wrong.mp4"
            wanted_source = root / "wanted.mp4"
            wrong_output = root / "wrong.av1.mp4"
            wanted_output = root / "wanted.av1.mp4"
            wrong_source.write_bytes(b"x" * 1000)
            wanted_source.write_bytes(b"x" * 1000)
            history = HistoryStore(root / "history.json")
            store = WorkerQueueStore(root / "queue.sqlite3")
            run = create_queued_run(plan_for(wanted_source, wanted_output), history=history)
            bad_plan = plan_for(wrong_source, wrong_output)
            bad_plan.jobs.append(replace(plan_for(wanted_source, wanted_output).jobs[0], id="job-0001"))
            executed: list[str] = []

            def recording_executor(job, log_path, control, progress_callback, encoder):
                executed.append(job.source_path)
                return successful_executor(job, log_path, control, progress_callback, encoder)

            store_corrupt_plan(store, run.id, bad_plan, encoder="libx265")
            worker = TranscodeWorker(
                history=history,
                queue_store=store,
                state_dir=root,
                executor=recording_executor,
                probe=fake_av1_probe,
                poll_interval=0.01,
            )
            thread = threading.Thread(target=worker.run_forever, daemon=True)

            thread.start()
            for _ in range(100):
                stored = history.get_run(run.id)
                if stored and stored.status == "success":
                    break
                time.sleep(0.02)
            worker.stop()
            thread.join(timeout=2)

        self.assertEqual(executed, [str(wanted_source)])

    def test_worker_does_not_execute_plan_job_for_wrong_history_source(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            wrong_source = root / "wrong.mp4"
            wanted_source = root / "wanted.mp4"
            wrong_output = root / "wrong.av1.mp4"
            wanted_output = root / "wanted.av1.mp4"
            wrong_source.write_bytes(b"x" * 1000)
            wanted_source.write_bytes(b"x" * 1000)
            history = HistoryStore(root / "history.json")
            store = WorkerQueueStore(root / "queue.sqlite3")
            plan = plan_for(wanted_source, wanted_output)
            run = create_queued_run(plan, history=history)
            stale = history.get_run(run.id)
            assert stale is not None
            stale.jobs[0].source_path = str(wrong_source)
            stale.jobs[0].output_path = str(wrong_output)
            history.upsert_run(stale, preserve_new_queued_jobs=False)
            store.save_plan(run.id, plan, encoder="libx265")
            executed: list[str] = []

            def recording_executor(job, log_path, control, progress_callback, encoder):
                executed.append(job.source_path)
                return successful_executor(job, log_path, control, progress_callback, encoder)

            worker = TranscodeWorker(
                history=history,
                queue_store=store,
                state_dir=root,
                executor=recording_executor,
                probe=fake_av1_probe,
                poll_interval=0.01,
            )
            thread = threading.Thread(target=worker.run_forever, daemon=True)

            thread.start()
            for _ in range(150):
                stored = history.get_run(run.id)
                if (
                    stored
                    and any(job.source_path == str(wanted_source) and job.status == "success" for job in stored.jobs)
                ):
                    break
                time.sleep(0.02)
            worker.stop()
            thread.join(timeout=2)
            stored = history.get_run(run.id)

        assert stored is not None
        self.assertEqual(executed, [str(wanted_source)])
        self.assertEqual(
            [(job.source_path, job.status) for job in stored.jobs],
            [(str(wrong_source), "failed"), (str(wanted_source), "success")],
        )

    def test_worker_executes_queued_run_outside_api_process(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            output = root / "movie.av1.mp4"
            source.write_bytes(b"x" * 1000)
            history = HistoryStore(root / "history.json")
            store = WorkerQueueStore(root / "queue.sqlite3")
            manager = WorkerQueueManager(history=history, queue_store=store, state_dir=root)
            queued = manager.start(plan_for(source, output), encoder="libx265")
            worker = TranscodeWorker(
                history=history,
                queue_store=store,
                state_dir=root,
                executor=successful_executor,
                probe=fake_av1_probe,
                poll_interval=0.01,
            )
            thread = threading.Thread(target=worker.run_forever, daemon=True)

            thread.start()
            for _ in range(100):
                stored = history.get_run(queued.id)
                if stored and stored.status == "success":
                    break
                time.sleep(0.02)
            worker.stop()
            thread.join(timeout=2)
            stored = history.get_run(queued.id)
            output_exists = output.exists()

        self.assertIsNotNone(stored)
        assert stored is not None
        self.assertEqual(stored.status, "success")
        self.assertEqual(stored.jobs[0].status, "success")
        self.assertEqual(stored.jobs[0].cleanup_state, "review_pending")
        self.assertTrue(output_exists)

    def test_worker_leaves_replacement_job_pending_for_history_policy(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            work_dir = root / ".media-transcode-work"
            output = work_dir / "movie.av1.mp4"
            source.write_bytes(b"x" * 1000)
            history = HistoryStore(root / "history.json")
            store = WorkerQueueStore(root / "queue.sqlite3")
            manager = WorkerQueueManager(history=history, queue_store=store, state_dir=root)
            queued = manager.start(
                plan_for(
                    source,
                    output,
                    output_mode="replace_after_validation",
                    replacement_target_path=source,
                    cleanup_review_required=True,
                ),
                encoder="libx265",
            )
            worker = TranscodeWorker(
                history=history,
                queue_store=store,
                state_dir=root,
                executor=successful_executor,
                probe=fake_av1_probe,
                poll_interval=0.01,
            )
            thread = threading.Thread(target=worker.run_forever, daemon=True)

            thread.start()
            for _ in range(100):
                stored = history.get_run(queued.id)
                if stored and stored.jobs[0].status == "success":
                    break
                time.sleep(0.02)
            worker.stop()
            thread.join(timeout=2)
            stored = history.get_run(queued.id)
            source_size = source.stat().st_size
            output_exists = output.exists()

        assert stored is not None
        self.assertEqual(stored.status, "success")
        self.assertEqual(stored.jobs[0].status, "success")
        self.assertEqual(stored.jobs[0].cleanup_state, "review_pending")
        self.assertEqual(stored.jobs[0].output_path, str(output))
        self.assertEqual(source_size, 1000)
        self.assertTrue(output_exists)

    def test_worker_restores_history_jobs_missing_from_saved_plan(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source_one = root / "movie-one.mp4"
            source_two = root / "movie-two.mp4"
            output_one = root / "movie-one.av1.mp4"
            output_two = root / "movie-two.av1.mp4"
            source_one.write_bytes(b"x" * 1000)
            source_two.write_bytes(b"x" * 1000)
            history = HistoryStore(root / "history.json")
            store = WorkerQueueStore(root / "queue.sqlite3")
            manager = WorkerQueueManager(history=history, queue_store=store, state_dir=root)
            queued = manager.start(plan_for(source_one, output_one), encoder="libx265")
            manager.append(queued.id, plan_for(source_two, output_two))
            stale_run = history.get_run(queued.id)
            assert stale_run is not None
            stale_run.jobs = stale_run.jobs[:1]
            stale_run.plan_summary = {**stale_run.plan_summary, "jobs": 1}
            history.upsert_run(stale_run, preserve_new_queued_jobs=False)
            executed: list[str] = []

            def recording_executor(job, log_path, control, progress_callback, encoder):
                executed.append(job.source_path)
                return successful_executor(job, log_path, control, progress_callback, encoder)

            worker = TranscodeWorker(
                history=history,
                queue_store=store,
                state_dir=root,
                executor=recording_executor,
                probe=fake_av1_probe,
                poll_interval=0.01,
            )
            thread = threading.Thread(target=worker.run_forever, daemon=True)

            thread.start()
            for _ in range(150):
                stored = history.get_run(queued.id)
                if stored and len(stored.jobs) == 2 and stored.status == "success":
                    break
                time.sleep(0.02)
            worker.stop()
            thread.join(timeout=2)
            stored = history.get_run(queued.id)

        assert stored is not None
        self.assertEqual(executed, [str(source_one), str(source_two)])
        self.assertEqual(stored.status, "success")
        self.assertEqual([job.status for job in stored.jobs], ["success", "success"])
        self.assertEqual(stored.plan_summary["jobs"], 2)

    def test_worker_recovery_marks_running_job_failed_and_pauses_remaining_queue(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source_one = root / "movie-one.mp4"
            source_two = root / "movie-two.mp4"
            output_one = root / "movie-one.av1.mp4"
            output_two = root / "movie-two.av1.mp4"
            source_one.write_bytes(b"x" * 1000)
            source_two.write_bytes(b"x" * 1000)
            history = HistoryStore(root / "history.json")
            store = WorkerQueueStore(root / "queue.sqlite3")
            manager = WorkerQueueManager(history=history, queue_store=store, state_dir=root)
            queued = manager.start(plan_for(source_one, output_one), encoder="libx265")
            manager.append(queued.id, plan_for(source_two, output_two))
            run = history.get_run(queued.id)
            assert run is not None
            run.status = "running"
            run.jobs[0].status = "running"
            history.upsert_run(run)

            worker = TranscodeWorker(history=history, queue_store=store, state_dir=root)
            worker.recover_interrupted_runs()
            recovered = history.get_run(queued.id)

        assert recovered is not None
        self.assertEqual(recovered.status, "paused")
        self.assertEqual(recovered.jobs[0].status, "failed")
        self.assertEqual(recovered.jobs[1].status, "queued")


def plan_for(
    source: Path,
    output: Path,
    *,
    output_mode: str = "beside_original",
    replacement_target_path: Path | None = None,
    cleanup_review_required: bool = False,
) -> PlanResult:
    return PlanResult(
        settings=PlanSettings("efficient", output_mode),
        jobs=[
            PlanJob(
                id="job-0001",
                source_path=str(source),
                output_path=str(output),
                temp_output_path=str(output) if output_mode == "replace_after_validation" else None,
                replacement_target_path=(
                    str(replacement_target_path) if replacement_target_path is not None else None
                ),
                preset="efficient",
                output_mode=output_mode,
                original_size_bytes=source.stat().st_size,
                width=16,
                height=16,
                codec_name="h264",
                codec_label="H.264",
                reason="Needs transcode",
                cleanup_review_required=cleanup_review_required,
                duration_seconds=1.0,
                quality_value=36,
                encoder="libx265",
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
    Path(job.output_path).parent.mkdir(parents=True, exist_ok=True)
    Path(job.output_path).write_bytes(b"x" * 400)
    progress_callback(100.0)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text(f"fake ffmpeg {encoder}\n", encoding="utf-8")
    return ExecutionResult(0, "Transcode complete", encoder)


def fake_av1_probe(path: Path) -> VideoProbe:
    return VideoProbe("av1", "AV1", 16, 16, 1.0, 1_000, path.stat().st_size)


def store_corrupt_plan(
    store: WorkerQueueStore,
    run_id: str,
    plan: PlanResult,
    *,
    encoder: str,
) -> None:
    store._init_schema()
    db = sqlite3.connect(store.path)
    try:
        db.execute(
            """
            insert into run_plans(run_id, plan_json, encoder, created_at, updated_at)
            values(?, ?, ?, ?, ?)
            """,
            (run_id, json.dumps(plan.to_dict()), encoder, "now", "now"),
        )
        db.commit()
    finally:
        db.close()


if __name__ == "__main__":
    unittest.main()
