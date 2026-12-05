from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from media_transcode_gui.inventory_repair import (
    InventoryRecoveryConflict,
    repair_inventory,
)
from media_transcode_gui.session import SessionStore


def scan(*paths: str) -> dict[str, object]:
    return {
        "input_paths": list(paths),
        "include_subfolders": False,
        "skip_hevc": True,
        "skip_av1": True,
        "items": [
            {
                "path": path,
                "root_path": str(Path(path).parent),
                "relative_path": Path(path).name,
                "extension": ".mp4",
                "size_bytes": 100,
                "codec_name": "h264",
                "codec_label": "H.264",
                "width": 1920,
                "height": 1080,
                "duration_seconds": 60,
                "bit_rate": 1000,
                "action": "convert",
                "reason": "Needs transcode",
            }
            for path in paths
        ],
    }


class InventoryRepairTest(unittest.TestCase):
    def test_repair_is_idempotent_and_preserves_richer_analysis(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            first = str(root / "first.mp4")
            second = str(root / "second.mp4")
            store = SessionStore(root / "session.json")
            store.save({"ui": {"paths": [second]}, "scan_result": scan(second)})
            older_analysis = {
                "preset": "efficient",
                "by_source": {
                    first: {"source_path": first, "status": "recommended", "recommended_cq": 30},
                    second: {"source_path": second, "status": "recommended", "recommended_cq": 32},
                },
            }
            latest_subset = {
                "preset": "efficient",
                "by_source": {
                    second: {"source_path": second, "status": "recommended", "reason": "fresh"},
                },
            }

            first_report = repair_inventory(
                store,
                expected_paths=[first, second],
                expected_count=2,
                scan_sources=[scan(first, second), scan(second)],
                analysis_sources=[older_analysis, latest_subset],
            )
            first_bytes = store.path.read_bytes()
            second_report = repair_inventory(
                store,
                expected_paths=[first, second],
                expected_count=2,
                scan_sources=[scan(first, second), scan(second)],
                analysis_sources=[older_analysis, latest_subset],
            )

            self.assertTrue(first_report.changed)
            self.assertFalse(second_report.changed)
            self.assertEqual(store.path.read_bytes(), first_bytes)
            self.assertEqual(second_report.inventory_count, 2)
            self.assertEqual(second_report.analysis_count, 2)
            saved_second = store.load()["analysis_result"]["by_source"][second]
            self.assertEqual(saved_second["recommended_cq"], 32)
            self.assertEqual(saved_second["reason"], "fresh")

    def test_material_membership_conflict_aborts_without_writing(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            expected = str(root / "expected.mp4")
            unexpected = str(root / "unexpected.mp4")
            store = SessionStore(root / "session.json")
            store.save({"ui": {"paths": [expected]}, "scan_result": scan(expected)})
            before = store.path.read_bytes()

            with self.assertRaises(InventoryRecoveryConflict):
                repair_inventory(
                    store,
                    expected_paths=[expected],
                    expected_count=1,
                    scan_sources=[scan(expected, unexpected)],
                )

            self.assertEqual(store.path.read_bytes(), before)

    def test_normalization_collision_merges_to_one_rich_row(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            canonical = str(root / "movie.mp4")
            alias = str(root / "folder" / ".." / "movie.mp4")
            source = scan(alias, canonical)
            source["items"][0]["codec_label"] = None
            source["items"][1]["analysis_reason"] = "kept"
            store = SessionStore(root / "session.json")

            report = repair_inventory(
                store,
                expected_paths=[canonical, alias],
                expected_count=1,
                scan_sources=[source],
            )

            items = store.load()["scan_result"]["items"]
            self.assertEqual(report.inventory_count, 1)
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["path"], canonical)
            self.assertEqual(items[0]["codec_label"], "H.264")
            self.assertEqual(items[0]["analysis_reason"], "kept")


if __name__ == "__main__":
    unittest.main()
