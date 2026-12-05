from __future__ import annotations

import importlib
import json
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from tempfile import TemporaryDirectory
import unittest

from media_transcode_gui.analysis_worker import AnalysisWorker
from media_transcode_gui.history import HistoryStore
from media_transcode_gui.models import PlanJob, PlanResult, PlanSettings, RunJobRecord, RunRecord, ScanResult
from media_transcode_gui.analysis import AnalysisCandidate, AnalysisResult, AnalysisRecommendation
from media_transcode_gui.validation import OutputValidation

try:
    from fastapi.testclient import TestClient

    HAS_FASTAPI = True
except (ModuleNotFoundError, RuntimeError):
    TestClient = None
    HAS_FASTAPI = False


ROOT = Path(__file__).resolve().parents[1]


class ApiSourceContractTest(unittest.TestCase):
    def test_frontend_documented_routes_are_registered(self) -> None:
        source = (ROOT / "src" / "media_transcode_gui" / "api.py").read_text(
            encoding="utf-8"
        )

        for route in [
            '@app.post("/scan/stream")',
            '@app.post("/scan/cancel")',
            '@app.post("/analyze")',
            '@app.post("/analyze/cq")',
            '@app.post("/analyze/stream")',
            '@app.post("/analysis/cancel")',
            '@app.post("/analysis/pause-after-current")',
            '@app.post("/analysis/resume")',
            '@app.get("/analysis/status")',
            '@app.get("/analysis/worker/status")',
            '@app.post("/analysis/compare-preview")',
            '@app.post("/analysis-cache/restore")',
            '@app.get("/session")',
            '@app.put("/session")',
            '@app.post("/history/remove")',
            '@app.post("/cleanup/delete-output")',
            '@app.post("/log")',
            '@app.get("/media-file")',
            '@app.get("/analysis-decisions")',
            '@app.post("/analysis-decisions/forget")',
            '@app.post("/analysis-decisions/record")',
            '@app.post("/analysis-decisions/not-worth")',
            '@app.post("/run/{run_id}/append")',
            '@app.post("/run/{run_id}/jobs/{job_id}/remove")',
            '@app.post("/run/{run_id}/pause-after-current")',
            '@app.get("/worker/status")',
        ]:
            self.assertIn(route, source)
        self.assertIn('allow_methods=["GET", "POST", "PUT"]', source)

    def test_vite_proxy_covers_analysis_routes_used_by_frontend(self) -> None:
        source = (ROOT / "frontend" / "vite.config.js").read_text(encoding="utf-8")

        for route in [
            '"/analyze"',
            '"/analysis"',
            '"/analysis-cache"',
            '"/analysis-decisions"',
            '"/worker"',
            '"/media-file"',
        ]:
            self.assertIn(route, source)

    def test_frontend_status_and_job_completion_do_not_adopt_job_scope(self) -> None:
        source = (ROOT / "frontend" / "src" / "main.jsx").read_text(encoding="utf-8")

        self.assertNotIn("setScanResult(status.scan_result)", source)
        self.assertNotIn("setPaths(status.scan_result.input_paths)", source)
        self.assertNotIn("removeCompletedInputs(newlyCompletedPaths)", source)


