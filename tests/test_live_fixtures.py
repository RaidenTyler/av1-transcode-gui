from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from media_transcode_gui.constants import OUTPUT_BESIDE
from media_transcode_gui.models import PlanSettings
from media_transcode_gui.plan import build_plan
from media_transcode_gui.run import run_plan_sync
from media_transcode_gui.scan import scan_paths


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg/ffprobe required")
class LiveFixtureTest(unittest.TestCase):
    def test_live_scan_classifies_generated_h264_hevc_and_broken_file(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            h264 = root / "h264.mp4"
            hevc = root / "hevc.mp4"
            broken = root / "broken.mp4"
            make_video(h264, "libx264")
            make_video(hevc, "libx265")
            broken.write_bytes(b"not a real mp4")

            result = scan_paths([root])

        by_name = {Path(item.path).name: item for item in result.items}
        self.assertEqual(by_name["h264.mp4"].action, "convert")
        self.assertEqual(by_name["hevc.mp4"].action, "skip")
        self.assertEqual(by_name["broken.mp4"].action, "error")

    def test_live_run_transcodes_generated_h264_to_av1_with_default_plan_encoder(self) -> None:
        if not can_encode_av1_nvenc():
            self.skipTest("usable av1_nvenc encoder required")
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "h264.mp4"
            make_video(source, "libx264")
            scan = scan_paths([source])
            plan = build_plan(scan, PlanSettings("efficient", OUTPUT_BESIDE))

            run = run_plan_sync(
                plan,
                state_dir=root / "state",
                encoder="av1_nvenc",
            )

        self.assertEqual(run.status, "success")
        self.assertEqual(run.jobs[0].status, "success")
        self.assertEqual(run.jobs[0].validation_status, "valid")


def make_video(path: Path, encoder: str) -> None:
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=64x64:rate=5",
            "-t",
            "1",
            "-c:v",
            encoder,
            "-pix_fmt",
            "yuv420p",
            str(path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )


def can_encode_av1_nvenc() -> bool:
    completed = subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=64x64:rate=5",
            "-t",
            "0.2",
            "-c:v",
            "av1_nvenc",
            "-f",
            "null",
            "-",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    return completed.returncode == 0


if __name__ == "__main__":
    unittest.main()
