from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from media_transcode_gui.session import SessionStore


class SessionStoreTest(unittest.TestCase):
    def test_missing_session_loads_empty_shape(self) -> None:
        with TemporaryDirectory() as temp:
            store = SessionStore(Path(temp) / "session.json")

            session = store.load()

        self.assertEqual(session["version"], 1)
        self.assertEqual(session["ui"], {})
        self.assertIsNone(session["scan_result"])
        self.assertIsNone(session["plan_result"])
        self.assertIsNone(session["analysis_result"])

    def test_session_round_trip_normalizes_unknown_shape(self) -> None:
        with TemporaryDirectory() as temp:
            store = SessionStore(Path(temp) / "session.json")

            saved = store.save(
                {
                    "ui": {"paths": ["/tmp/movie.mp4"]},
                    "scan_result": "not a scan",
                    "plan_result": {"settings": {}},
                    "analysis_result": {
                        "by_source": {
                            "/tmp/movie.mp4": {
                                "status": "recommended",
                                "recommended_cq": 28,
                            }
                        }
                    },
                }
            )
            loaded = store.load()

        self.assertEqual(saved["ui"]["paths"], ["/tmp/movie.mp4"])
        self.assertEqual(loaded["ui"]["paths"], ["/tmp/movie.mp4"])
        self.assertIsNone(loaded["scan_result"])
        self.assertIsInstance(loaded["plan_result"], dict)
        self.assertEqual(
            loaded["analysis_result"]["by_source"]["/tmp/movie.mp4"]["recommended_cq"],
            28,
        )

    def test_invalid_session_file_loads_empty_shape(self) -> None:
        with TemporaryDirectory() as temp:
            path = Path(temp) / "session.json"
            path.write_text("{broken", encoding="utf-8")
            store = SessionStore(path)

            session = store.load()
            backups = list(Path(temp).glob("session.json.corrupt-*"))

        self.assertEqual(session["ui"], {})
        self.assertEqual(len(backups), 1)
        self.assertIn("Session file was corrupt", store.last_warning or "")
        self.assertFalse(path.exists())

    def test_session_keeps_compact_advanced_preview_payload(self) -> None:
        with TemporaryDirectory() as temp:
            store = SessionStore(Path(temp) / "session.json")

            saved = store.save(
                {
                    "ui": {
                        "advanced": {
                            "folder": "/media/videos",
                            "preview": {
                                "input_paths": ["/media/videos"],
                                "items": [
                                    {
                                        "path": "/tmp/movie.mp4",
                                        "size_bytes": 1000,
                                        "action": "convert",
                                        "unexpected_blob": {"x": 1},
                                    }
                                ],
                            },
                            "preview_stale": False,
                        }
                    }
                }
            )
            loaded = store.load()

        self.assertEqual(saved["ui"]["advanced"]["folder"], "/media/videos")
        preview = saved["ui"]["advanced"]["preview"]
        self.assertEqual(preview["items"][0]["path"], "/tmp/movie.mp4")
        self.assertNotIn("unexpected_blob", preview["items"][0])
        self.assertFalse(saved["ui"]["advanced"]["preview_stale"])
        self.assertEqual(loaded["ui"]["advanced"]["preview"]["items"][0]["path"], "/tmp/movie.mp4")
        self.assertFalse(loaded["ui"]["advanced"]["preview_stale"])

    def test_stale_null_analysis_save_does_not_delete_worker_results(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            movie = root / "movie.mp4"
            scan = {
                "input_paths": [str(movie)],
                "items": [{"path": str(movie), "size_bytes": 100, "action": "convert"}],
            }
            store = SessionStore(root / "session.json")
            store.save({"ui": {"paths": [str(movie)]}, "scan_result": scan})
            store.merge_analysis_result(
                {
                    "preset": "efficient",
                    "by_source": {
                        str(movie): {
                            "source_path": str(movie),
                            "status": "recommended",
                            "recommended_cq": 30,
                        }
                    },
                }
            )

            saved = store.save(
                {
                    "ui": {"paths": [str(movie)]},
                    "scan_result": scan,
                    "analysis_result": None,
                }
            )

            self.assertEqual(
                saved["analysis_result"]["by_source"][str(movie)]["recommended_cq"],
                30,
            )

    def test_ui_save_replaces_manual_pick_with_reanalyze_result(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            movie = root / "movie.mp4"
            movie.write_bytes(b"data")
            scan = {
                "input_paths": [str(movie)],
                "items": [{"path": str(movie), "size_bytes": 100, "action": "convert"}],
            }
            store = SessionStore(root / "session.json")
            store.save(
                {
                    "ui": {"paths": [str(movie)]},
                    "scan_result": scan,
                    "analysis_result": {
                        "preset": "efficient",
                        "by_source": {
                            str(movie): {
                                "source_path": str(movie),
                                "status": "recommended",
                                "recommended_cq": 40,
                                "manual_selected": True,
                                "reason": "Selected AV1 CQ 40",
                            }
                        },
                    },
                }
            )

            saved = store.save(
                {
                    "ui": {"paths": [str(movie)]},
                    "scan_result": scan,
                    "analysis_result": {
                        "preset": "efficient",
                        "by_source": {
                            str(movie): {
                                "source_path": str(movie),
                                "status": "recommended",
                                "recommended_cq": 32,
                                "analyzed_at": "2026-07-18T18:28:53+00:00",
                                "reason": "Analysis complete; AV1 CQ 32 selected",
                            }
                        },
                    },
                }
            )

            recommendation = saved["analysis_result"]["by_source"][str(movie)]
            self.assertEqual(recommendation["recommended_cq"], 32)
            self.assertNotIn("manual_selected", recommendation)


if __name__ == "__main__":
    unittest.main()