@unittest.skipUnless(HAS_FASTAPI, "FastAPI API extra is not installed")
class ApiRouteTest(unittest.TestCase):
    def test_session_round_trip_and_cors_put(self) -> None:
        with TemporaryDirectory() as temp:
            client = make_client(temp)

            empty = client.get("/session")
            self.assertEqual(empty.status_code, 200)
            self.assertEqual(empty.json()["ui"], {})

            saved = client.put(
                "/session",
                json={"ui": {"paths": ["/tmp/movie.mp4"], "preset": "quality"}},
            )
            self.assertEqual(saved.status_code, 200)
            self.assertEqual(saved.json()["ui"]["preset"], "quality")

            restored = client.get("/session")
            self.assertEqual(restored.json()["ui"]["paths"], ["/tmp/movie.mp4"])

            cors = client.options(
                "/session",
                headers={
                    "Origin": "http://127.0.0.1:5176",
                    "Access-Control-Request-Method": "PUT",
                },
            )
            self.assertEqual(cors.status_code, 200)
            self.assertIn("PUT", cors.headers["access-control-allow-methods"])

    def test_session_endpoint_surfaces_corrupt_state_warning(self) -> None:
        with TemporaryDirectory() as temp:
            path = Path(temp) / "session.json"
            path.write_text("{broken", encoding="utf-8")
            client = make_client(temp)

            response = client.get("/session")
            backups = list(Path(temp).glob("session.json.corrupt-*"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["ui"], {})
        self.assertIn("Session file was corrupt", response.json()["warning"])
        self.assertEqual(len(backups), 1)
        self.assertFalse(path.exists())

    def test_history_endpoint_surfaces_corrupt_state_warning(self) -> None:
        with TemporaryDirectory() as temp:
            path = Path(temp) / "history.json"
            path.write_text("{broken", encoding="utf-8")
            client = make_client(temp)

            response = client.get("/history")
            backups = list(Path(temp).glob("history.json.corrupt-*"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["runs"], [])
        self.assertIn("History file was corrupt", response.json()["meta"]["warning"])
        self.assertEqual(len(backups), 1)
        self.assertFalse(path.exists())

    def test_dialog_cancel_is_reported_as_canceled(self) -> None:
        with TemporaryDirectory() as temp:
            client, api_module = make_client_with_module(temp)
            api_module.pick_files = lambda _start_dir=None: []
            api_module.pick_folder = lambda _start_dir=None: []

            files = client.post("/dialog/files")
            folder = client.post("/dialog/folder")

        self.assertEqual(files.status_code, 200)
        self.assertEqual(files.json(), {"paths": [], "canceled": True})
        self.assertEqual(folder.status_code, 200)
        self.assertEqual(folder.json(), {"paths": [], "canceled": True})

    def test_run_rejects_unsupported_encoder(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            output = root / "movie.av1.mp4"
            source.write_bytes(b"x" * 1000)
            client = make_client(temp)
            plan = PlanResult(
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
                        reason="Manual AV1 CQ 40",
                        cleanup_review_required=False,
                        duration_seconds=1.0,
                        quality_value=40,
                        encoder="av1_nvenc",
                    )
                ],
                skipped=[],
            )

            response = client.post(
                "/run",
                json={"plan_result": plan.to_dict(), "encoder": "vp9"},
            )

        self.assertEqual(response.status_code, 400)
        self.assertIn("Unsupported encoder", response.json()["detail"])

    def test_scan_stream_returns_newline_json_events(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            sample = root / "notes.txt"
            sample.write_text("not a video", encoding="utf-8")
            client = make_client(temp)

            response = client.post(
                "/scan/stream",
                json={"paths": [str(sample)], "include_subfolders": False},
            )

            self.assertEqual(response.status_code, 200)
            events = [json.loads(line) for line in response.text.splitlines() if line]
            self.assertEqual(events[-1]["type"], "complete")
            self.assertEqual(events[-1]["result"]["summary"]["skip"], 1)

    def test_scan_stream_applies_preview_filters(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp) / "media"
            root.mkdir()
            # Folder walks only discover video containers; use .mkv so extension
            # filter (.mp4 only) can exclude a real discovered candidate.
            sample = root / "movie.mkv"
            sample.write_bytes(b"x" * 64)
            client = make_client(temp)

            response = client.post(
                "/scan/stream",
                json={
                    "paths": [str(root)],
                    "include_subfolders": False,
                    "filters": {"extensions": [".mp4"]},
                },
            )

            self.assertEqual(response.status_code, 200)
            events = [json.loads(line) for line in response.text.splitlines() if line]
            result = events[-1]["result"]
            self.assertEqual(result["summary"]["total"], 0)
            self.assertEqual(result["filter_summary"]["excluded"], 1)

    def test_history_remove_deletes_one_job_and_empty_run(self) -> None:
        with TemporaryDirectory() as temp:
            history = HistoryStore(Path(temp) / "history.json")
            history.upsert_run(
                RunRecord(
                    id="run-1",
                    created_at="2026-06-06T00:00:00+00:00",
                    status="success",
                    plan_summary={"jobs": 1},
                    settings={"output_mode": "beside_original"},
                    jobs=[
                        RunJobRecord(
                            job_id="job-0001",
                            source_path="/tmp/movie.mp4",
                            output_path="/tmp/movie.hevc.mp4",
                            status="success",
                            cleanup_state="pending",
                            original_size_bytes=1000,
                            output_mode="beside_original",
                        )
                    ],
                )
            )
            client = make_client(temp)

            response = client.post(
                "/history/remove",
                json={"run_id": "run-1", "job_id": "job-0001"},
            )

            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["runs"], [])

    def test_history_endpoint_repairs_active_queue_from_saved_plan(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source_one = root / "movie-one.mp4"
            source_two = root / "movie-two.mp4"
            output_one = root / "movie-one.av1.mp4"
            output_two = root / "movie-two.av1.mp4"
            source_one.write_bytes(b"x" * 1000)
            source_two.write_bytes(b"x" * 1000)
            client = make_client(temp)
            state = client.app.state.backend_state
            first = plan_for_api(source_one, output_one)
            second = plan_for_api(source_two, output_two)
            queued = state.run_manager.start(first)
            state.run_manager.append(queued.id, second)
            stale_run = state.history.get_run(queued.id)
            assert stale_run is not None
            stale_run.jobs = stale_run.jobs[:1]
            stale_run.plan_summary = {**stale_run.plan_summary, "jobs": 1}
            state.history.upsert_run(stale_run, preserve_new_queued_jobs=False)

            response = client.get("/history")

        self.assertEqual(response.status_code, 200)
        runs = response.json()["runs"]
        active = next(run for run in runs if run["id"] == queued.id)
        self.assertEqual(len(active["jobs"]), 2)
        self.assertEqual(active["jobs"][1]["source_path"], str(source_two))

    def test_history_endpoint_auto_replaces_eligible_output_when_enabled(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            output = root / "movie.av1.mp4"
            source.write_bytes(b"x" * 1000)
            output.write_bytes(b"x" * 400)
            history = HistoryStore(root / "history.json")
            history.upsert_run(
                RunRecord(
                    id="run-1",
                    created_at="2026-06-13T00:00:00+00:00",
                    status="success",
                    plan_summary={"jobs": 1},
                    settings={"output_mode": "beside_original"},
                    jobs=[
                        RunJobRecord(
                            job_id="job-0001",
                            source_path=str(source),
                            output_path=str(output),
                            status="success",
                            cleanup_state="review_pending",
                            original_size_bytes=1000,
                            output_size_bytes=400,
                            savings_bytes=600,
                            savings_ratio=0.6,
                            output_mode="beside_original",
                        )
                    ],
                )
            )
            client, api_module = make_client_with_module(temp)
            import media_transcode_gui.cleanup as cleanup_module

            original_validate = cleanup_module.validate_output

            def fake_validate_output(*_args, **_kwargs):
                return OutputValidation(
                    True,
                    "Output validated",
                    output_size_bytes=400,
                    savings_bytes=600,
                    savings_ratio=0.6,
                    codec_name="av1",
                )

            cleanup_module.validate_output = fake_validate_output
            try:
                client.put("/session", json={"ui": {"auto_replace_history": True}})
                response = client.get("/history")
            finally:
                cleanup_module.validate_output = original_validate

            stored = history.get_run("run-1")
            source_size = source.stat().st_size
            output_exists = output.exists()

        self.assertEqual(response.status_code, 200)
        assert stored is not None
        self.assertEqual(stored.jobs[0].cleanup_state, "cleaned")
        self.assertEqual(stored.jobs[0].output_path, str(source))
        self.assertEqual(source_size, 400)
        self.assertFalse(output_exists)

    def test_history_endpoint_does_not_auto_replace_when_disabled(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            output = root / "movie.av1.mp4"
            source.write_bytes(b"x" * 1000)
            output.write_bytes(b"x" * 400)
            history = HistoryStore(root / "history.json")
            history.upsert_run(
                RunRecord(
                    id="run-1",
                    created_at="2026-06-13T00:00:00+00:00",
                    status="success",
                    plan_summary={"jobs": 1},
                    settings={"output_mode": "beside_original"},
                    jobs=[
                        RunJobRecord(
                            job_id="job-0001",
                            source_path=str(source),
                            output_path=str(output),
                            status="success",
                            cleanup_state="review_pending",
                            original_size_bytes=1000,
                            output_size_bytes=400,
                            savings_bytes=600,
                            savings_ratio=0.6,
                            output_mode="beside_original",
                        )
                    ],
                )
            )
            client = make_client(temp)

            response = client.get("/history")
            job_payload = response.json()["runs"][0]["jobs"][0]
            stored = history.get_run("run-1")
            source_exists = source.exists()
            output_exists = output.exists()

        self.assertEqual(response.status_code, 200)
        self.assertTrue(job_payload["can_replace_original"])
        self.assertTrue(job_payload["can_delete_output"])
        self.assertEqual(job_payload["cleanup_action"], "replace_original")
        assert stored is not None
        self.assertEqual(stored.jobs[0].cleanup_state, "review_pending")
        self.assertTrue(source_exists)
        self.assertTrue(output_exists)

    def test_history_auto_replace_records_low_savings_without_deleting(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            output = root / "movie.av1.mp4"
            source.write_bytes(b"x" * 1000)
            output.write_bytes(b"x" * 900)
            history = HistoryStore(root / "history.json")
            history.upsert_run(
                RunRecord(
                    id="run-1",
                    created_at="2026-06-13T00:00:00+00:00",
                    status="success",
                    plan_summary={"jobs": 1},
                    settings={"output_mode": "beside_original"},
                    jobs=[
                        RunJobRecord(
                            job_id="job-0001",
                            source_path=str(source),
                            output_path=str(output),
                            status="success",
                            cleanup_state="review_pending",
                            original_size_bytes=1000,
                            output_size_bytes=900,
                            savings_bytes=100,
                            savings_ratio=0.1,
                            output_mode="beside_original",
                        )
                    ],
                )
            )
            client, _api_module = make_client_with_module(temp)
            import media_transcode_gui.cleanup as cleanup_module

            original_validate = cleanup_module.validate_output

            def fake_validate_output(*_args, **_kwargs):
                return OutputValidation(
                    True,
                    "Output validated",
                    output_size_bytes=900,
                    savings_bytes=100,
                    savings_ratio=0.1,
                    codec_name="av1",
                )

            cleanup_module.validate_output = fake_validate_output
            try:
                response = client.put("/session", json={"ui": {"auto_replace_history": True}})
            finally:
                cleanup_module.validate_output = original_validate
            stored = history.get_run("run-1")
            source_exists = source.exists()
            output_exists = output.exists()

        self.assertEqual(response.status_code, 200)
        assert stored is not None
        self.assertEqual(stored.jobs[0].cleanup_state, "not_enough_savings")
        self.assertTrue(source_exists)
        self.assertTrue(output_exists)

    def test_run_status_auto_replaces_eligible_output_when_enabled(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            output = root / "movie.av1.mp4"
            source.write_bytes(b"x" * 1000)
            output.write_bytes(b"x" * 400)
            history = HistoryStore(root / "history.json")
            history.upsert_run(
                RunRecord(
                    id="run-1",
                    created_at="2026-06-13T00:00:00+00:00",
                    status="success",
                    plan_summary={"jobs": 1},
                    settings={"output_mode": "beside_original"},
                    jobs=[
                        RunJobRecord(
                            job_id="job-0001",
                            source_path=str(source),
                            output_path=str(output),
                            status="success",
                            cleanup_state="review_pending",
                            original_size_bytes=1000,
                            output_size_bytes=400,
                            savings_bytes=600,
                            savings_ratio=0.6,
                            output_mode="beside_original",
                        )
                    ],
                )
            )
            client, api_module = make_client_with_module(temp)
            import media_transcode_gui.cleanup as cleanup_module

            original_validate = cleanup_module.validate_output

            def fake_validate_output(*_args, **_kwargs):
                return OutputValidation(
                    True,
                    "Output validated",
                    output_size_bytes=400,
                    savings_bytes=600,
                    savings_ratio=0.6,
                    codec_name="av1",
                )

            cleanup_module.validate_output = fake_validate_output
            try:
                client.put("/session", json={"ui": {"auto_replace_history": True}})
                response = client.get("/run/run-1")
            finally:
                cleanup_module.validate_output = original_validate

            stored = history.get_run("run-1")
            source_size = source.stat().st_size
            output_exists = output.exists()

        self.assertEqual(response.status_code, 200)
        assert stored is not None
        self.assertEqual(stored.jobs[0].cleanup_state, "cleaned")
        self.assertEqual(stored.jobs[0].output_path, str(source))
        self.assertEqual(source_size, 400)
        self.assertFalse(output_exists)

    def test_history_remove_allows_old_run_while_queue_is_running(self) -> None:
        with TemporaryDirectory() as temp:
            history = HistoryStore(Path(temp) / "history.json")
            history.upsert_run(
                RunRecord(
                    id="old-run",
                    created_at="2026-06-13T00:00:00+00:00",
                    status="success",
                    plan_summary={"jobs": 1},
                    settings={"output_mode": "beside_original"},
                    jobs=[
                        RunJobRecord(
                            job_id="job-0001",
                            source_path="/tmp/movie.mp4",
                            output_path="/tmp/movie.hevc.mp4",
                            status="success",
                            cleanup_state="pending",
                            original_size_bytes=1000,
                            output_mode="beside_original",
                        )
                    ],
                )
            )
            client = make_client(temp)
            state = client.app.state.backend_state
            state.run_manager = SimpleNamespace(
                current_run=RunRecord(
                    id="active-run",
                    created_at="2026-06-13T01:00:00+00:00",
                    status="running",
                    plan_summary={"jobs": 1},
                    jobs=[],
                ),
                is_running=lambda: True,
            )

            response = client.post(
                "/history/remove",
                json={"run_id": "old-run", "job_id": "job-0001"},
            )

            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["runs"], [])

    def test_history_remove_refuses_active_queue_run(self) -> None:
        with TemporaryDirectory() as temp:
            history = HistoryStore(Path(temp) / "history.json")
            history.upsert_run(
                RunRecord(
                    id="active-run",
                    created_at="2026-06-13T00:00:00+00:00",
                    status="running",
                    plan_summary={"jobs": 1},
                    settings={"output_mode": "beside_original"},
                    jobs=[
                        RunJobRecord(
                            job_id="job-0001",
                            source_path="/tmp/movie.mp4",
                            output_path="/tmp/movie.hevc.mp4",
                            status="success",
                            cleanup_state="pending",
                            original_size_bytes=1000,
                            output_mode="beside_original",
                        )
                    ],
                )
            )
            client = make_client(temp)
            state = client.app.state.backend_state
            state.run_manager = SimpleNamespace(
                current_run=RunRecord(
                    id="active-run",
                    created_at="2026-06-13T01:00:00+00:00",
                    status="running",
                    plan_summary={"jobs": 1},
                    jobs=[],
                ),
                is_running=lambda: True,
            )

            response = client.post(
                "/history/remove",
                json={"run_id": "active-run", "job_id": "job-0001"},
            )

            self.assertEqual(response.status_code, 409)
            self.assertIn("active queue", response.json()["detail"])

    def test_cleanup_bogus_history_pair_is_refused(self) -> None:
        with TemporaryDirectory() as temp:
            client = make_client(temp)

            response = client.post(
                "/cleanup",
                json={"run_id": "missing", "job_id": "job-0001"},
            )

            self.assertEqual(response.status_code, 200)
            self.assertFalse(response.json()["allowed"])
        self.assertEqual(response.json()["reason"], "Run was not found")

    def test_analysis_status_starts_empty(self) -> None:
        with TemporaryDirectory() as temp:
            client = make_client(temp)

            response = client.get("/analysis/status")

            self.assertEqual(response.status_code, 200)
            self.assertFalse(response.json()["running"])

    def test_subset_analysis_kickoff_does_not_replace_detected_inventory(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            first = root / "first.mp4"
            second = root / "second.mp4"
            first.write_bytes(b"a")
            second.write_bytes(b"b")
            client, api_module = make_client_with_module(temp)
            state = client.app.state.backend_state
            inventory = scan_payloads(first, second)
            subset = scan_payloads(second)
            client.put(
                "/session",
                json={"ui": {"paths": [str(first), str(second)]}, "scan_result": inventory},
            )
            state.analysis_queue.set_worker_state(pid=os.getpid(), status="idle")

            api_module._start_analysis_job(
                state,
                {"scan_result": subset, "preset": "efficient"},
                kind=api_module.ANALYSIS_KIND_BULK,
            )

            persisted = state.session.load()["scan_result"]
            self.assertEqual([item["path"] for item in persisted["items"]], [str(first), str(second)])
            self.assertEqual([item.path for item in state.scan_result.items], [str(first), str(second)])

    def test_analysis_status_get_is_persistence_and_inventory_pure(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            first = root / "first.mp4"
            second = root / "second.mp4"
            first.write_bytes(b"a")
            second.write_bytes(b"b")
            client, _api_module = make_client_with_module(temp)
            state = client.app.state.backend_state
            inventory = scan_payloads(first, second)
            client.put(
                "/session",
                json={"ui": {"paths": [str(first), str(second)]}, "scan_result": inventory},
            )
            state.analysis_queue.create_job(
                kind="bulk",
                request={"scan_result": scan_payloads(second), "preset": "efficient"},
                preset="efficient",
                encoder="av1_nvenc",
            )
            before = (root / "session.json").read_bytes()

            for _ in range(3):
                response = client.get("/analysis/status")
                self.assertEqual(response.status_code, 200)

            self.assertEqual((root / "session.json").read_bytes(), before)
            self.assertEqual([item.path for item in state.scan_result.items], [str(first), str(second)])

    def test_failed_canceled_and_mid_job_reload_keep_inventory(self) -> None:
        for terminal_status in ("error", "canceled"):
            with self.subTest(status=terminal_status), TemporaryDirectory() as temp:
                root = Path(temp)
                first = root / "first.mp4"
                second = root / "second.mp4"
                first.write_bytes(b"a")
                second.write_bytes(b"b")
                client, _api_module = make_client_with_module(temp)
                state = client.app.state.backend_state
                inventory = scan_payloads(first, second)
                client.put(
                    "/session",
                    json={"ui": {"paths": [str(first), str(second)]}, "scan_result": inventory},
                )
                job = state.analysis_queue.create_job(
                    kind="bulk",
                    request={"scan_result": scan_payloads(second), "preset": "efficient"},
                    preset="efficient",
                    encoder="av1_nvenc",
                )
                before = (root / "session.json").read_bytes()

                self.assertTrue(client.get("/analysis/status").json()["running"])
                reloaded, _ = make_client_with_module(temp)
                self.assertEqual(
                    [item["path"] for item in reloaded.get("/session").json()["scan_result"]["items"]],
                    [str(first), str(second)],
                )
                state.analysis_queue.update_job(
                    job.id,
                    status=terminal_status,
                    error=f"forced {terminal_status}",
                    completed=True,
                )
                self.assertEqual(client.get("/analysis/status").status_code, 200)

                self.assertEqual((root / "session.json").read_bytes(), before)

    def test_explicit_rescan_replaces_persisted_inventory_but_preview_does_not(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            first = root / "first.mp4"
            second = root / "second.mp4"
            first.write_bytes(b"a")
            second.write_bytes(b"b")
            client, api_module = make_client_with_module(temp)
            state = client.app.state.backend_state
            client.put(
                "/session",
                json={
                    "ui": {"paths": [str(first), str(second)]},
                    "scan_result": scan_payloads(first, second),
                },
            )
            replacement = ScanResult.from_dict(scan_payload(second))
            state.scan_cache.scan = lambda *_args, **_kwargs: replacement

            preview = client.post("/scan", json={"paths": [str(second)], "preview": True})
            self.assertEqual(preview.status_code, 200)
            self.assertEqual(
                [item["path"] for item in state.session.load()["scan_result"]["items"]],
                [str(first), str(second)],
            )

            replaced = client.post("/scan", json={"paths": [str(second)]})
            self.assertEqual(replaced.status_code, 200)
            persisted = state.session.load()
            self.assertEqual([item["path"] for item in persisted["scan_result"]["items"]], [str(second)])
            self.assertEqual(persisted["ui"]["paths"], [str(second)])

    def test_subset_result_merges_fields_without_deleting_other_analysis(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            first = root / "first.mp4"
            second = root / "second.mp4"
            first.write_bytes(b"a")
            second.write_bytes(b"b")
            client = make_client(temp)
            state = client.app.state.backend_state
            client.put(
                "/session",
                json={
                    "ui": {"paths": [str(first), str(second)]},
                    "scan_result": scan_payloads(first, second),
                    "analysis_result": {
                        "preset": "efficient",
                        "by_source": {
                            str(first): {
                                "source_path": str(first),
                                "status": "recommended",
                                "recommended_cq": 30,
                                "candidates": [{"quality_value": 30, "encoder": "av1_nvenc"}],
                            },
                            str(second): {
                                "source_path": str(second),
                                "status": "recommended",
                                "recommended_cq": 32,
                            },
                        },
                    },
                },
            )
            worker = AnalysisWorker(session=state.session, state_dir=root)

            worker._persist_result(
                {
                    "preset": "efficient",
                    "by_source": {
                        str(first): {
                            "source_path": str(first),
                            "status": "recommended",
                            "reason": "fresh result",
                        }
                    },
                }
            )

            persisted = state.session.load()
            self.assertEqual([item["path"] for item in persisted["scan_result"]["items"]], [str(first), str(second)])
            first_result = persisted["analysis_result"]["by_source"][str(first)]
            self.assertEqual(first_result["reason"], "fresh result")
            self.assertEqual(first_result["recommended_cq"], 30)
            self.assertEqual(first_result["candidates"][0]["quality_value"], 30)
            self.assertEqual(
                persisted["analysis_result"]["by_source"][str(second)]["recommended_cq"],
                32,
            )

    def test_removed_in_flight_item_is_not_resurrected_by_completion(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            removed = root / "removed.mp4"
            kept = root / "kept.mp4"
            removed.write_bytes(b"a")
            kept.write_bytes(b"b")
            client = make_client(temp)
            state = client.app.state.backend_state
            client.put(
                "/session",
                json={
                    "ui": {"paths": [str(kept)]},
                    "scan_result": scan_payloads(kept),
                    "analysis_result": None,
                },
            )
            worker = AnalysisWorker(session=state.session, state_dir=root)

            worker._persist_result(
                {
                    "preset": "efficient",
                    "by_source": {
                        str(removed): {
                            "source_path": str(removed),
                            "status": "recommended",
                            "recommended_cq": 30,
                        }
                    },
                }
            )

            persisted = state.session.load()
            self.assertEqual([item["path"] for item in persisted["scan_result"]["items"]], [str(kept)])
            self.assertNotIn(str(removed), (persisted.get("analysis_result") or {}).get("by_source", {}))

    def test_open_allows_live_advanced_preview_path(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            sample = root / "movie.mp4"
            sample.write_bytes(b"x")
            client, api_module = make_client_with_module(temp)
            opened: list[dict[str, object]] = []

            def fake_open_known_path(**kwargs):
                if not kwargs["registry"].contains(kwargs["path"]):
                    raise api_module.OpenActionError("Path is not known from scan, plan, or history")
                opened.append(kwargs)
                return {"action": kwargs["action"], "target": str(kwargs["path"])}

            api_module.open_known_path = fake_open_known_path
            preview = scan_payload(sample)
            state = client.app.state.backend_state
            state.preview_scan_result = api_module.ScanResult.from_dict(preview)
            state.refresh_registry()
            client.put(
                "/session",
                json={
                    "ui": {"advanced": {"preview": preview}},
                    "scan_result": None,
                },
            )

            response = client.post(
                "/open",
                json={"action": "open_file", "path": str(sample)},
            )

            self.assertEqual(response.status_code, 200)
            self.assertEqual(len(opened), 1)

    def test_open_allows_active_run_log_path(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            log_path = root / "logs" / "run-1-job-0001.log"
            log_path.parent.mkdir()
            log_path.write_text("fake ffmpeg log\n", encoding="utf-8")
            client, api_module = make_client_with_module(temp)
            opened: list[dict[str, object]] = []

            def fake_open_known_path(**kwargs):
                if not kwargs["registry"].contains(kwargs["path"]):
                    raise api_module.OpenActionError("Path is not known from scan, plan, or history")
                opened.append(kwargs)
                return {"action": kwargs["action"], "target": str(kwargs["path"])}

            api_module.open_known_path = fake_open_known_path
            state = client.app.state.backend_state
            state.run_manager = SimpleNamespace(
                current_run=RunRecord(
                    id="run-1",
                    created_at="2026-06-13T00:00:00+00:00",
                    status="running",
                    plan_summary={"jobs": 1},
                    settings={"output_mode": "beside_original"},
                    log_path=str(root / "logs" / "run-1.log"),
                    jobs=[
                        RunJobRecord(
                            job_id="job-0001",
                            source_path="/tmp/source.mp4",
                            output_path="/tmp/output.av1.mp4",
                            status="running",
                            cleanup_state="pending",
                            original_size_bytes=1000,
                            log_path=str(log_path),
                        )
                    ],
                )
            )

            response = client.post(
                "/open",
                json={"action": "open_file", "path": str(log_path)},
            )

            self.assertEqual(response.status_code, 200)
            self.assertEqual(len(opened), 1)

    def test_media_file_serves_known_scan_file(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            sample = root / "movie.mp4"
            sample.write_bytes(b"fake video bytes")
            client = make_client(temp)
            state = client.app.state.backend_state
            state.scan_result = ScanResult.from_dict(scan_payload(sample))
            state.refresh_registry()

            response = client.get("/media-file", params={"path": str(sample)})

            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.content, b"fake video bytes")
            self.assertEqual(response.headers.get("content-type"), "video/mp4")
            self.assertIn("inline", response.headers.get("content-disposition", ""))
            self.assertIn("movie.mp4", response.headers.get("content-disposition", ""))

    def test_media_file_refuses_unknown_path(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            unknown = root / "unknown.mp4"
            unknown.write_bytes(b"nope")
            client = make_client(temp)

            response = client.get("/media-file", params={"path": str(unknown)})

            self.assertEqual(response.status_code, 400)
            self.assertIn("not known", response.json()["detail"])

    def test_log_endpoint_reads_known_history_log(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            log_path = root / "logs" / "run-1-job-0001.log"
            log_path.parent.mkdir()
            log_path.write_text("fake ffmpeg log\n", encoding="utf-8")
            history = HistoryStore(root / "history.json")
            history.upsert_run(
                RunRecord(
                    id="run-1",
                    created_at="2026-06-13T00:00:00+00:00",
                    status="success",
                    plan_summary={"jobs": 1},
                    settings={"output_mode": "beside_original"},
                    jobs=[
                        RunJobRecord(
                            job_id="job-0001",
                            source_path="/tmp/source.mp4",
                            output_path="/tmp/output.av1.mp4",
                            status="success",
                            cleanup_state="pending",
                            original_size_bytes=1000,
                            log_path=str(log_path),
                        )
                    ],
                )
            )
            client = make_client(temp)

            response = client.post("/log", json={"path": str(log_path)})

            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["content"], "fake ffmpeg log\n")

    def test_log_endpoint_refuses_unknown_path(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            log_path = root / "unknown.log"
            log_path.write_text("nope\n", encoding="utf-8")
            client = make_client(temp)

            response = client.post("/log", json={"path": str(log_path)})

            self.assertEqual(response.status_code, 400)
            self.assertIn("not known", response.json()["detail"])

    def test_session_restore_updates_analysis_result_from_session(self) -> None:
        with TemporaryDirectory() as temp:
            client, _api_module = make_client_with_module(temp)
            state = client.app.state.backend_state
            live_result = {
                "preset": "efficient",
                "summary": {"total": 1},
                "recommendations": [],
                "by_source": {"live": {"status": "recommended"}},
            }
            stale_result = {
                "preset": "efficient",
                "summary": {"total": 0},
                "recommendations": [],
                "by_source": {},
            }
            state.analysis_result = live_result

            response = client.put(
                "/session",
                json={"ui": {}, "analysis_result": stale_result},
            )

            self.assertEqual(response.status_code, 200)
            self.assertEqual(state.analysis_result, stale_result)

    def test_duplicate_stream_analysis_is_refused(self) -> None:
        with TemporaryDirectory() as temp:
            client, _api_module = make_client_with_module(temp)
            state = client.app.state.backend_state
            sample = Path(temp) / "movie.mp4"
            sample.write_bytes(b"x")
            state.analysis_queue.create_job(
                kind="bulk",
                request={"scan_result": scan_payload(sample), "preset": "efficient", "encoder": "av1_nvenc"},
                preset="efficient",
                encoder="av1_nvenc",
            )

            response = client.post("/analyze/stream", json={})

            self.assertEqual(response.status_code, 200)
            events = [json.loads(line) for line in response.text.splitlines() if line]
            self.assertEqual(events[0]["type"], "error")
            self.assertEqual(events[0]["detail"], "Analysis is already running")

    def test_analysis_cancel_sets_cancel_request(self) -> None:
        with TemporaryDirectory() as temp:
            client = make_client(temp)
            state = client.app.state.backend_state
            sample = Path(temp) / "movie.mp4"
            sample.write_bytes(b"x")
            state.analysis_queue.create_job(
                kind="bulk",
                request={"scan_result": scan_payload(sample), "preset": "efficient", "encoder": "av1_nvenc"},
                preset="efficient",
                encoder="av1_nvenc",
            )

            response = client.post("/analysis/cancel")

            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.json()["cancel_requested"])
            status = client.get("/analysis/status").json()
            self.assertTrue(status["canceling"])

    def test_analysis_pause_after_current_sets_pause_request(self) -> None:
        with TemporaryDirectory() as temp:
            client = make_client(temp)
            state = client.app.state.backend_state
            sample = Path(temp) / "movie.mp4"
            sample.write_bytes(b"x")
            state.analysis_queue.create_job(
                kind="bulk",
                request={"scan_result": scan_payload(sample), "preset": "efficient", "encoder": "av1_nvenc"},
                preset="efficient",
                encoder="av1_nvenc",
            )

            response = client.post("/analysis/pause-after-current")

            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.json()["pause_requested"])
            status = client.get("/analysis/status").json()
            self.assertTrue(status["pause_after_current"])

    def test_analysis_cancel_noops_when_idle(self) -> None:
        with TemporaryDirectory() as temp:
            client = make_client(temp)

            response = client.post("/analysis/cancel")

            self.assertEqual(response.status_code, 200)
            self.assertFalse(response.json()["cancel_requested"])

    def test_stream_analysis_completes_without_worker_scope_crash(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            sample = root / "movie.mp4"
            sample.write_bytes(b"x")
            client, api_module = make_client_with_module(temp)
            state = client.app.state.backend_state

            def fake_analyze_scan(scan, **kwargs):
                progress_callback = kwargs.get("progress_callback")
                if progress_callback:
                    progress_callback(
                        {
                            "type": "item_start",
                            "source_path": str(sample),
                            "file_index": 1,
                            "file_total": 1,
                            "candidate_total": 1,
                        }
                    )
                    progress_callback(
                        {
                            "type": "item_complete",
                            "source_path": str(sample),
                            "file_index": 1,
                            "file_total": 1,
                            "recommendation": AnalysisRecommendation(
                                source_path=str(sample),
                                status="recommended",
                                preset="efficient",
                                target_savings_min=0.45,
                                target_savings_max=0.60,
                                windows=[],
                            ).to_dict(),
                        }
                    )
                return AnalysisResult(
                    preset="efficient",
                    recommendations=[
                        AnalysisRecommendation(
                            source_path=str(sample),
                            status="recommended",
                            preset="efficient",
                            target_savings_min=0.45,
                            target_savings_max=0.60,
                            windows=[],
                        )
                    ],
                )

            worker, thread = start_analysis_worker(state, root, analyze_scan_fn=fake_analyze_scan)
            try:
                response = client.post(
                    "/analyze/stream",
                    json={"scan_result": scan_payload(sample), "preset": "efficient"},
                )
            finally:
                worker.stop()
                thread.join(timeout=2)

            self.assertEqual(response.status_code, 200)
            events = [json.loads(line) for line in response.text.splitlines() if line]
            self.assertEqual(events[-1]["type"], "complete")

    def test_empty_analysis_result_is_not_persistable_truth(self) -> None:
        from media_transcode_gui.analysis_results import has_analysis_rows

        self.assertFalse(
            has_analysis_rows(
                {
                    "preset": "efficient",
                    "summary": {"total": 0},
                    "recommendations": [],
                    "by_source": {},
                }
            )
        )
        self.assertTrue(
            has_analysis_rows(
                {
                    "preset": "efficient",
                    "summary": {"total": 1},
                    "recommendations": [],
                    "by_source": {"/tmp/movie.mp4": {"status": "recommended"}},
                }
            )
        )

    def test_manual_analysis_selection_records_to_cache(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            sample = root / "movie.mp4"
            sample.write_bytes(b"x")
            client = make_client(temp)
            scan = scan_payload(sample)

            response = client.post(
                "/analysis-decisions/record",
                json={
                    "scan_result": scan,
                    "preset": "efficient",
                    "encoder": "av1_nvenc",
                    "recommendation": {
                        "source_path": str(sample),
                        "status": "recommended",
                        "preset": "efficient",
                        "recommended_cq": 36,
                        "recommended_encoder": "av1_nvenc",
                        "manual_selected": True,
                    },
                },
            )
            restored = client.post(
                "/analysis-cache/restore",
                json={"scan_result": scan, "preset": "efficient", "encoder": "av1_nvenc"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            restored.json()["by_source"][str(sample)]["recommended_cq"],
            36,
        )
        self.assertTrue(restored.json()["by_source"][str(sample)]["manual_selected"])

    def test_preview_item_can_be_manually_marked_not_worth(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            sample = root / "movie.mp4"
            sample.write_bytes(b"x")
            client, api_module = make_client_with_module(temp)
            scan = scan_payload(sample)
            state = client.app.state.backend_state
            client.put(
                "/session",
                json={
                    "ui": {"paths": [str(sample)]},
                    "scan_result": scan,
                    "analysis_result": {
                        "preset": "efficient",
                        "by_source": {
                            str(sample): {
                                "source_path": str(sample),
                                "status": "recommended",
                                "preset": "efficient",
                                "analyzed_at": "2026-07-15T18:54:32+00:00",
                                "recommended_cq": 30,
                                "recommended_encoder": "av1_nvenc",
                                "candidates": [
                                    {"quality_value": 30, "encoder": "av1_nvenc"},
                                    {"quality_value": 28, "encoder": "av1_nvenc"},
                                ],
                            }
                        },
                    },
                },
            )

            response = client.post(
                "/analysis-decisions/not-worth",
                json={
                    "path": str(sample),
                    "preset": "efficient",
                    "encoder": "av1_nvenc",
                },
            )
            saved = client.get("/session").json()
            saved_recommendation = saved["analysis_result"]["by_source"][str(sample)]
            plan = client.post(
                "/plan",
                json={
                    "scan_result": scan,
                    "settings": {
                        "preset": "efficient",
                        "output_mode": "beside_original",
                    },
                },
            ).json()
            restored = client.post(
                "/analysis-cache/restore",
                json={
                    "scan_result": scan,
                    "preset": "efficient",
                    "encoder": "av1_nvenc",
                },
            ).json()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["decision"]["status"], "not_worth")
        self.assertEqual(response.json()["decision"]["reason"], "Manually marked not worth")
        self.assertEqual(response.json()["recommendation"]["status"], "not_worth")
        self.assertEqual(saved_recommendation["status"], "not_worth")
        self.assertEqual(saved_recommendation["analyzed_at"], "2026-07-15T18:54:32+00:00")
        self.assertEqual(
            [candidate["quality_value"] for candidate in saved_recommendation["candidates"]],
            [30, 28],
        )
        self.assertIsNone(saved_recommendation["recommended_cq"])
        self.assertTrue(saved_recommendation["manual_not_worth"])
        self.assertEqual(plan["jobs"], [])
        self.assertEqual(
            restored["by_source"][str(sample)]["analyzed_at"],
            "2026-07-15T18:54:32+00:00",
        )

    def test_manual_cq_analysis_adds_candidate_and_selects_it(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            sample = root / "movie.mp4"
            sample.write_bytes(b"x")
            client, api_module = make_client_with_module(temp)
            scan = scan_payload(sample)
            state = client.app.state.backend_state
            state.scan_result = api_module.ScanResult.from_dict(scan)
            existing = {
                "source_path": str(sample),
                "status": "recommended",
                "preset": "efficient",
                "recommended_cq": 40,
                "recommended_encoder": "av1_nvenc",
                "windows": [{"start_seconds": 2.0, "duration_seconds": 1.0}],
                "size_windows": [{"start_seconds": 4.0, "duration_seconds": 1.0}],
                "candidates": [{"quality_value": 40, "encoder": "av1_nvenc"}],
            }
            state.analysis_result = {
                "preset": "efficient",
                "summary": {"total": 1, "recommended": 1},
                "recommendations": [existing],
                "by_source": {str(sample): existing},
            }

            def fake_analyze_manual_cq(*_args, **kwargs):
                quality_value = kwargs["quality_value"]
                candidate = AnalysisCandidate(
                    quality_value=quality_value,
                    encoder="av1_nvenc",
                    estimated_output_size_bytes=700,
                    estimated_savings_bytes=300,
                    estimated_savings_ratio=0.30,
                    sample_output_size_bytes=10,
                    sample_duration_seconds=1.0,
                    vmaf_score=95.0,
                    vmaf_min_score=94.2,
                    sample_vmaf_scores=[94.2],
                )
                return AnalysisRecommendation(
                    source_path=str(sample),
                    status="recommended",
                    preset="efficient",
                    target_savings_min=0.45,
                    target_savings_max=0.60,
                    windows=[api_module.SampleWindow(2.0, 1.0)],
                    size_windows=[api_module.SampleWindow(4.0, 1.0)],
                    candidates=[candidate],
                    recommended_cq=quality_value,
                    recommended_encoder="av1_nvenc",
                    estimated_output_size_bytes=700,
                    estimated_savings_bytes=300,
                    estimated_savings_ratio=0.30,
                    reason=f"Selected AV1 CQ {quality_value}",
                )

            worker, thread = start_analysis_worker(state, root, analyze_manual_cq_fn=fake_analyze_manual_cq)
            try:
                response = client.post(
                    "/analyze/cq",
                    json={
                        "source_path": str(sample),
                        "quality_value": 42,
                        "preset": "efficient",
                        "encoder": "av1_nvenc",
                        "recommendation": existing,
                    },
                )
            finally:
                worker.stop()
                thread.join(timeout=2)

        self.assertEqual(response.status_code, 200)
        recommendation = response.json()["recommendation"]
        self.assertEqual(recommendation["recommended_cq"], 42)
        self.assertTrue(recommendation["manual_selected"])
        self.assertEqual(
            [candidate["quality_value"] for candidate in recommendation["candidates"]],
            [42, 40],
        )

    def test_compare_preview_defaults_to_ab_loop_analysis_windows(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            sample = root / "movie.mp4"
            sample.write_bytes(b"x")
            client, api_module = make_client_with_module(temp)
            state = client.app.state.backend_state
            state.scan_result = api_module.ScanResult.from_dict(scan_payload(sample))
            state.analysis_result = {
                "preset": "efficient",
                "summary": {"total": 1, "recommended": 1},
                "recommendations": [],
                "by_source": {
                    str(sample): {
                        "source_path": str(sample),
                        "status": "recommended",
                        "preset": "efficient",
                        "recommended_cq": 35,
                        "recommended_encoder": "av1_nvenc",
                        "windows": [{"start_seconds": 2.0, "duration_seconds": 1.0}],
                        "candidates": [
                            {
                                "quality_value": 35,
                                "encoder": "av1_nvenc",
                                "estimated_output_size_bytes": 700,
                                "estimated_savings_ratio": 0.30,
                            }
                        ],
                    }
                },
            }
            preview = root / "compare.mp4"
            preview.write_bytes(b"video")

            class FakeCompareResult:
                mode = "ab_loop"
                previews = [SimpleNamespace(path=str(preview))]

                def to_dict(self):
                    return {
                        "path": str(preview),
                        "mode": self.mode,
                        "previews": [
                            {
                                "path": str(preview),
                                "window_index": 0,
                                "source_start": 2.0,
                                "half_duration": 1.0,
                                "reveal": {"first_half": "encoded", "second_half": "source"},
                                "reused": False,
                            }
                        ],
                        "reused": False,
                    }

            captured: dict[str, object] = {}

            def fake_build_compare_preview(*_args, **kwargs):
                captured["windows"] = kwargs["windows"]
                captured["mode"] = kwargs["mode"]
                return FakeCompareResult()

            api_module.build_compare_preview = fake_build_compare_preview

            response = client.post(
                "/analysis/compare-preview",
                json={
                    "source_path": str(sample),
                    "quality_value": 35,
                    "encoder": "av1_nvenc",
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["path"], str(preview))
        self.assertEqual(response.json()["mode"], "ab_loop")
        self.assertEqual(response.json()["previews"][0]["reveal"], {"first_half": "encoded", "second_half": "source"})
        self.assertIn(str(preview), state.compare_preview_paths)
        windows = captured["windows"]
        self.assertEqual(captured["mode"], "ab_loop")
        self.assertEqual(len(windows), 1)
        self.assertEqual(windows[0].start_seconds, 2.0)
        self.assertEqual(windows[0].duration_seconds, 1.0)

    def test_compare_preview_recovers_compacted_analysis_windows(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            sample = root / "movie.mp4"
            sample.write_bytes(b"x")
            client, api_module = make_client_with_module(temp)
            state = client.app.state.backend_state
            state.scan_result = api_module.ScanResult.from_dict(scan_payload(sample))
            recommendation = {
                "source_path": str(sample),
                "status": "recommended",
                "preset": "efficient",
                "recommended_cq": 35,
                "recommended_encoder": "av1_nvenc",
                "windows": [{"start_seconds": 2.0, "duration_seconds": 1.0}],
                "candidates": [{"quality_value": 35, "encoder": "av1_nvenc"}],
            }
            state.analysis_decisions.record_recommendation(
                state.scan_result.items[0],
                recommendation,
                preset="efficient",
                encoder="av1_nvenc",
            )
            compacted = dict(recommendation)
            compacted.pop("windows")
            state.analysis_result = {
                "preset": "efficient",
                "summary": {"total": 1, "recommended": 1},
                "recommendations": [compacted],
                "by_source": {str(sample): compacted},
            }
            preview = root / "compare.mp4"
            preview.write_bytes(b"video")
            captured: dict[str, object] = {}

            class FakeCompareResult:
                mode = "ab_loop"
                previews = [SimpleNamespace(path=str(preview))]

                def to_dict(self):
                    return {
                        "path": str(preview),
                        "mode": self.mode,
                        "previews": [],
                        "reused": False,
                    }

            def fake_build_compare_preview(*_args, **kwargs):
                captured["windows"] = kwargs["windows"]
                return FakeCompareResult()

            api_module.build_compare_preview = fake_build_compare_preview

            response = client.post(
                "/analysis/compare-preview",
                json={
                    "source_path": str(sample),
                    "quality_value": 35,
                    "encoder": "av1_nvenc",
                },
            )

        self.assertEqual(response.status_code, 200)
        windows = captured["windows"]
        self.assertEqual(len(windows), 1)
        self.assertEqual(windows[0].start_seconds, 2.0)
        self.assertEqual(windows[0].duration_seconds, 1.0)

    def test_compare_preview_side_by_side_uses_requested_timestamp_window(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            sample = root / "movie.mp4"
            sample.write_bytes(b"x")
            client, api_module = make_client_with_module(temp)
            state = client.app.state.backend_state
            state.scan_result = api_module.ScanResult.from_dict(scan_payload(sample))
            state.analysis_result = {
                "preset": "efficient",
                "summary": {"total": 1, "recommended": 1},
                "recommendations": [],
                "by_source": {
                    str(sample): {
                        "source_path": str(sample),
                        "status": "recommended",
                        "preset": "efficient",
                        "recommended_cq": 35,
                        "recommended_encoder": "av1_nvenc",
                        "windows": [{"start_seconds": 2.0, "duration_seconds": 1.0}],
                        "candidates": [{"quality_value": 35, "encoder": "av1_nvenc"}],
                    }
                },
            }
            preview = root / "compare.mp4"
            preview.write_bytes(b"video")

            class FakeCompareResult:
                previews = [SimpleNamespace(path=str(preview))]

                def to_dict(self):
                    return {
                        "path": str(preview),
                        "mode": "side_by_side",
                        "previews": [
                            {
                                "path": str(preview),
                                "window_index": 0,
                                "source_start": 2.5,
                                "half_duration": 3.0,
                                "reused": False,
                            }
                        ],
                        "reused": False,
                    }

            captured: dict[str, object] = {}

            def fake_build_compare_preview(*_args, **kwargs):
                captured["windows"] = kwargs["windows"]
                captured["mode"] = kwargs["mode"]
                return FakeCompareResult()

            api_module.build_compare_preview = fake_build_compare_preview

            response = client.post(
                "/analysis/compare-preview",
                json={
                    "source_path": str(sample),
                    "quality_value": 35,
                    "encoder": "av1_nvenc",
                    "mode": "side_by_side",
                    "window": {"start_seconds": 2.5, "duration_seconds": 3},
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["mode"], "side_by_side")
        self.assertEqual(response.json()["previews"][0]["path"], str(preview))
        self.assertIn(str(preview), state.compare_preview_paths)
        windows = captured["windows"]
        self.assertEqual(captured["mode"], "side_by_side")
        self.assertEqual(len(windows), 1)
        self.assertEqual(windows[0].start_seconds, 2.5)
        self.assertEqual(windows[0].duration_seconds, 3)

    def test_compare_preview_refuses_splice_mode(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            sample = root / "movie.mp4"
            sample.write_bytes(b"x")
            client, api_module = make_client_with_module(temp)
            state = client.app.state.backend_state
            state.scan_result = api_module.ScanResult.from_dict(scan_payload(sample))
            state.analysis_result = {
                "preset": "efficient",
                "summary": {"total": 1, "recommended": 1},
                "recommendations": [],
                "by_source": {
                    str(sample): {
                        "source_path": str(sample),
                        "status": "recommended",
                        "windows": [{"start_seconds": 2.0, "duration_seconds": 1.0}],
                        "candidates": [{"quality_value": 35, "encoder": "av1_nvenc"}],
                    }
                },
            }

            response = client.post(
                "/analysis/compare-preview",
                json={
                    "source_path": str(sample),
                    "quality_value": 35,
                    "encoder": "av1_nvenc",
                    "mode": "splice",
                },
            )

        self.assertEqual(response.status_code, 400)
        self.assertIn("Unsupported compare preview mode: splice", response.json()["detail"])

    def test_compare_preview_requires_timestamp_window(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            sample = root / "movie.mp4"
            sample.write_bytes(b"x")
            client, api_module = make_client_with_module(temp)
            state = client.app.state.backend_state
            state.scan_result = api_module.ScanResult.from_dict(scan_payload(sample))
            state.analysis_result = {
                "preset": "efficient",
                "summary": {"total": 1, "recommended": 1},
                "recommendations": [],
                "by_source": {
                    str(sample): {
                        "source_path": str(sample),
                        "status": "recommended",
                        "preset": "efficient",
                        "recommended_cq": 35,
                        "recommended_encoder": "av1_nvenc",
                        "windows": [{"start_seconds": 2.0, "duration_seconds": 1.0}],
                        "candidates": [{"quality_value": 35, "encoder": "av1_nvenc"}],
                    }
                },
            }

            response = client.post(
                "/analysis/compare-preview",
                json={
                    "source_path": str(sample),
                    "quality_value": 35,
                    "encoder": "av1_nvenc",
                    "mode": "side_by_side",
                },
            )

        self.assertEqual(response.status_code, 400)
        self.assertIn("Timestamp", response.json()["detail"])

    def test_compare_preview_refuses_unknown_mode(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            sample = root / "movie.mp4"
            sample.write_bytes(b"x")
            client, api_module = make_client_with_module(temp)
            state = client.app.state.backend_state
            state.scan_result = api_module.ScanResult.from_dict(scan_payload(sample))
            state.analysis_result = {
                "preset": "efficient",
                "summary": {"total": 1, "recommended": 1},
                "recommendations": [],
                "by_source": {
                    str(sample): {
                        "source_path": str(sample),
                        "status": "recommended",
                        "windows": [{"start_seconds": 2.0, "duration_seconds": 1.0}],
                        "candidates": [{"quality_value": 35, "encoder": "av1_nvenc"}],
                    }
                },
            }

            response = client.post(
                "/analysis/compare-preview",
                json={
                    "source_path": str(sample),
                    "quality_value": 35,
                    "encoder": "av1_nvenc",
                    "mode": "mystery",
                },
            )

        self.assertEqual(response.status_code, 400)
        self.assertIn("Unsupported compare preview mode", response.json()["detail"])

    def test_compare_preview_refuses_unavailable_cq(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            sample = root / "movie.mp4"
            sample.write_bytes(b"x")
            client, api_module = make_client_with_module(temp)
            state = client.app.state.backend_state
            state.scan_result = api_module.ScanResult.from_dict(scan_payload(sample))
            state.analysis_result = {
                "preset": "efficient",
                "summary": {"total": 1, "recommended": 1},
                "recommendations": [],
                "by_source": {
                    str(sample): {
                        "source_path": str(sample),
                        "status": "recommended",
                        "windows": [{"start_seconds": 2.0, "duration_seconds": 1.0}],
                        "candidates": [{"quality_value": 35, "encoder": "av1_nvenc"}],
                    }
                },
            }

            response = client.post(
                "/analysis/compare-preview",
                json={
                    "source_path": str(sample),
                    "quality_value": 36,
                    "encoder": "av1_nvenc",
                },
            )

        self.assertEqual(response.status_code, 400)
        self.assertIn("not available", response.json()["detail"])


def make_client(state_dir: str):
    return make_client_with_module(state_dir)[0]


def plan_for_api(source: Path, output: Path) -> PlanResult:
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
                quality_value=40,
                encoder="av1_nvenc",
            )
        ],
        skipped=[],
    )


def make_client_with_module(state_dir: str):
    assert TestClient is not None
    old_state_dir = os.environ.get("MEDIA_TRANSCODE_STATE_DIR")
    os.environ["MEDIA_TRANSCODE_STATE_DIR"] = state_dir
    try:
        import media_transcode_gui.api as api_module

        api_module = importlib.reload(api_module)
        return TestClient(api_module.create_app()), api_module
    finally:
        if old_state_dir is None:
            os.environ.pop("MEDIA_TRANSCODE_STATE_DIR", None)
        else:
            os.environ["MEDIA_TRANSCODE_STATE_DIR"] = old_state_dir


def start_analysis_worker(state, root: Path, **kwargs):
    worker = AnalysisWorker(
        history=state.history,
        decisions=state.analysis_decisions,
        session=state.session,
        queue_store=state.analysis_queue,
        state_dir=root,
        poll_interval=0.01,
        **kwargs,
    )
    thread = threading.Thread(target=worker.run_forever, daemon=True)
    thread.start()
    for _ in range(100):
        if state.analysis_queue.worker_status().get("alive"):
            break
        time.sleep(0.01)
    return worker, thread


def scan_payload(path: Path) -> dict[str, object]:
    return {
        "input_paths": [str(path.parent)],
        "include_subfolders": False,
        "skip_hevc": True,
        "items": [
            {
                "path": str(path),
                "root_path": str(path.parent),
                "relative_path": path.name,
                "extension": path.suffix,
                "size_bytes": path.stat().st_size,
                "codec_name": "h264",
                "codec_label": "H.264",
                "width": 1920,
                "height": 1080,
                "duration_seconds": 10.0,
                "bit_rate": 1_000_000,
                "action": "convert",
                "reason": "Needs transcode",
                "errors": [],
            }
        ],
    }


def scan_payloads(*paths: Path) -> dict[str, object]:
    if not paths:
        raise ValueError("at least one path is required")
    payload = scan_payload(paths[0])
    payload["input_paths"] = [str(path) for path in paths]
    payload["items"] = [scan_payload(path)["items"][0] for path in paths]
    return payload


if __name__ == "__main__":
    unittest.main()
