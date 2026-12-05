from __future__ import annotations

from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from media_transcode_gui.analysis import (
    ANALYSIS_STATUS_ALREADY_TRIED,
    ANALYSIS_STATUS_ERROR,
    ANALYSIS_STATUS_NOT_WORTH,
    ANALYSIS_STATUS_RECOMMENDED,
    AnalysisCandidate,
    SampleEncodeResult,
    SampleWindow,
    SourceScoutWindow,
    adaptive_av1_anchor_for_height,
    analysis_sample_windows,
    analyze_candidate,
    analyze_manual_cq,
    analyze_scan,
    broad_sample_windows,
    build_sample_ffmpeg_command,
    encoder_attempts,
    estimate_output_size_from_samples,
    extract_vmaf_score,
    measure_vmaf,
    not_worth_reason,
    parse_ffprobe_packet_csv,
    parse_signalstats_log,
    resolve_analysis_file_concurrency,
    sample_windows,
    select_source_complexity_windows,
    select_tradeoff_candidate,
    selection_reason,
    source_frame_rate,
    source_sample_bitrate_ratio,
    quote_filter_path,
    useful_curve_gap_cq,
    validate_vmaf_model,
    valid_frame_rate,
    vmaf_threads_for_concurrency,
)
from media_transcode_gui.constants import OUTPUT_BESIDE
from media_transcode_gui.models import PlanSettings, RunJobRecord, RunRecord, ScanItem, ScanResult
from media_transcode_gui.plan import build_plan
from media_transcode_gui.presets import ENCODER_AV1_NVENC


