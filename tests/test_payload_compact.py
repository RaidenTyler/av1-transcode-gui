from __future__ import annotations

import unittest

from media_transcode_gui.payload_compact import (
    compact_analysis_result,
    compact_recommendation,
    compact_run_dict,
    compact_run_settings,
)
from media_transcode_gui.session import normalize_session


class PayloadCompactTest(unittest.TestCase):
    def test_compact_recommendation_drops_sample_matrices(self) -> None:
        rec = {
            "source_path": "/videos/a.mp4",
            "status": "recommended",
            "analyzed_at": "2026-07-15T18:54:32+00:00",
            "recommended_cq": 32,
            "recommended_encoder": "av1_nvenc",
            "estimated_savings_ratio": 0.5,
            "windows": [{"start_seconds": 1, "duration_seconds": 8}],
            "size_windows": [{"start_seconds": 2, "duration_seconds": 8}],
            "phase_timings": {"probe": 1.2},
            "matched_history": [{"id": "x"}],
            "candidates": [
                {
                    "quality_value": 32,
                    "encoder": "av1_nvenc",
                    "estimated_output_size_bytes": 100,
                    "vmaf_score": 95.0,
                    "sample_vmaf_scores": [1, 2, 3],
                    "source_sample_size_bytes": 999,
                },
                {
                    "quality_value": 40,
                    "encoder": "av1_nvenc",
                    "estimated_output_size_bytes": 50,
                },
            ],
        }
        compact = compact_recommendation(rec)
        assert compact is not None
        self.assertNotIn("windows", compact)
        self.assertNotIn("size_windows", compact)
        self.assertNotIn("phase_timings", compact)
        self.assertNotIn("matched_history", compact)
        self.assertEqual(compact["analyzed_at"], "2026-07-15T18:54:32+00:00")
        self.assertEqual(len(compact["candidates"]), 1)
        self.assertEqual(compact["candidates"][0]["quality_value"], 32)
        self.assertNotIn("sample_vmaf_scores", compact["candidates"][0])

    def test_compact_run_settings_keeps_only_job_paths(self) -> None:
        settings = {
            "preset": "efficient",
            "output_mode": "beside_original",
            "analysis_recommendations": {
                "/videos/keep.mp4": {
                    "source_path": "/videos/keep.mp4",
                    "status": "recommended",
                    "recommended_cq": 32,
                    "windows": [1],
                    "candidates": [
                        {"quality_value": 32, "encoder": "av1_nvenc", "vmaf_score": 90}
                    ],
                },
                "/videos/drop.mp4": {
                    "source_path": "/videos/drop.mp4",
                    "status": "recommended",
                    "recommended_cq": 40,
                },
            },
        }
        compact = compact_run_settings(settings, job_source_paths={"/videos/keep.mp4"})
        recs = compact["analysis_recommendations"]
        self.assertEqual(set(recs), {"/videos/keep.mp4"})
        self.assertNotIn("windows", recs["/videos/keep.mp4"])

    def test_compact_run_dict_slims_settings(self) -> None:
        run = {
            "id": "run-1",
            "jobs": [{"source_path": "/videos/a.mp4", "status": "success"}],
            "settings": {
                "analysis_recommendations": {
                    "/videos/a.mp4": {
                        "source_path": "/videos/a.mp4",
                        "recommended_cq": 32,
                        "windows": [{"x": 1}],
                        "candidates": [
                            {"quality_value": 32, "encoder": "av1_nvenc"},
                            {"quality_value": 40, "encoder": "av1_nvenc"},
                        ],
                    },
                    "/videos/other.mp4": {"source_path": "/videos/other.mp4"},
                }
            },
        }
        compact = compact_run_dict(run)
        recs = compact["settings"]["analysis_recommendations"]
        self.assertEqual(set(recs), {"/videos/a.mp4"})
        self.assertEqual(len(recs["/videos/a.mp4"]["candidates"]), 1)

    def test_session_normalize_compacts_analysis(self) -> None:
        session = normalize_session(
            {
                "analysis_result": {
                    "preset": "efficient",
                    "recommendations": [
                        {
                            "source_path": "/videos/a.mp4",
                            "status": "recommended",
                            "recommended_cq": 32,
                            "windows": [{"start_seconds": 1, "duration_seconds": 8}],
                            "phase_timings": {"x": 1},
                            "candidates": [
                                {
                                    "quality_value": 32,
                                    "encoder": "av1_nvenc",
                                    "sample_vmaf_scores": [1],
                                }
                            ],
                        }
                    ],
                    "by_source": {},
                }
            }
        )
        rec = session["analysis_result"]["recommendations"][0]
        self.assertEqual(
            rec["windows"],
            [{"start_seconds": 1, "duration_seconds": 8}],
        )
        self.assertNotIn("phase_timings", rec)
        self.assertNotIn("sample_vmaf_scores", rec["candidates"][0])

    def test_session_normalize_preserves_all_selectable_candidates(self) -> None:
        session = normalize_session(
            {
                "analysis_result": {
                    "preset": "efficient",
                    "recommendations": [
                        {
                            "source_path": "/videos/a.mp4",
                            "status": "recommended",
                            "recommended_cq": 30,
                            "recommended_encoder": "av1_nvenc",
                            "candidates": [
                                {
                                    "quality_value": quality,
                                    "encoder": "av1_nvenc",
                                    "vmaf_score": 95.0,
                                    "sample_vmaf_scores": [94.0, 96.0],
                                }
                                for quality in (32, 30, 28, 26, 24)
                            ],
                        }
                    ],
                    "by_source": {},
                }
            }
        )

        candidates = session["analysis_result"]["recommendations"][0]["candidates"]
        self.assertEqual(
            [candidate["quality_value"] for candidate in candidates],
            [32, 30, 28, 26, 24],
        )
        self.assertTrue(all("sample_vmaf_scores" not in candidate for candidate in candidates))

    def test_compact_analysis_result_rebuilds_by_source(self) -> None:
        result = compact_analysis_result(
            {
                "preset": "efficient",
                "recommendations": [
                    {
                        "source_path": "/videos/a.mp4",
                        "status": "recommended",
                        "windows": [{"start_seconds": 1, "duration_seconds": 8}],
                    }
                ],
                "by_source": {},
            }
        )
        assert result is not None
        self.assertIn("/videos/a.mp4", result["by_source"])
        self.assertEqual(
            result["by_source"]["/videos/a.mp4"]["windows"],
            [{"start_seconds": 1, "duration_seconds": 8}],
        )

    def test_compact_recommendation_caps_candidates_without_recommended_cq(self) -> None:
        rec = {
            "source_path": "/videos/a.mp4",
            "status": "not_worth",
            "recommended_cq": None,
            "candidates": [
                {"quality_value": 40, "encoder": "av1_nvenc", "vmaf_score": 90},
                {"quality_value": 36, "encoder": "av1_nvenc", "vmaf_score": 95},
                {"quality_value": 32, "encoder": "av1_nvenc", "vmaf_score": 97},
            ],
        }
        compact = compact_recommendation(rec)
        assert compact is not None
        self.assertEqual(len(compact["candidates"]), 1)
        self.assertEqual(compact["candidates"][0]["quality_value"], 40)


if __name__ == "__main__":
    unittest.main()
