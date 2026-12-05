from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from media_transcode_gui.constants import OUTPUT_BESIDE, OUTPUT_FOLDER, OUTPUT_REPLACE
from media_transcode_gui.models import PlanSettings, ScanItem, ScanResult
from media_transcode_gui.plan import PlanValidationError, build_plan


class PlanTest(unittest.TestCase):
    def test_beside_original_auto_names_existing_av1_output(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            source.write_bytes(b"source")
            existing = root / "movie.av1.mp4"
            existing.write_bytes(b"exists")
            scan = scan_result([scan_item(source, root)])

            plan = build_plan(
                scan,
                plan_settings(scan, preset="efficient", output_mode=OUTPUT_BESIDE),
            )

        self.assertEqual(len(plan.jobs), 1)
        self.assertTrue(plan.jobs[0].output_path.endswith("movie.av1-1.mp4"))
        self.assertIsNone(plan.jobs[0].replacement_target_path)

    def test_plan_preserves_ordered_audio_codecs_from_scan(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            source.write_bytes(b"source")
            scan = scan_result([
                scan_item(source, root, audio_codecs=("aac", "vorbis"))
            ])

            plan = build_plan(
                scan,
                plan_settings(scan, preset="efficient", output_mode=OUTPUT_BESIDE),
            )

        self.assertEqual(plan.jobs[0].audio_codecs, ("aac", "vorbis"))

    def test_custom_output_name_replaces_hevc_name(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            source.write_bytes(b"source")
            scan = scan_result([scan_item(source, root)])

            plan = build_plan(
                scan,
                plan_settings(
                    scan,
                    preset="efficient",
                    output_mode=OUTPUT_BESIDE,
                    output_names={str(source): "My Clean Movie.mkv"},
                ),
            )

        self.assertEqual(plan.jobs[0].output_path, str(root / "My Clean Movie.mkv"))

    def test_custom_output_name_without_extension_preserves_source_extension(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            source.write_bytes(b"source")
            scan = scan_result([scan_item(source, root)])

            plan = build_plan(
                scan,
                plan_settings(
                    scan,
                    preset="efficient",
                    output_mode=OUTPUT_BESIDE,
                    output_names={str(source): "My Clean Movie"},
                ),
            )

        self.assertEqual(plan.jobs[0].output_path, str(root / "My Clean Movie.mp4"))

    def test_wmv_source_defaults_to_mp4_output_container(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.wmv"
            source.write_bytes(b"source")
            scan = scan_result([scan_item(source, root)])

            plan = build_plan(
                scan,
                plan_settings(scan, preset="efficient", output_mode=OUTPUT_BESIDE),
            )

        self.assertEqual(plan.jobs[0].output_path, str(root / "movie.av1.mp4"))

    def test_wmv_custom_output_name_without_extension_uses_mp4_output_container(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.wmv"
            source.write_bytes(b"source")
            scan = scan_result([scan_item(source, root)])

            plan = build_plan(
                scan,
                plan_settings(
                    scan,
                    preset="efficient",
                    output_mode=OUTPUT_BESIDE,
                    output_names={str(source): "My Clean Movie"},
                ),
            )

        self.assertEqual(plan.jobs[0].output_path, str(root / "My Clean Movie.mp4"))

    def test_same_stem_wmv_and_mp4_outputs_are_deduped_in_one_plan(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source_one = root / "Scene [A] #1's cut.wmv"
            source_two = root / "Scene [A] #1's cut.mp4"
            source_one.write_bytes(b"source")
            source_two.write_bytes(b"source")
            scan = scan_result([scan_item(source_one, root), scan_item(source_two, root)])

            plan = build_plan(
                scan,
                plan_settings(scan, preset="efficient", output_mode=OUTPUT_BESIDE),
            )

        self.assertEqual(
            [job.output_path for job in plan.jobs],
            [
                str(root / "Scene [A] #1's cut.av1.mp4"),
                str(root / "Scene [A] #1's cut.av1-1.mp4"),
            ],
        )

    def test_custom_output_name_shell_like_text_is_still_just_a_filename(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "Input [weird] #1.mp4"
            source.write_bytes(b"source")
            scan = scan_result([scan_item(source, root)])

            plan = build_plan(
                scan,
                plan_settings(
                    scan,
                    preset="efficient",
                    output_mode=OUTPUT_BESIDE,
                    output_names={str(source): "done; rm -rf nope #final"},
                ),
            )

        self.assertEqual(plan.jobs[0].output_path, str(root / "done; rm -rf nope #final.mp4"))

    def test_unanalyzed_item_is_not_runnable(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            source.write_bytes(b"source")
            scan = scan_result([scan_item(source, root)])

            plan = build_plan(
                scan,
                PlanSettings(preset="efficient", output_mode=OUTPUT_BESIDE),
            )

        self.assertEqual(plan.jobs, [])
        self.assertEqual(plan.skipped[0]["path"], str(source))
        self.assertEqual(plan.skipped[0]["reason"], "Analyze or choose a CQ before starting")

    def test_analyzed_candidate_below_average_quality_floor_is_not_runnable(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            source.write_bytes(b"source")
            scan = scan_result([scan_item(source, root)])
            recommendation = {
                "source_path": str(source),
                "status": "recommended",
                "recommended_cq": 40,
                "recommended_encoder": "av1_nvenc",
                "candidates": [
                    {
                        "quality_value": 40,
                        "encoder": "av1_nvenc",
                        "vmaf_score": 87.9,
                    }
                ],
            }

            plan = build_plan(
                scan,
                PlanSettings(
                    preset="efficient",
                    output_mode=OUTPUT_BESIDE,
                    analysis_recommendations={str(source): recommendation},
                ),
            )

        self.assertEqual(plan.jobs, [])
        self.assertIn("below the 88 average VMAF floor", plan.skipped[0]["reason"])

    def test_output_folder_preserves_recursive_structure(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp) / "input"
            output = Path(temp) / "output"
            source = root / "season" / "episode.mp4"
            source.parent.mkdir(parents=True)
            output.mkdir()
            source.write_bytes(b"source")
            scan = scan_result(
                [scan_item(source, root, relative_path="season/episode.mp4")],
                include_subfolders=True,
            )

            plan = build_plan(
                scan,
                plan_settings(
                    scan,
                    preset="quality",
                    output_mode=OUTPUT_FOLDER,
                    output_root=str(output),
                ),
            )

        self.assertEqual(
            plan.jobs[0].output_path,
            str(output / "season" / "episode.av1.mp4"),
        )

    def test_custom_output_name_preserves_output_folder_relative_parent(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp) / "input"
            output = Path(temp) / "output"
            source = root / "season" / "episode.mp4"
            source.parent.mkdir(parents=True)
            output.mkdir()
            source.write_bytes(b"source")
            scan = scan_result(
                [scan_item(source, root, relative_path="season/episode.mp4")],
                include_subfolders=True,
            )

            plan = build_plan(
                scan,
                plan_settings(
                    scan,
                    preset="quality",
                    output_mode=OUTPUT_FOLDER,
                    output_root=str(output),
                    output_names={str(source): "Pilot Final.mp4"},
                ),
            )

        self.assertEqual(
            plan.jobs[0].output_path,
            str(output / "season" / "Pilot Final.mp4"),
        )

    def test_output_folder_rejects_parent_relative_path_escape(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp) / "input"
            output = Path(temp) / "output"
            source = root / "movie.mp4"
            root.mkdir()
            output.mkdir()
            source.write_bytes(b"source")
            scan = scan_result(
                [scan_item(source, root, relative_path="../outside/movie.mp4")],
                include_subfolders=True,
            )

            with self.assertRaises(PlanValidationError):
                build_plan(
                    scan,
                    plan_settings(
                        scan,
                        preset="quality",
                        output_mode=OUTPUT_FOLDER,
                        output_root=str(output),
                    ),
                )

    def test_output_folder_rejects_absolute_relative_path_escape(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp) / "input"
            output = Path(temp) / "output"
            source = root / "movie.mp4"
            root.mkdir()
            output.mkdir()
            source.write_bytes(b"source")
            scan = scan_result(
                [scan_item(source, root, relative_path="/tmp/outside/movie.mp4")],
                include_subfolders=True,
            )

            with self.assertRaises(PlanValidationError):
                build_plan(
                    scan,
                    plan_settings(
                        scan,
                        preset="quality",
                        output_mode=OUTPUT_FOLDER,
                        output_root=str(output),
                    ),
                )

    def test_output_folder_inside_recursive_input_is_blocked(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp) / "input"
            output = root / "encoded"
            source = root / "movie.mp4"
            root.mkdir()
            output.mkdir()
            source.write_bytes(b"source")
            scan = scan_result([scan_item(source, root)], include_subfolders=True)

            with self.assertRaises(PlanValidationError):
                build_plan(
                    scan,
                    PlanSettings(
                        preset="efficient",
                        output_mode=OUTPUT_FOLDER,
                        output_root=str(output),
                    ),
                )

    def test_output_folder_must_exist(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp) / "input"
            output = Path(temp) / "missing-output"
            source = root / "movie.mp4"
            root.mkdir()
            source.write_bytes(b"source")
            scan = scan_result([scan_item(source, root)])

            with self.assertRaisesRegex(PlanValidationError, "does not exist"):
                build_plan(
                    scan,
                    PlanSettings(
                        preset="efficient",
                        output_mode=OUTPUT_FOLDER,
                        output_root=str(output),
                    ),
                )

    def test_custom_output_name_cannot_be_path(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            source.write_bytes(b"source")
            scan = scan_result([scan_item(source, root)])

            with self.assertRaises(PlanValidationError):
                build_plan(
                    scan,
                    plan_settings(
                        scan,
                        preset="efficient",
                        output_mode=OUTPUT_BESIDE,
                        output_names={str(source): "../movie.mp4"},
                    ),
                )

    def test_replace_mode_uses_temp_output_and_requires_review(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "movie.mp4"
            source.write_bytes(b"source")
            scan = scan_result([scan_item(source, root)])

            plan = build_plan(
                scan,
                plan_settings(scan, preset="efficient", output_mode=OUTPUT_REPLACE),
            )

        job = plan.jobs[0]
        self.assertIn(".media-transcode-work", job.output_path)
        self.assertEqual(job.temp_output_path, job.output_path)
        self.assertEqual(job.replacement_target_path, str(source))
        self.assertTrue(job.cleanup_review_required)
        self.assertIn("replaced from History", plan.warnings[0])


def scan_item(
    path: Path,
    root: Path,
    *,
    relative_path: str | None = None,
    action: str = "convert",
    audio_codecs: tuple[str, ...] | None = None,
) -> ScanItem:
    return ScanItem(
        path=str(path),
        root_path=str(root),
        relative_path=relative_path or path.name,
        extension=path.suffix,
        size_bytes=path.stat().st_size,
        codec_name="h264",
        codec_label="H.264",
        width=1920,
        height=1080,
        duration_seconds=10.0,
        bit_rate=8_000_000,
        action=action,
        reason="Needs transcode",
        audio_codecs=audio_codecs,
    )


def scan_result(items: list[ScanItem], *, include_subfolders: bool = False) -> ScanResult:
    return ScanResult(
        input_paths=[items[0].root_path],
        include_subfolders=include_subfolders,
        skip_hevc=True,
        items=items,
    )


def plan_settings(
    scan: ScanResult,
    *,
    preset: str,
    output_mode: str,
    **kwargs,
) -> PlanSettings:
    return PlanSettings(
        preset=preset,
        output_mode=output_mode,
        analysis_recommendations=manual_recommendations(scan),
        **kwargs,
    )


def manual_recommendations(scan: ScanResult) -> dict[str, dict[str, object]]:
    return {
        item.path: {
            "source_path": item.path,
            "status": "recommended",
            "recommended_cq": 40,
            "recommended_encoder": "av1_nvenc",
            "manual_selected": True,
            "reason": "Manual AV1 CQ 40",
        }
        for item in scan.items
        if item.action == "convert"
    }


if __name__ == "__main__":
    unittest.main()
