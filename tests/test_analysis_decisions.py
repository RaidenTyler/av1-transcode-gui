from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from media_transcode_gui.analysis import ANALYSIS_STATUS_ALREADY_TRIED, ANALYSIS_STATUS_NOT_WORTH
from media_transcode_gui.analysis_decisions import AnalysisDecisionStore
from media_transcode_gui.api import AppState, _apply_analysis_decisions
from media_transcode_gui.models import ScanItem, ScanResult


class AnalysisDecisionTest(unittest.TestCase):
    def test_not_worth_decision_does_not_hide_scan_item(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            movie = root / "movie.mp4"
            movie.write_bytes(b"video")
            item = scan_item(movie)
            store = AnalysisDecisionStore(root / "decisions.json")
            store.record_not_worth(
                item,
                {
                    "status": ANALYSIS_STATUS_NOT_WORTH,
                    "reason": "Already efficient",
                    "estimated_savings_ratio": 0.10,
                },
                preset="efficient",
                encoder="av1_nvenc",
            )
            state = AppState(analysis_decisions=store)

            scan = ScanResult(
                input_paths=[str(root)],
                include_subfolders=False,
                skip_hevc=True,
                items=[item],
            )
            next_scan = _apply_analysis_decisions(scan, state)

        self.assertEqual(next_scan.items[0].action, "convert")
        self.assertEqual(next_scan.items[0].reason, "Needs transcode")
        self.assertEqual(next_scan.items[0].analysis_decision["status"], ANALYSIS_STATUS_NOT_WORTH)
        self.assertEqual(next_scan.items[0].analysis_decision["reason"], "Already efficient")

    def test_changed_file_size_does_not_match_old_decision(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            movie = root / "movie.mp4"
            movie.write_bytes(b"video")
            item = scan_item(movie)
            store = AnalysisDecisionStore(root / "decisions.json")
            store.record_not_worth(
                item,
                {"status": ANALYSIS_STATUS_NOT_WORTH, "reason": "Already efficient"},
                preset="efficient",
                encoder="av1_nvenc",
            )
            movie.write_bytes(b"different video")
            changed_item = replace(item, size_bytes=movie.stat().st_size)
            state = AppState(analysis_decisions=store)

            scan = ScanResult(
                input_paths=[str(root)],
                include_subfolders=False,
                skip_hevc=True,
                items=[changed_item],
            )
            next_scan = _apply_analysis_decisions(scan, state)

        self.assertEqual(next_scan.items[0].action, "convert")
        self.assertIsNone(next_scan.items[0].analysis_decision)

    def test_scan_annotation_is_preset_and_encoder_specific(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            movie = root / "movie.mp4"
            movie.write_bytes(b"video")
            item = scan_item(movie)
            store = AnalysisDecisionStore(root / "decisions.json")
            store.record_not_worth(
                item,
                {"status": ANALYSIS_STATUS_NOT_WORTH, "reason": "Efficient was too small"},
                preset="efficient",
                encoder="av1_nvenc",
            )
            state = AppState(analysis_decisions=store)
            scan = ScanResult(
                input_paths=[str(root)],
                include_subfolders=False,
                skip_hevc=True,
                items=[item],
            )

            efficient_scan = _apply_analysis_decisions(
                scan,
                state,
                preset="efficient",
                encoder="av1_nvenc",
            )
            balanced_scan = _apply_analysis_decisions(
                scan,
                state,
                preset="balanced",
                encoder="av1_nvenc",
            )

        self.assertEqual(efficient_scan.items[0].analysis_decision["status"], ANALYSIS_STATUS_NOT_WORTH)
        self.assertIsNone(balanced_scan.items[0].analysis_decision)

    def test_recommendation_cache_restores_matching_preset(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            movie = root / "movie.mp4"
            movie.write_bytes(b"video")
            item = scan_item(movie)
            store = AnalysisDecisionStore(root / "decisions.json")
            store.record_recommendation(
                item,
                {
                    "source_path": str(movie),
                    "status": "recommended",
                    "recommended_cq": 29,
                    "estimated_savings_ratio": 0.42,
                },
                preset="efficient",
                encoder="av1_nvenc",
            )

            restored = store.cached_recommendations(
                [item],
                preset="efficient",
                encoder="av1_nvenc",
            )

        self.assertEqual(restored[str(movie)]["recommended_cq"], 29)

    def test_recommendation_cache_is_preset_specific(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            movie = root / "movie.mp4"
            movie.write_bytes(b"video")
            item = scan_item(movie)
            store = AnalysisDecisionStore(root / "decisions.json")
            store.record_recommendation(
                item,
                {
                    "source_path": str(movie),
                    "status": "recommended",
                    "recommended_cq": 29,
                },
                preset="efficient",
                encoder="av1_nvenc",
            )

            restored = store.cached_recommendations(
                [item],
                preset="balanced",
                encoder="av1_nvenc",
            )

        self.assertEqual(restored, {})

    def test_recommendation_cache_replaces_same_path_size_preset_and_encoder(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            movie = root / "movie.mp4"
            movie.write_bytes(b"video")
            item = scan_item(movie)
            store = AnalysisDecisionStore(root / "decisions.json")
            store.record_recommendation(
                item,
                {
                    "source_path": str(movie),
                    "status": "recommended",
                    "recommended_cq": 40,
                    "recommended_encoder": "av1_nvenc",
                    "reason": "old cached analysis",
                },
                preset="efficient",
                encoder="av1_nvenc",
            )
            store.record_recommendation(
                item,
                {
                    "source_path": str(movie),
                    "status": "recommended",
                    "recommended_cq": 38,
                    "recommended_encoder": "av1_nvenc",
                    "reason": "fresh manual analysis",
                },
                preset="efficient",
                encoder="av1_nvenc",
            )

            restored = store.cached_recommendations(
                [item],
                preset="efficient",
                encoder="av1_nvenc",
            )
            decision_count = len(store.list_decisions())

        self.assertEqual(restored[str(movie)]["recommended_cq"], 38)
        self.assertEqual(restored[str(movie)]["reason"], "fresh manual analysis")
        self.assertEqual(decision_count, 1)

    def test_already_tried_recommendation_is_not_cached(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            movie = root / "movie.mp4"
            movie.write_bytes(b"video")
            item = scan_item(movie)
            store = AnalysisDecisionStore(root / "decisions.json")

            store.record_recommendation(
                item,
                {
                    "source_path": str(movie),
                    "status": ANALYSIS_STATUS_ALREADY_TRIED,
                    "recommended_cq": 34,
                    "recommended_encoder": "av1_nvenc",
                    "reason": "AV1 CQ 34 was already tried for this source",
                },
                preset="efficient",
                encoder="av1_nvenc",
            )

            restored = store.cached_recommendations(
                [item],
                preset="efficient",
                encoder="av1_nvenc",
            )

        self.assertEqual(restored, {})
        self.assertEqual(store.list_decisions(), [])

    def test_stale_already_tried_cache_entry_is_ignored(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            movie = root / "movie.mp4"
            movie.write_bytes(b"video")
            item = scan_item(movie)
            store = AnalysisDecisionStore(root / "decisions.json")
            store.write_decisions(
                [
                    {
                        "identity": {
                            "path": str(movie),
                            "size_bytes": movie.stat().st_size,
                        },
                        "preset": "efficient",
                        "encoder": "av1_nvenc",
                        "status": ANALYSIS_STATUS_ALREADY_TRIED,
                        "recommendation": {
                            "source_path": str(movie),
                            "status": ANALYSIS_STATUS_ALREADY_TRIED,
                            "recommended_cq": 34,
                        },
                    }
                ]
            )

            restored = store.cached_recommendations(
                [item],
                preset="efficient",
                encoder="av1_nvenc",
            )

        self.assertEqual(restored, {})

    def test_apply_analysis_decisions_is_bulk_indexed(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            movie = root / "movie.mp4"
            movie.write_bytes(b"video")
            item = scan_item(movie)
            store = AnalysisDecisionStore(root / "decisions.json")
            store.record_not_worth(
                item,
                {"status": ANALYSIS_STATUS_NOT_WORTH, "reason": "Already efficient"},
                preset="efficient",
                encoder="av1_nvenc",
            )
            state = AppState(analysis_decisions=store)
            many_items = [
                replace(item, path=str(root / f"clip-{index}.mp4"), relative_path=f"clip-{index}.mp4")
                for index in range(2500)
            ]
            many_items[0] = item
            scan = ScanResult(
                input_paths=[str(root)],
                include_subfolders=False,
                skip_hevc=True,
                items=many_items,
            )

            read_count = {"n": 0}
            original_read = Path.read_text

            def counting_read(self, *args, **kwargs):
                if self == store.path:
                    read_count["n"] += 1
                return original_read(self, *args, **kwargs)

            Path.read_text = counting_read  # type: ignore[method-assign]
            try:
                next_scan = _apply_analysis_decisions(
                    scan,
                    state,
                    preset="efficient",
                    encoder="av1_nvenc",
                )
            finally:
                Path.read_text = original_read  # type: ignore[method-assign]

        self.assertEqual(next_scan.items[0].analysis_decision["status"], ANALYSIS_STATUS_NOT_WORTH)
        self.assertLessEqual(read_count["n"], 1)

    def test_matching_decision_uses_scan_item_size_without_restat(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            movie = root / "movie.mp4"
            movie.write_bytes(b"video")
            item = scan_item(movie)
            store = AnalysisDecisionStore(root / "decisions.json")
            store.record_not_worth(
                item,
                {"status": ANALYSIS_STATUS_NOT_WORTH, "reason": "Already efficient"},
                preset="efficient",
                encoder="av1_nvenc",
            )
            movie.unlink()
            decision = store.matching_decision(
                item,
                preset="efficient",
                encoder="av1_nvenc",
                status=ANALYSIS_STATUS_NOT_WORTH,
            )

        self.assertIsNotNone(decision)
        self.assertEqual(decision["status"], ANALYSIS_STATUS_NOT_WORTH)


def scan_item(path: Path) -> ScanItem:
    return ScanItem(
        path=str(path),
        root_path=str(path.parent),
        relative_path=path.name,
        extension=".mp4",
        size_bytes=path.stat().st_size,
        codec_name="h264",
        codec_label="H.264",
        width=1920,
        height=1080,
        duration_seconds=60.0,
        bit_rate=1_000_000,
        action="convert",
        reason="Needs transcode",
    )


if __name__ == "__main__":
    unittest.main()