class AnalysisTest(unittest.TestCase):
    def assertInSequence(self, values: list[str], sequence: list[str]) -> None:
        for index in range(len(values) - len(sequence) + 1):
            if values[index : index + len(sequence)] == sequence:
                return
        self.fail(f"{sequence!r} not found in {values!r}")

    def test_sample_windows_use_standard_percent_positions(self) -> None:
        windows = sample_windows(600)

        self.assertEqual(len(windows), 3)
        self.assertEqual([window.start_seconds for window in windows], [180.0, 360.0, 540.0])
        self.assertEqual([window.duration_seconds for window in windows], [8.0, 8.0, 8.0])

    def test_sample_windows_clamp_to_video_end(self) -> None:
        windows = sample_windows(20)

        self.assertEqual(len(windows), 3)
        self.assertEqual([window.start_seconds for window in windows], [6.0, 12.0, 12.0])
        self.assertEqual([window.duration_seconds for window in windows], [8.0, 8.0, 8.0])
        self.assertTrue(
            all(window.start_seconds + window.duration_seconds <= 20 for window in windows)
        )

    def test_broad_sample_windows_are_evenly_spaced_for_size_estimates(self) -> None:
        windows = broad_sample_windows(500, count=4)

        self.assertEqual([window.start_seconds for window in windows], [100.0, 200.0, 300.0, 400.0])
        self.assertEqual([window.duration_seconds for window in windows], [8.0, 8.0, 8.0, 8.0])

    def test_source_complexity_selection_uses_hard_windows_only(self) -> None:
        hard = [
            SourceScoutWindow(100.0, 8.0, combined_score=0.800),
            SourceScoutWindow(104.0, 8.0, combined_score=0.990),
            SourceScoutWindow(200.0, 8.0, combined_score=0.900),
            SourceScoutWindow(300.0, 8.0, combined_score=0.700),
        ]

        selected = select_source_complexity_windows(hard, count=3)

        self.assertEqual(
            [window.start_seconds for window in selected],
            [104.0, 200.0, 300.0],
        )

    def test_source_complexity_selection_skips_overlapping_hard_windows(self) -> None:
        hard = [
            SourceScoutWindow(100.0, 8.0, combined_score=0.99),
            SourceScoutWindow(103.0, 8.0, combined_score=0.98),
            SourceScoutWindow(120.0, 8.0, combined_score=0.50),
        ]

        selected = select_source_complexity_windows(hard, count=2)

        self.assertEqual([window.start_seconds for window in selected], [100.0, 120.0])

    def test_source_complexity_selection_reserves_dark_motion_window(self) -> None:
        scout = [
            SourceScoutWindow(100.0, 8.0, motion_score=0.90, luma_avg=120.0, combined_score=0.99),
            SourceScoutWindow(200.0, 8.0, motion_score=0.80, luma_avg=115.0, combined_score=0.98),
            SourceScoutWindow(300.0, 8.0, motion_score=0.70, luma_avg=110.0, combined_score=0.97),
            SourceScoutWindow(400.0, 8.0, motion_score=0.75, luma_avg=12.0, combined_score=0.20),
            SourceScoutWindow(500.0, 8.0, motion_score=0.70, luma_avg=100.0, combined_score=0.96),
        ]

        selected = select_source_complexity_windows(scout, count=4)

        self.assertEqual([window.start_seconds for window in selected], [100.0, 200.0, 300.0, 400.0])

    def test_source_complexity_selection_skips_static_dark_window(self) -> None:
        scout = [
            SourceScoutWindow(100.0, 8.0, motion_score=0.90, luma_avg=120.0, combined_score=0.99),
            SourceScoutWindow(200.0, 8.0, motion_score=0.80, luma_avg=115.0, combined_score=0.98),
            SourceScoutWindow(300.0, 8.0, motion_score=0.70, luma_avg=110.0, combined_score=0.97),
            SourceScoutWindow(400.0, 8.0, motion_score=0.00, luma_avg=2.0, combined_score=0.20),
            SourceScoutWindow(500.0, 8.0, motion_score=0.70, luma_avg=100.0, combined_score=0.96),
        ]

        selected = select_source_complexity_windows(scout, count=4)

        self.assertEqual([window.start_seconds for window in selected], [100.0, 200.0, 300.0, 500.0])

    def test_source_complexity_selection_falls_back_to_fourth_complexity_window(self) -> None:
        scout = [
            SourceScoutWindow(100.0, 8.0, motion_score=0.0, luma_avg=20.0, combined_score=0.99),
            SourceScoutWindow(200.0, 8.0, motion_score=0.0, luma_avg=25.0, combined_score=0.98),
            SourceScoutWindow(300.0, 8.0, motion_score=0.0, luma_avg=30.0, combined_score=0.97),
            SourceScoutWindow(400.0, 8.0, motion_score=0.0, luma_avg=35.0, combined_score=0.96),
        ]

        selected = select_source_complexity_windows(scout, count=4)

        self.assertEqual([window.start_seconds for window in selected], [100.0, 200.0, 300.0, 400.0])

    def test_source_complexity_selection_keeps_dark_window_non_overlapping(self) -> None:
        scout = [
            SourceScoutWindow(100.0, 8.0, motion_score=0.90, luma_avg=120.0, combined_score=0.99),
            SourceScoutWindow(200.0, 8.0, motion_score=0.80, luma_avg=115.0, combined_score=0.98),
            SourceScoutWindow(300.0, 8.0, motion_score=0.70, luma_avg=110.0, combined_score=0.97),
            SourceScoutWindow(104.0, 8.0, motion_score=0.60, luma_avg=1.0, combined_score=0.20),
            SourceScoutWindow(400.0, 8.0, motion_score=0.60, luma_avg=12.0, combined_score=0.10),
        ]

        selected = select_source_complexity_windows(scout, count=4)

        self.assertEqual([window.start_seconds for window in selected], [100.0, 200.0, 300.0, 400.0])

    def test_parse_signalstats_log_accepts_luma_samples(self) -> None:
        with TemporaryDirectory() as temp:
            path = Path(temp) / "signalstats.log"
            path.write_text(
                "\n".join(
                    [
                        "frame:0    pts:0       pts_time:0",
                        "lavfi.signalstats.YAVG=12.5",
                        "frame:1    pts:1       pts_time:0.083333",
                        "lavfi.signalstats.YAVG=20",
                    ]
                ),
                encoding="utf-8",
            )

            samples = parse_signalstats_log(path)

        self.assertEqual(samples, [(0.0, 12.5), (0.083333, 20.0)])

    def test_parse_signalstats_log_ignores_malformed_lines(self) -> None:
        with TemporaryDirectory() as temp:
            path = Path(temp) / "signalstats.log"
            path.write_text(
                "\n".join(
                    [
                        "frame:0    pts:0       pts_time:nope",
                        "lavfi.signalstats.YAVG=12.5",
                        "frame:1    pts:1       pts_time:0.083333",
                        "lavfi.signalstats.YAVG=bad",
                        "frame:2    pts:2       pts_time:0.166667",
                        "lavfi.signalstats.YAVG=24",
                    ]
                ),
                encoding="utf-8",
            )

            samples = parse_signalstats_log(path)

        self.assertEqual(samples, [(0.166667, 24.0)])

    def test_parse_signalstats_log_returns_empty_for_missing_file(self) -> None:
        self.assertEqual(parse_signalstats_log(Path("/tmp/no-such-signalstats.log")), [])

    def test_real_analysis_uses_scout_windows_without_fixed_timeline_fallback(self) -> None:
        with TemporaryDirectory() as temp:
            item = scan_item(Path(temp) / "movie.mp4", size_bytes=1000)
            scout = [
                SourceScoutWindow(90.0, 8.0, combined_score=0.9),
                SourceScoutWindow(70.0, 8.0, combined_score=0.8),
            ]

            with patch(
                "media_transcode_gui.analysis.source_complexity_scout_windows",
                return_value=scout,
            ):
                windows = analysis_sample_windows(
                    item,
                    analysis_dir=Path(temp),
                    enable_source_scout=True,
                )

        self.assertEqual([window.start_seconds for window in windows], [90.0, 70.0])

    def test_real_analysis_errors_when_source_scout_produces_no_windows(self) -> None:
        with TemporaryDirectory() as temp:
            item = scan_item(Path(temp) / "movie.mp4", size_bytes=1000)

            with patch(
                "media_transcode_gui.analysis.source_complexity_scout_windows",
                return_value=[],
            ):
                with self.assertRaisesRegex(RuntimeError, "Source scout produced no analysis windows"):
                    analysis_sample_windows(
                        item,
                        analysis_dir=Path(temp),
                        enable_source_scout=True,
                    )

    def test_real_analysis_surfaces_source_scout_command_failures(self) -> None:
        with TemporaryDirectory() as temp:
            item = scan_item(Path(temp) / "movie.mp4", size_bytes=1000)

            with patch(
                "media_transcode_gui.analysis.run_analysis_subprocess",
                return_value=CompletedProcess(args=[], returncode=1, stdout="", stderr="bad probe\n"),
            ):
                with self.assertRaisesRegex(RuntimeError, "ffprobe exited 1: bad probe"):
                    analysis_sample_windows(
                        item,
                        analysis_dir=Path(temp),
                        enable_source_scout=True,
                    )

    def test_source_scout_killed_process_reports_interruption(self) -> None:
        from media_transcode_gui.analysis import subprocess_failure_detail

        killed = CompletedProcess(args=[], returncode=-9, stdout="", stderr="")
        self.assertIn("interrupted", subprocess_failure_detail(killed))
        self.assertIn("SIGKILL", subprocess_failure_detail(killed))

        wrapped = CompletedProcess(args=[], returncode=255, stdout="", stderr="")
        self.assertIn("interrupted", subprocess_failure_detail(wrapped))
        self.assertIn("worker restart", subprocess_failure_detail(wrapped))

    def test_analyze_scan_marks_source_scout_failure_as_file_error(self) -> None:
        with TemporaryDirectory() as temp:
            scan = scan_result(Path(temp) / "movie.mp4", size_bytes=1000)

            with patch(
                "media_transcode_gui.analysis.source_complexity_scout_windows",
                side_effect=RuntimeError("Source scout failed: broken scout"),
            ):
                result = analyze_scan(scan, preset="efficient", state_dir=temp)

        recommendation = result.recommendations[0]
        self.assertEqual(recommendation.status, ANALYSIS_STATUS_ERROR)
        self.assertEqual(recommendation.windows, [])
        self.assertIn("broken scout", recommendation.reason)

    def test_adaptive_av1_anchor_is_resolution_aware(self) -> None:
        self.assertEqual(adaptive_av1_anchor_for_height(720), 36)
        self.assertEqual(adaptive_av1_anchor_for_height(1080), 40)
        self.assertEqual(adaptive_av1_anchor_for_height(2160), 40)

    def test_valid_frame_rate_accepts_ffprobe_fraction(self) -> None:
        self.assertTrue(valid_frame_rate("60000/1001"))
        self.assertFalse(valid_frame_rate("0/0"))
        self.assertFalse(valid_frame_rate("not-a-rate"))

    def test_quote_filter_path_escapes_apostrophe_for_lavfi(self) -> None:
        self.assertEqual(
            quote_filter_path(Path("/tmp/O'Reilly.vmaf.json")),
            "/tmp/O\\\\\\'Reilly.vmaf.json",
        )

    def test_source_frame_rate_prefers_clean_nominal_rate_when_equivalent(self) -> None:
        rate = source_frame_rate(
            {
                "avg_frame_rate": "1006048000/16784497",
                "r_frame_rate": "60000/1001",
            }
        )

        self.assertEqual(rate, "60000/1001")

    def test_source_frame_rate_keeps_distinct_average_rate_for_vfr_sources(self) -> None:
        rate = source_frame_rate(
            {
                "avg_frame_rate": "30000/1001",
                "r_frame_rate": "60000/1001",
            }
        )

        self.assertEqual(rate, "30000/1001")

    def test_parse_ffprobe_packet_csv_accepts_asf_wmv_packet_rows(self) -> None:
        self.assertEqual(
            parse_ffprobe_packet_csv("N/A,0.016000,N/A,2176"),
            (0.016, 2176),
        )

    def test_parse_ffprobe_packet_csv_accepts_normal_packet_rows(self) -> None:
        self.assertEqual(parse_ffprobe_packet_csv("10.500000,12345"), (10.5, 12345))

    def test_sample_command_uses_same_nvenc_quality_helpers_as_full_run(self) -> None:
        item = scan_item(Path(temp_path("movie.mp4")), size_bytes=10000)

        with patch("media_transcode_gui.analysis.source_fps_filter", return_value="fps=60000/1001"):
            command = build_sample_ffmpeg_command(
                item,
                window=SampleWindow(10.0, 8.0),
                quality_value=33,
                output_path=Path("/tmp/sample.mkv"),
                encoder=ENCODER_AV1_NVENC,
            )

        self.assertInSequence(
            command,
            ["-vf", "setpts=PTS-STARTPTS,fps=60000/1001"],
        )
        self.assertInSequence(command, ["-c:v", "av1_nvenc"])
        self.assertInSequence(command, ["-preset", "p7"])
        self.assertInSequence(command, ["-cq", "33"])
        self.assertInSequence(command, ["-rc-lookahead", "32"])
        self.assertInSequence(command, ["-spatial-aq", "1"])
        self.assertInSequence(command, ["-temporal-aq", "1"])
        self.assertInSequence(command, ["-aq-strength", "8"])

    def test_candidate_uses_broad_windows_for_size_and_hard_windows_for_vmaf(self) -> None:
        with TemporaryDirectory() as temp:
            item = scan_item(
                Path(temp) / "movie.mp4",
                size_bytes=10000,
                bit_rate=800,
                duration_seconds=100.0,
            )
            broad = [SampleWindow(20.0, 10.0), SampleWindow(60.0, 10.0)]
            hard = [SampleWindow(31.0, 8.0)]
            encoded_starts: list[float] = []

            def fake_encode(item_arg, window, quality_value, output_path, encoder, **_kwargs):
                encoded_starts.append(window.start_seconds)
                output_path.write_bytes(b"x")
                return 100 if "size" in output_path.name else 999

            with (
                patch(
                    "media_transcode_gui.analysis.encode_sample_window",
                    side_effect=fake_encode,
                ),
                patch(
                    "media_transcode_gui.analysis.measure_vmaf",
                    return_value=95.5,
                ) as measure,
            ):
                candidate = analyze_candidate(
                    item,
                    windows=broad,
                    quality_windows=hard,
                    quality_value=40,
                    encoder=ENCODER_AV1_NVENC,
                    analysis_dir=Path(temp),
                    sample_encoder=None,
                    vmaf_window_count=None,
                    force_vmaf=True,
                )

        self.assertEqual(encoded_starts, [20.0, 60.0, 31.0])
        self.assertEqual(candidate.sample_output_size_bytes, 200)
        self.assertEqual(candidate.sample_duration_seconds, 20.0)
        self.assertEqual(candidate.estimated_output_size_bytes, 1000)
        self.assertEqual(candidate.vmaf_score, 95.5)
        self.assertEqual(candidate.vmaf_min_score, 95.5)
        self.assertEqual(measure.call_args.args[1], hard[0])

    def test_estimate_includes_copied_payload_bytes(self) -> None:
        item = scan_item(Path(temp_path("movie.mp4")), size_bytes=1200, bit_rate=80)

        estimated_size, ratio = estimate_output_size_from_samples(
            item,
            sample_output_size_bytes=30,
            sample_duration_seconds=10.0,
        )

        self.assertEqual(estimated_size, 500)
        self.assertIsNone(ratio)

    def test_estimate_inflates_when_sample_windows_are_lighter_than_source(self) -> None:
        item = scan_item(Path(temp_path("movie.mp4")), size_bytes=1000, bit_rate=80)

        estimated_size, ratio = estimate_output_size_from_samples(
            item,
            sample_output_size_bytes=30,
            sample_duration_seconds=10.0,
            source_sample_size_bytes=50,
        )

        self.assertEqual(estimated_size, 600)
        self.assertEqual(ratio, 0.5)

    def test_source_sample_bitrate_ratio_compares_same_windows_to_full_video_bitrate(self) -> None:
        item = scan_item(Path(temp_path("movie.mp4")), size_bytes=1000, bit_rate=80)

        ratio = source_sample_bitrate_ratio(
            item,
            source_sample_size_bytes=50,
            sample_duration_seconds=10.0,
        )

        self.assertEqual(ratio, 0.5)

    def test_adaptive_av1_search_uses_average_score_for_suggested_range(self) -> None:
        with TemporaryDirectory() as temp:
            scan = scan_result(Path(temp) / "example.mp4", size_bytes=10000)

            result = analyze_scan(
                scan,
                preset="efficient",
                state_dir=temp,
                sample_encoder=fake_encoder_for_savings(
                    {
                        cq: max(0.05, 0.10 + ((cq - 36) * 0.04))
                        for cq in range(20, 51)
                    },
                    vmaf_by_cq={
                        cq: 94.0 - ((cq - 36) * 1.25)
                        for cq in range(20, 51)
                    },
                ),
            )

        recommendation = result.recommendations[0]
        self.assertEqual(recommendation.status, ANALYSIS_STATUS_RECOMMENDED)
        self.assertEqual(recommendation.recommended_encoder, ENCODER_AV1_NVENC)
        self.assertEqual(recommendation.recommended_cq, 40)
        self.assertIn("suggested average VMAF range", recommendation.reason)
        self.assertIn(40, [candidate.quality_value for candidate in recommendation.candidates])

    def test_adaptive_av1_search_continues_safer_when_initial_bounds_fail(self) -> None:
        with TemporaryDirectory() as temp:
            scan = scan_result(Path(temp) / "angel-emily.mp4", size_bytes=10000)

            result = analyze_scan(
                scan,
                preset="efficient",
                state_dir=temp,
                sample_encoder=fake_encoder_for_savings(
                    {
                        cq: max(0.05, 0.70 - ((40 - cq) * 0.045))
                        for cq in range(20, 51)
                    },
                    vmaf_by_cq={
                        cq: 88.0 + ((40 - cq) * 0.60)
                        for cq in range(20, 51)
                    },
                ),
            )

        recommendation = result.recommendations[0]
        self.assertEqual(recommendation.status, ANALYSIS_STATUS_RECOMMENDED)
        visible = [candidate.quality_value for candidate in recommendation.candidates]
        self.assertIn(recommendation.recommended_cq, visible)
        self.assertGreaterEqual(len(visible), 3)

    def test_adaptive_av1_search_hides_candidates_that_do_not_save_space(self) -> None:
        with TemporaryDirectory() as temp:
            scan = scan_result(Path(temp) / "already-efficient.mp4", size_bytes=10000)

            result = analyze_scan(
                scan,
                preset="efficient",
                state_dir=temp,
                sample_encoder=fake_encoder_for_savings(
                    {
                        40: 0.00,
                        36: -0.30,
                    },
                    vmaf_by_cq={
                        40: [88.5, 88.0, 87.5],
                        36: [94.0, 93.5, 93.2],
                    },
                ),
            )

        recommendation = result.recommendations[0]
        self.assertEqual(recommendation.status, ANALYSIS_STATUS_NOT_WORTH)
        self.assertEqual(recommendation.recommended_cq, None)
        self.assertEqual(recommendation.candidates, [])
        self.assertIn("not be smaller", recommendation.reason)

    def test_adaptive_av1_search_returns_five_point_quality_curve(self) -> None:
        with TemporaryDirectory() as temp:
            scan = scan_result(Path(temp) / "easy.mp4", size_bytes=10000)
            savings_by_cq = {
                cq: 0.30 + ((cq - 40) * 0.04)
                for cq in range(20, 51)
            }
            vmaf_by_cq = {
                cq: 90.0 - (cq - 40)
                for cq in range(20, 51)
            }

            result = analyze_scan(
                scan,
                preset="efficient",
                state_dir=temp,
                sample_encoder=fake_encoder_for_savings(
                    savings_by_cq,
                    vmaf_by_cq=vmaf_by_cq,
                ),
            )

        recommendation = result.recommendations[0]
        self.assertEqual(recommendation.status, ANALYSIS_STATUS_RECOMMENDED)
        self.assertEqual(recommendation.recommended_cq, 42)
        self.assertEqual(
            [candidate.quality_value for candidate in recommendation.candidates],
            [42, 40, 38, 36],
        )
        self.assertEqual(
            [candidate.vmaf_score for candidate in recommendation.candidates],
            [88.0, 90.0, 92.0, 94.0],
        )

    def test_adaptive_av1_search_does_not_mix_screening_and_full_vmaf_scales(self) -> None:
        with TemporaryDirectory() as temp:
            scan = scan_result(Path(temp) / "screening-mismatch.mp4", size_bytes=10000)

            def encoder(item, window, quality_value, output_path, encoder_name):
                del encoder_name
                savings = 0.40 + ((quality_value - 31) * 0.03)
                full_output_size = item.size_bytes * (1 - savings)
                sample_size = round(
                    (full_output_size / item.duration_seconds) * window.duration_seconds
                )
                output_path.write_bytes(b"x" * max(1, sample_size))
                full_curve_score = 88.0 - ((quality_value - 31) * 0.65)
                # The first two windows are the cheap screening set. They look
                # six points easier than the complete three-window measurement.
                score = (
                    full_curve_score + 6.0
                    if window.start_seconds < 90
                    else full_curve_score - 12.0
                )
                return SampleEncodeResult(
                    output_size_bytes=sample_size,
                    duration_seconds=window.duration_seconds,
                    vmaf_score=score,
                )

            result = analyze_scan(
                scan,
                preset="efficient",
                state_dir=temp,
                sample_encoder=encoder,
            )

        recommendation = result.recommendations[0]
        self.assertEqual(recommendation.status, ANALYSIS_STATUS_RECOMMENDED)
        self.assertEqual(
            [candidate.quality_value for candidate in recommendation.candidates],
            [31, 28, 25, 22],
        )
        self.assertEqual(
            [round(candidate.vmaf_score or 0.0, 2) for candidate in recommendation.candidates],
            [88.0, 89.95, 91.9, 93.85],
        )

    def test_adaptive_av1_search_fills_neighbors_at_a_narrow_viable_edge(self) -> None:
        with TemporaryDirectory() as temp:
            scan = scan_result(Path(temp) / "narrow-overlap.mp4", size_bytes=10000)
            savings_by_cq = {
                cq: min(0.80, 0.32 + ((cq - 30) * 0.055))
                for cq in range(20, 51)
            }
            vmaf_by_cq = {
                cq: 88.68 - ((cq - 30) * 0.82)
                for cq in range(20, 51)
            }

            result = analyze_scan(
                scan,
                preset="efficient",
                state_dir=temp,
                sample_encoder=fake_encoder_for_savings(
                    savings_by_cq,
                    vmaf_by_cq=vmaf_by_cq,
                ),
            )

        recommendation = result.recommendations[0]
        self.assertEqual(recommendation.status, ANALYSIS_STATUS_RECOMMENDED)
        visible_cqs = [
            candidate.quality_value
            for candidate in recommendation.candidates
        ]
        self.assertGreaterEqual(len(visible_cqs), 2)
        self.assertTrue(all(
            left - right >= 2
            for left, right in zip(visible_cqs, visible_cqs[1:])
        ))

    def test_useful_curve_gap_uses_spare_probe_for_a_meaningful_midpoint(self) -> None:
        candidates = [
            candidate_for_selection(24, low_vmaf=91.3, savings=-0.27),
            candidate_for_selection(25, low_vmaf=91.3, savings=-0.15),
            candidate_for_selection(27, low_vmaf=90.4, savings=0.06),
            candidate_for_selection(31, low_vmaf=88.1, savings=0.39),
        ]

        self.assertEqual(useful_curve_gap_cq(candidates), 29)

    def test_adaptive_av1_search_returns_not_worth_when_every_result_is_below_floor(self) -> None:
        with TemporaryDirectory() as temp:
            scan = scan_result(Path(temp) / "too-lossy.mp4", size_bytes=10000)

            result = analyze_scan(
                scan,
                preset="efficient",
                state_dir=temp,
                sample_encoder=fake_encoder_for_savings(
                    {cq: 0.60 for cq in range(20, 51)},
                    vmaf_by_cq={cq: 87.0 for cq in range(20, 51)},
                ),
            )

        recommendation = result.recommendations[0]
        self.assertEqual(recommendation.status, ANALYSIS_STATUS_NOT_WORTH)
        self.assertEqual(recommendation.candidates, [])
        self.assertIsNone(recommendation.recommended_cq)
        self.assertIn("below your 88 floor", recommendation.reason)

    def test_legacy_preset_name_does_not_change_the_single_quality_standard(self) -> None:
        with TemporaryDirectory() as temp:
            scan = scan_result(Path(temp) / "movie.mp4", size_bytes=10000)

            result = analyze_scan(
                scan,
                preset="balanced",
                state_dir=temp,
                sample_encoder=fake_encoder_for_savings(
                    {
                        cq: 0.30 + ((cq - 40) * 0.035)
                        for cq in range(20, 51)
                    },
                    vmaf_by_cq={
                        # Preset compatibility must not create another quality policy.
                        cq: 94.0 - ((cq - 40) * 1.375)
                        for cq in range(20, 51)
                    },
                ),
            )

        recommendation = result.recommendations[0]
        self.assertEqual(recommendation.status, ANALYSIS_STATUS_RECOMMENDED)
        self.assertEqual(recommendation.recommended_cq, 44)
        visible = [candidate.quality_value for candidate in recommendation.candidates]
        self.assertIn(44, visible)

    def test_worst_window_is_advisory_when_average_is_strong(self) -> None:
        candidate = AnalysisCandidate(
            quality_value=42,
            encoder=ENCODER_AV1_NVENC,
            estimated_output_size_bytes=6500,
            estimated_savings_bytes=3500,
            estimated_savings_ratio=0.35,
            sample_output_size_bytes=100,
            sample_duration_seconds=24.0,
            vmaf_score=93.0,
            vmaf_min_score=89.0,
            sample_vmaf_scores=[94.0, 93.0, 89.0],
        )

        self.assertEqual(select_tradeoff_candidate([candidate], "efficient"), candidate)

    def test_missing_vmaf_is_not_recommended(self) -> None:
        with TemporaryDirectory() as temp:
            scan = scan_result(Path(temp) / "movie.mp4", size_bytes=10000)

            result = analyze_scan(
                scan,
                preset="efficient",
                state_dir=temp,
                sample_encoder=fake_encoder_for_savings({40: 0.30, 44: 0.45}),
            )

        recommendation = result.recommendations[0]
        self.assertEqual(recommendation.status, ANALYSIS_STATUS_NOT_WORTH)
        self.assertEqual(recommendation.recommended_cq, None)
        self.assertIn("VMAF", recommendation.reason)

    def test_low_savings_remains_a_valid_recommendation(self) -> None:
        with TemporaryDirectory() as temp:
            item = scan_item(Path(temp) / "movie.mp4", size_bytes=1000, bit_rate=80)
            scan = ScanResult(
                input_paths=[str(Path(temp))],
                include_subfolders=False,
                skip_hevc=True,
                items=[item],
            )

            result = analyze_scan(
                scan,
                preset="efficient",
                state_dir=temp,
                sample_encoder=fake_encoder_for_savings(
                    {cq: 0.10 for cq in range(20, 51)},
                    vmaf_by_cq={cq: 88.5 for cq in range(20, 51)},
                ),
            )

        recommendation = result.recommendations[0]
        self.assertEqual(recommendation.status, ANALYSIS_STATUS_RECOMMENDED)
        self.assertIsNotNone(recommendation.recommended_cq)

    def test_manual_analysis_hides_a_result_larger_than_the_source(self) -> None:
        with TemporaryDirectory() as temp:
            item = scan_item(Path(temp) / "movie.mp4", size_bytes=1000, bit_rate=80)

            recommendation = analyze_manual_cq(
                item,
                preset="efficient",
                quality_value=36,
                state_dir=temp,
                sample_encoder=fake_encoder_for_savings(
                    {36: -0.10},
                    vmaf_by_cq={36: 99.0},
                ),
            )

        self.assertEqual(recommendation.status, ANALYSIS_STATUS_NOT_WORTH)
        self.assertEqual(recommendation.candidates, [])
        self.assertIsNone(recommendation.recommended_cq)
        self.assertIn("not be smaller", recommendation.reason)

    def test_manual_analysis_rejects_a_result_below_the_average_quality_floor(self) -> None:
        with TemporaryDirectory() as temp:
            item = scan_item(Path(temp) / "movie.mp4", size_bytes=1000, bit_rate=80)

            recommendation = analyze_manual_cq(
                item,
                preset="efficient",
                quality_value=40,
                state_dir=temp,
                sample_encoder=fake_encoder_for_savings(
                    {40: 0.60},
                    vmaf_by_cq={40: 87.9},
                ),
            )

        self.assertEqual(recommendation.status, ANALYSIS_STATUS_NOT_WORTH)
        self.assertEqual(recommendation.candidates, [])
        self.assertIsNone(recommendation.recommended_cq)
        self.assertIn("below your 88 floor", recommendation.reason)

    def test_light_source_windows_block_unsafe_recommendation(self) -> None:
        with TemporaryDirectory() as temp:
            item = scan_item(Path(temp) / "movie.mp4", size_bytes=1000, bit_rate=80)
            scan = ScanResult(
                input_paths=[str(Path(temp))],
                include_subfolders=False,
                skip_hevc=True,
                items=[item],
            )

            result = analyze_scan(
                scan,
                preset="efficient",
                state_dir=temp,
                sample_encoder=fake_encoder_for_savings(
                    {cq: 0.50 for cq in range(20, 51)},
                    vmaf_by_cq={cq: 88.5 for cq in range(20, 51)},
                    source_sample_bytes=50,
                ),
            )

        recommendation = result.recommendations[0]
        self.assertEqual(recommendation.status, ANALYSIS_STATUS_NOT_WORTH)
        self.assertEqual(recommendation.recommended_cq, None)
        self.assertIn("lighter than the full source", recommendation.reason)

    def test_tradeoff_selection_rejects_light_sample_candidates(self) -> None:
        candidate = AnalysisCandidate(
            quality_value=40,
            encoder=ENCODER_AV1_NVENC,
            estimated_output_size_bytes=6500,
            estimated_savings_bytes=3500,
            estimated_savings_ratio=0.35,
            sample_output_size_bytes=100,
            sample_duration_seconds=24.0,
            vmaf_score=98.0,
            vmaf_min_score=98.0,
            source_sample_bitrate_ratio=0.89,
        )

        self.assertIsNone(select_tradeoff_candidate([candidate], "efficient"))

    def test_tradeoff_selection_prefers_highest_cq_in_target_band(self) -> None:
        selected = select_tradeoff_candidate(
            [
                candidate_for_selection(28, low_vmaf=95.5, savings=0.20),
                candidate_for_selection(32, low_vmaf=93.5, savings=0.35),
                candidate_for_selection(36, low_vmaf=91.0, savings=0.45),
                candidate_for_selection(40, low_vmaf=89.0, savings=0.55),
            ],
            "efficient",
        )

        self.assertIsNotNone(selected)
        self.assertEqual(selected.quality_value, 40)

    def test_tradeoff_selection_uses_most_aggressive_result_above_target(self) -> None:
        selected = select_tradeoff_candidate(
            [
                candidate_for_selection(36, low_vmaf=91.5, savings=0.30),
                candidate_for_selection(40, low_vmaf=90.5, savings=0.42),
            ],
            "efficient",
        )

        self.assertIsNotNone(selected)
        self.assertEqual(selected.quality_value, 40)

    def test_tradeoff_selection_accepts_the_average_quality_floor(self) -> None:
        selected = select_tradeoff_candidate(
            [
                candidate_for_selection(36, low_vmaf=88.0, savings=0.25),
                candidate_for_selection(40, low_vmaf=89.0, savings=0.35),
            ],
            "efficient",
        )

        self.assertIsNotNone(selected)
        self.assertEqual(selected.quality_value, 40)

    def test_tradeoff_selection_weights_average_before_worst_window(self) -> None:
        stronger_average = candidate_for_selection(
            36,
            low_vmaf=96.4,
            worst_vmaf=90.5,
            savings=0.35,
        )
        stronger_worst_window = candidate_for_selection(
            36,
            low_vmaf=94.5,
            worst_vmaf=91.5,
            savings=0.35,
        )

        selected = select_tradeoff_candidate(
            [stronger_worst_window, stronger_average],
            "efficient",
        )

        self.assertEqual(selected, stronger_average)

    def test_viable_candidates_hide_below_floor_and_larger_outputs(self) -> None:
        from media_transcode_gui.analysis import viable_transcode_candidates

        visible = viable_transcode_candidates(
            [
                candidate_for_selection(40, low_vmaf=82.0, savings=0.80),
                candidate_for_selection(36, low_vmaf=88.0, savings=0.70),
                candidate_for_selection(32, low_vmaf=93.5, savings=0.60),
                candidate_for_selection(28, low_vmaf=99.0, savings=-0.10),
                candidate_for_selection(26, low_vmaf=99.0, savings=0.0),
            ],
        )
        self.assertEqual([c.quality_value for c in visible], [36, 32])

    def test_below_floor_quality_is_not_selectable(self) -> None:
        candidates = [
            AnalysisCandidate(
                quality_value=40,
                encoder=ENCODER_AV1_NVENC,
                estimated_output_size_bytes=6500,
                estimated_savings_bytes=3500,
                estimated_savings_ratio=0.35,
                sample_output_size_bytes=100,
                sample_duration_seconds=24.0,
                vmaf_score=84.0,
                vmaf_min_score=80.0,
            ),
        ]
        selected = select_tradeoff_candidate(candidates, "balanced")
        self.assertIsNone(selected)
        self.assertIn("below your 88 floor", not_worth_reason(candidates, "balanced"))

    def test_plan_uses_actionable_av1_cq_and_allows_already_tried_items(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            keep = root / "keep.mp4"
            skip = root / "skip.mp4"
            tried = root / "tried.mp4"
            scan = ScanResult(
                input_paths=[str(root)],
                include_subfolders=False,
                skip_hevc=True,
                items=[
                    scan_item(keep, size_bytes=1000),
                    scan_item(skip, size_bytes=1000),
                    scan_item(tried, size_bytes=1000),
                ],
            )

            plan = build_plan(
                scan,
                PlanSettings(
                    preset="balanced",
                    output_mode=OUTPUT_BESIDE,
                    analysis_recommendations={
                        str(keep): {
                            "status": "recommended",
                            "recommended_cq": 40,
                            "recommended_encoder": ENCODER_AV1_NVENC,
                            "estimated_output_size_bytes": 740,
                            "estimated_savings_ratio": 0.26,
                            "reason": "Recommended AV1 CQ 40",
                        },
                        str(skip): {
                            "status": "not_worth",
                            "reason": "No CQ met both quality and savings targets",
                        },
                        str(tried): {
                            "status": "already_tried",
                            "recommended_cq": 40,
                            "recommended_encoder": ENCODER_AV1_NVENC,
                            "reason": "AV1 CQ 40 was already tried for this source",
                        },
                    },
                ),
            )

        self.assertEqual(len(plan.jobs), 2)
        self.assertEqual(plan.jobs[0].source_path, str(keep))
        self.assertEqual(plan.jobs[0].quality_value, 40)
        self.assertEqual(plan.jobs[0].encoder, ENCODER_AV1_NVENC)
        self.assertEqual(plan.jobs[0].analysis_status, "recommended")
        self.assertEqual(plan.jobs[0].estimated_output_size_bytes, 740)
        self.assertEqual(plan.jobs[0].estimated_savings_ratio, 0.26)
        self.assertTrue(plan.jobs[0].output_path.endswith("keep.av1.mp4"))
        self.assertEqual(plan.jobs[1].source_path, str(tried))
        self.assertEqual(plan.jobs[1].quality_value, 40)
        self.assertEqual(plan.jobs[1].encoder, ENCODER_AV1_NVENC)
        self.assertEqual(plan.jobs[1].analysis_status, "already_tried")
        self.assertTrue(plan.jobs[1].output_path.endswith("tried.av1.mp4"))
        self.assertEqual(len(plan.skipped), 1)
        self.assertEqual(plan.skipped[0]["path"], str(skip))

    def test_plan_honors_selected_cq_even_below_vmaf_floor(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            path = root / "movie.mp4"
            scan = ScanResult(
                input_paths=[str(root)],
                include_subfolders=False,
                skip_hevc=True,
                items=[scan_item(path, size_bytes=1000)],
            )

            plan = build_plan(
                scan,
                PlanSettings(
                    preset="efficient",
                    output_mode=OUTPUT_BESIDE,
                    analysis_recommendations={
                        str(path): {
                            "status": "recommended",
                            "recommended_cq": 44,
                            "recommended_encoder": ENCODER_AV1_NVENC,
                            "estimated_output_size_bytes": 580,
                            "estimated_savings_ratio": 0.42,
                            "manual_selected": True,
                        },
                    },
                ),
            )

        self.assertEqual(len(plan.jobs), 1)
        self.assertEqual(plan.jobs[0].quality_value, 44)
        self.assertEqual(plan.jobs[0].encoder, ENCODER_AV1_NVENC)

    def test_marks_exact_quality_value_from_history_as_already_tried(self) -> None:
        with TemporaryDirectory() as temp:
            path = Path(temp) / "movie.mp4"
            scan = scan_result(path, size_bytes=10000)

            result = analyze_scan(
                scan,
                preset="efficient",
                state_dir=temp,
                history_runs=[history_run(str(path), preset="efficient", quality_value=44)],
                sample_encoder=fake_encoder_for_savings(
                    {
                        cq: 0.30 + ((cq - 40) * 0.035)
                        for cq in range(20, 51)
                    },
                    vmaf_by_cq={
                        # CQ 44 is the smallest tested result near the new range.
                        cq: 94.0 - ((cq - 40) * 1.375)
                        for cq in range(20, 51)
                    },
                ),
            )

        recommendation = result.recommendations[0]
        self.assertEqual(recommendation.status, ANALYSIS_STATUS_ALREADY_TRIED)
        self.assertEqual(recommendation.recommended_cq, 44)
        self.assertEqual(recommendation.recommended_encoder, ENCODER_AV1_NVENC)
        self.assertEqual(recommendation.matched_history["output_path"], "/media/movie.av1.mp4")

    def test_does_not_hide_non_selected_history_attempt(self) -> None:
        with TemporaryDirectory() as temp:
            path = Path(temp) / "movie.mp4"
            scan = scan_result(path, size_bytes=10000)

            result = analyze_scan(
                scan,
                preset="efficient",
                state_dir=temp,
                history_runs=[history_run(str(path), preset="efficient", quality_value=38)],
                sample_encoder=fake_encoder_for_savings(
                    {
                        cq: 0.30 + ((cq - 40) * 0.035)
                        for cq in range(20, 51)
                    },
                    vmaf_by_cq={
                        cq: 94.0 - ((cq - 40) * 1.375)
                        for cq in range(20, 51)
                    },
                ),
            )

        recommendation = result.recommendations[0]
        self.assertEqual(recommendation.status, ANALYSIS_STATUS_RECOMMENDED)
        self.assertEqual(recommendation.recommended_cq, 44)

    def test_failed_history_attempt_does_not_mark_already_tried(self) -> None:
        with TemporaryDirectory() as temp:
            path = Path(temp) / "movie.mp4"
            scan = scan_result(path, size_bytes=10000)
            previous = history_run(str(path), preset="efficient", quality_value=40)
            previous.status = "failed"
            previous.jobs[0].status = "failed"
            previous.jobs[0].output_path = "/media/other/movie.av1.mp4"

            result = analyze_scan(
                scan,
                preset="efficient",
                state_dir=temp,
                history_runs=[previous],
                sample_encoder=fake_encoder_for_savings(
                    {
                        cq: 0.30 + ((cq - 40) * 0.035)
                        for cq in range(20, 51)
                    },
                    vmaf_by_cq={
                        cq: 94.0 - ((cq - 40) * 1.375)
                        for cq in range(20, 51)
                    },
                ),
            )

        recommendation = result.recommendations[0]
        self.assertEqual(recommendation.status, ANALYSIS_STATUS_RECOMMENDED)
        self.assertEqual(recommendation.recommended_cq, 44)

    def test_analysis_concurrency_helpers_split_vmaf_threads(self) -> None:
        self.assertEqual(resolve_analysis_file_concurrency(0), 1)
        self.assertEqual(resolve_analysis_file_concurrency(99), 4)
        self.assertEqual(resolve_analysis_file_concurrency(2), 2)
        self.assertEqual(vmaf_threads_for_concurrency(1), os_cpu_count_or(4))
        self.assertEqual(vmaf_threads_for_concurrency(2), max(1, os_cpu_count_or(4) // 2))

    def test_analyze_scan_records_phase_timings(self) -> None:
        with TemporaryDirectory() as temp:
            scan = scan_result(Path(temp) / "movie.mp4", size_bytes=10000)
            result = analyze_scan(
                scan,
                preset="efficient",
                state_dir=temp,
                file_concurrency=1,
                sample_encoder=fake_encoder_for_savings(
                    {40: 0.26, 44: 0.44},
                    vmaf_by_cq={40: [94.0, 93.5, 93.2], 44: [89.0, 88.5, 88.0]},
                ),
            )

        timings = result.recommendations[0].phase_timings
        self.assertIsNotNone(timings)
        self.assertIn("scout_seconds", timings)
        self.assertIn("encode_seconds", timings)
        self.assertIn("vmaf_seconds", timings)
        self.assertIn("total_seconds", timings)
        self.assertGreaterEqual(timings["total_seconds"], 0.0)

    def test_concurrent_analyze_scan_matches_sequential_recommendations(self) -> None:
        encoder = fake_encoder_for_savings(
            {cq: 0.30 for cq in range(20, 51)},
            vmaf_by_cq={
                cq: 94.0 - (cq - 36)
                for cq in range(20, 51)
            },
        )
        with TemporaryDirectory() as temp:
            root = Path(temp)
            items = [
                scan_item(root / "one.mp4", size_bytes=10000),
                scan_item(root / "two.mp4", size_bytes=12000),
                scan_item(root / "three.mp4", size_bytes=9000),
            ]
            scan = ScanResult(
                input_paths=[str(root)],
                include_subfolders=False,
                skip_hevc=True,
                items=items,
            )
            sequential = analyze_scan(
                scan,
                preset="efficient",
                state_dir=root / "seq",
                file_concurrency=1,
                sample_encoder=encoder,
            )
            concurrent = analyze_scan(
                scan,
                preset="efficient",
                state_dir=root / "par",
                file_concurrency=2,
                sample_encoder=encoder,
            )

        seq_by_path = {item.source_path: item for item in sequential.recommendations}
        con_by_path = {item.source_path: item for item in concurrent.recommendations}
        self.assertEqual(set(seq_by_path), set(con_by_path))
        for path, seq_item in seq_by_path.items():
            con_item = con_by_path[path]
            self.assertEqual(con_item.status, seq_item.status)
            self.assertEqual(con_item.recommended_cq, seq_item.recommended_cq)
            self.assertEqual(con_item.recommended_encoder, seq_item.recommended_encoder)
            self.assertIsNotNone(con_item.phase_timings)

    def test_extracts_vmaf_score_uses_frame_p5_when_frames_exist(self) -> None:
        score = extract_vmaf_score(
            {
                "pooled_metrics": {
                    "vmaf": {
                        "mean": 94.25,
                    },
                },
                "frames": [
                    {"metrics": {"vmaf": value}}
                    for value in range(100, 0, -1)
                ],
            }
        )

        self.assertEqual(score, 5.0)

    def test_extracts_vmaf_score_falls_back_to_pooled_mean_without_frames(self) -> None:
        score = extract_vmaf_score(
            {
                "pooled_metrics": {
                    "vmaf": {
                        "mean": 94.25,
                    },
                },
            }
        )

        self.assertEqual(score, 94.25)

    def test_extracts_vmaf_score_accepts_single_frame(self) -> None:
        score = extract_vmaf_score(
            {
                "frames": [
                    {"metrics": {"vmaf": 91.5}},
                ],
            }
        )

        self.assertEqual(score, 91.5)

    def test_measure_vmaf_uses_neg_model_for_hd_sources(self) -> None:
        command_holder = {}
        item = scan_item(Path(temp_path("movie.mp4")), size_bytes=10000, height=1080)
        output_path = Path(temp_path("movie.av1.mkv"))

        def fake_run(command, **_kwargs):
            command_holder["command"] = command
            output_path.with_suffix(".vmaf.json").write_text(
                json_payload_with_vmaf_score(95.0),
                encoding="utf-8",
            )
            return CompletedProcess(command, 0, "", "")

        with (
            patch("media_transcode_gui.analysis.validate_vmaf_model"),
            patch("media_transcode_gui.analysis.source_fps_filter", return_value=""),
            patch("media_transcode_gui.analysis.run_analysis_subprocess", side_effect=fake_run),
        ):
            score = measure_vmaf(item, SampleWindow(0.0, 8.0), output_path)

        self.assertEqual(score, 95.0)
        filter_arg = command_holder["command"][command_holder["command"].index("-lavfi") + 1]
        self.assertIn("model=version=vmaf_v0.6.1neg", filter_arg)
        self.assertIn("n_threads=", filter_arg)

    def test_measure_vmaf_uses_4k_neg_model_for_uhd_sources(self) -> None:
        command_holder = {}
        item = scan_item(Path(temp_path("movie.mp4")), size_bytes=10000, height=2160)
        output_path = Path(temp_path("movie.av1.mkv"))

        def fake_run(command, **_kwargs):
            command_holder["command"] = command
            output_path.with_suffix(".vmaf.json").write_text(
                json_payload_with_vmaf_score(95.0),
                encoding="utf-8",
            )
            return CompletedProcess(command, 0, "", "")

        with (
            patch("media_transcode_gui.analysis.validate_vmaf_model"),
            patch("media_transcode_gui.analysis.source_fps_filter", return_value=""),
            patch("media_transcode_gui.analysis.run_analysis_subprocess", side_effect=fake_run),
        ):
            measure_vmaf(item, SampleWindow(0.0, 8.0), output_path)

        filter_arg = command_holder["command"][command_holder["command"].index("-lavfi") + 1]
        self.assertIn("model=version=vmaf_4k_v0.6.1neg", filter_arg)

    def test_validate_vmaf_model_raises_loudly_for_missing_model(self) -> None:
        validate_vmaf_model.cache_clear()
        with (
            patch(
                "media_transcode_gui.analysis.subprocess.run",
                return_value=CompletedProcess(args=[], returncode=1, stdout="", stderr="unknown model\n"),
            ),
            self.assertRaisesRegex(RuntimeError, "VMAF model missing-test-model is not available"),
        ):
            validate_vmaf_model("ffmpeg", "missing-test-model")
        validate_vmaf_model.cache_clear()

    def test_explicit_encoder_analysis_does_not_add_fallback_attempt(self) -> None:
        self.assertEqual(encoder_attempts("av1_nvenc"), ["av1_nvenc"])
        self.assertEqual(encoder_attempts("hevc_nvenc"), ["hevc_nvenc"])


def fake_encoder_for_savings(
    savings_by_cq: dict[int, float],
    *,
    vmaf_by_cq: dict[int, float | list[float]] | None = None,
    source_sample_bytes: int | None = None,
):
    calls_by_cq: dict[int, int] = {}

    def encode(item, window, quality_value, output_path, encoder):
        savings = savings_by_cq.get(quality_value, 0.0)
        full_output_size = item.size_bytes * (1 - savings)
        output_bytes_per_second = full_output_size / item.duration_seconds
        sample_size = round(output_bytes_per_second * window.duration_seconds)
        output_path.write_bytes(b"x" * max(1, sample_size))
        score_payload = (vmaf_by_cq or {}).get(quality_value)
        if isinstance(score_payload, list):
            index = calls_by_cq.get(quality_value, 0)
            vmaf_score = score_payload[min(index, len(score_payload) - 1)]
            calls_by_cq[quality_value] = index + 1
        else:
            vmaf_score = score_payload
        return SampleEncodeResult(
            output_size_bytes=sample_size,
            duration_seconds=window.duration_seconds,
            vmaf_score=vmaf_score,
            source_sample_size_bytes=source_sample_bytes,
        )

    return encode

def candidate_for_selection(
    quality_value: int,
    *,
    low_vmaf: float,
    savings: float,
    worst_vmaf: float | None = None,
) -> AnalysisCandidate:
    worst = low_vmaf if worst_vmaf is None else worst_vmaf
    return AnalysisCandidate(
        quality_value=quality_value,
        encoder=ENCODER_AV1_NVENC,
        estimated_output_size_bytes=round(10000 * (1 - savings)),
        estimated_savings_bytes=round(10000 * savings),
        estimated_savings_ratio=savings,
        sample_output_size_bytes=100,
        sample_duration_seconds=24.0,
        vmaf_score=low_vmaf,
        vmaf_min_score=worst,
        sample_vmaf_scores=[low_vmaf, worst],
    )


def json_payload_with_vmaf_score(score: float) -> str:
    return (
        '{"frames":[{"metrics":{"vmaf":'
        + str(score)
        + '}}],"pooled_metrics":{"vmaf":{"mean":'
        + str(score)
        + "}}}"
    )


def os_cpu_count_or(default: int) -> int:
    import os

    return os.cpu_count() or default


def temp_path(name: str) -> str:
    return str(Path("/tmp") / f"media-transcode-gui-test-{name}")


def scan_result(path: Path, *, size_bytes: int) -> ScanResult:
    return ScanResult(
        input_paths=[str(path.parent)],
        include_subfolders=False,
        skip_hevc=True,
        items=[scan_item(path, size_bytes=size_bytes)],
    )


def scan_item(
    path: Path,
    *,
    size_bytes: int,
    bit_rate: int | None = 8_000_000,
    duration_seconds: float | None = 100.0,
    height: int | None = 1080,
) -> ScanItem:
    path.write_bytes(b"x" * size_bytes)
    return ScanItem(
        path=str(path),
        root_path=str(path.parent),
        relative_path=path.name,
        extension=path.suffix,
        size_bytes=size_bytes,
        codec_name="h264",
        codec_label="H.264",
        width=1920,
        height=height,
        duration_seconds=duration_seconds,
        bit_rate=bit_rate,
        action="convert",
        reason="Needs transcode",
    )


def history_run(source_path: str, *, preset: str, quality_value: int | None) -> RunRecord:
    return RunRecord(
        id="run-old",
        created_at="2026-01-01T00:00:00+00:00",
        status="success",
        plan_summary={"jobs": 1},
        settings=PlanSettings(preset=preset, output_mode=OUTPUT_BESIDE).to_dict(),
        skipped=[],
        jobs=[
            RunJobRecord(
                job_id="job-0001",
                source_path=source_path,
                output_path="/media/movie.av1.mp4",
                status="success",
                cleanup_state="review_pending",
                original_size_bytes=10000,
                quality_value=quality_value,
                encoder=ENCODER_AV1_NVENC,
                output_size_bytes=7000,
                savings_ratio=0.30,
            )
        ],
    )


if __name__ == "__main__":
    unittest.main()
