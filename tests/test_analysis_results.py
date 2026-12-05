from __future__ import annotations

import unittest

from media_transcode_gui.analysis_results import (
    analysis_result_from_recommendations,
    has_analysis_rows,
    merge_analysis_recommendation,
    merge_analysis_results,
)


class AnalysisResultsTest(unittest.TestCase):
    def test_result_summary_counts_recommendation_statuses(self) -> None:
        result = analysis_result_from_recommendations(
            {
                "/tmp/one.mp4": {"source_path": "/tmp/one.mp4", "status": "recommended"},
                "/tmp/two.mp4": {"source_path": "/tmp/two.mp4", "status": "not_worth"},
                "/tmp/three.mp4": {"source_path": "/tmp/three.mp4", "status": "error"},
            },
            preset="efficient",
        )

        self.assertEqual(result["summary"]["total"], 3)
        self.assertEqual(result["summary"]["recommended"], 1)
        self.assertEqual(result["summary"]["not_worth"], 1)
        self.assertEqual(result["summary"]["error"], 1)
        self.assertTrue(has_analysis_rows(result))

    def test_merge_preserves_existing_recommendations(self) -> None:
        result = merge_analysis_recommendation(
            {
                "preset": "efficient",
                "summary": {"total": 1},
                "recommendations": [],
                "by_source": {"/tmp/one.mp4": {"source_path": "/tmp/one.mp4", "status": "recommended"}},
            },
            {"source_path": "/tmp/two.mp4", "status": "already_tried"},
            preset="efficient",
        )

        self.assertEqual(set(result["by_source"]), {"/tmp/one.mp4", "/tmp/two.mp4"})
        self.assertEqual(result["summary"]["already_tried"], 1)

    def test_empty_result_is_not_persistable_truth(self) -> None:
        result = analysis_result_from_recommendations({}, preset="efficient")

        self.assertFalse(has_analysis_rows(result))

    def test_authoritative_merge_replaces_prior_manual_selection(self) -> None:
        path = "/tmp/movie.mp4"
        existing = analysis_result_from_recommendations(
            {
                path: {
                    "source_path": path,
                    "status": "recommended",
                    "recommended_cq": 40,
                    "manual_selected": True,
                    "reason": "Selected AV1 CQ 40",
                    "candidates": [{"quality_value": 40, "encoder": "av1_nvenc"}],
                }
            },
            preset="efficient",
        )
        incoming = analysis_result_from_recommendations(
            {
                path: {
                    "source_path": path,
                    "status": "recommended",
                    "recommended_cq": 32,
                    "analyzed_at": "2026-07-18T18:28:53+00:00",
                    "reason": "Analysis complete; AV1 CQ 32 selected",
                    "candidates": [
                        {"quality_value": 36, "encoder": "av1_nvenc"},
                        {"quality_value": 32, "encoder": "av1_nvenc"},
                    ],
                }
            },
            preset="efficient",
        )

        merged = merge_analysis_results(existing, incoming, preserve_manual=False)

        self.assertEqual(merged["by_source"][path]["recommended_cq"], 32)
        self.assertNotIn("manual_selected", merged["by_source"][path])
        self.assertEqual(
            [item["quality_value"] for item in merged["by_source"][path]["candidates"]],
            [36, 32],
        )

    def test_status_poll_keeps_manual_for_same_analysis_stamp(self) -> None:
        path = "/tmp/movie.mp4"
        analyzed_at = "2026-07-18T19:14:08+00:00"
        existing = analysis_result_from_recommendations(
            {
                path: {
                    "source_path": path,
                    "status": "recommended",
                    "recommended_cq": 24,
                    "manual_selected": True,
                    "analyzed_at": analyzed_at,
                    "reason": "Selected AV1 CQ 24",
                }
            },
            preset="efficient",
        )
        incoming = analysis_result_from_recommendations(
            {
                path: {
                    "source_path": path,
                    "status": "not_worth",
                    "recommended_cq": None,
                    "analyzed_at": analyzed_at,
                    "reason": "No CQ met both quality and savings targets",
                }
            },
            preset="efficient",
        )

        merged = merge_analysis_results(existing, incoming, preserve_manual=True)

        self.assertEqual(merged["by_source"][path]["recommended_cq"], 24)
        self.assertTrue(merged["by_source"][path]["manual_selected"])
        self.assertEqual(merged["by_source"][path]["status"], "recommended")

    def test_status_poll_keeps_manual_not_worth_for_same_analysis_stamp(self) -> None:
        path = "/tmp/movie.mp4"
        analyzed_at = "2026-07-18T19:14:08+00:00"
        existing = analysis_result_from_recommendations(
            {
                path: {
                    "source_path": path,
                    "status": "not_worth",
                    "recommended_cq": None,
                    "manual_not_worth": True,
                    "analyzed_at": analyzed_at,
                    "reason": "Manually marked not worth",
                }
            },
            preset="efficient",
        )
        incoming = analysis_result_from_recommendations(
            {
                path: {
                    "source_path": path,
                    "status": "recommended",
                    "recommended_cq": 30,
                    "analyzed_at": analyzed_at,
                    "reason": "Quality and savings targets met",
                }
            },
            preset="efficient",
        )

        merged = merge_analysis_results(existing, incoming, preserve_manual=True)

        self.assertEqual(merged["by_source"][path]["status"], "not_worth")
        self.assertIsNone(merged["by_source"][path]["recommended_cq"])
        self.assertTrue(merged["by_source"][path]["manual_not_worth"])
        self.assertEqual(
            merged["by_source"][path]["reason"],
            "Manually marked not worth",
        )

    def test_new_analysis_stamp_replaces_stale_manual_not_worth(self) -> None:
        path = "/tmp/movie.mp4"
        existing = analysis_result_from_recommendations(
            {
                path: {
                    "source_path": path,
                    "status": "not_worth",
                    "recommended_cq": None,
                    "manual_not_worth": True,
                    "analyzed_at": "2026-07-18T19:14:08+00:00",
                    "reason": "Manually marked not worth",
                }
            },
            preset="efficient",
        )
        incoming = analysis_result_from_recommendations(
            {
                path: {
                    "source_path": path,
                    "status": "recommended",
                    "recommended_cq": 30,
                    "analyzed_at": "2026-07-19T19:14:08+00:00",
                    "reason": "Quality and savings targets met",
                }
            },
            preset="efficient",
        )

        merged = merge_analysis_results(existing, incoming, preserve_manual=True)

        self.assertEqual(merged["by_source"][path]["status"], "recommended")
        self.assertEqual(merged["by_source"][path]["recommended_cq"], 30)
        self.assertNotIn("manual_not_worth", merged["by_source"][path])

    def test_new_analysis_stamp_replaces_stale_manual_pick(self) -> None:
        path = "/tmp/movie.mp4"
        existing = analysis_result_from_recommendations(
            {
                path: {
                    "source_path": path,
                    "status": "recommended",
                    "recommended_cq": 44,
                    "manual_selected": True,
                    "reason": "Selected AV1 CQ 44",
                }
            },
            preset="efficient",
        )
        incoming = analysis_result_from_recommendations(
            {
                path: {
                    "source_path": path,
                    "status": "not_worth",
                    "recommended_cq": None,
                    "analyzed_at": "2026-07-21T05:44:40+00:00",
                    "reason": "No CQ met both quality and savings targets",
                    "candidates": [{"quality_value": 28, "encoder": "av1_nvenc"}],
                }
            },
            preset="efficient",
        )

        merged = merge_analysis_results(existing, incoming, preserve_manual=True)

        self.assertEqual(merged["by_source"][path]["status"], "not_worth")
        self.assertIsNone(merged["by_source"][path].get("recommended_cq"))
        self.assertNotIn("manual_selected", merged["by_source"][path])
        self.assertEqual(
            merged["by_source"][path]["analyzed_at"],
            "2026-07-21T05:44:40+00:00",
        )


if __name__ == "__main__":
    unittest.main()
