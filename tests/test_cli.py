from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch
import unittest

from media_transcode_gui import cli


class StopAfterScan(RuntimeError):
    pass


class CliAnalysisIsolationTest(unittest.TestCase):
    def test_cli_analysis_scans_without_replacing_gui_inventory(self) -> None:
        posted: list[tuple[str, dict[str, object]]] = []

        def fake_get(_base: str, path: str, **_kwargs):
            if path == "/analysis/worker/status":
                return {"alive": True}
            if path == "/analysis/status":
                return {"running": False}
            raise AssertionError(path)

        def fake_post(_base: str, path: str, payload: dict[str, object], **_kwargs):
            posted.append((path, payload))
            return {"items": [{"path": "/tmp/movie.mp4"}]}

        args = SimpleNamespace(
            api_base="http://127.0.0.1:8765",
            paths=["/tmp/movie.mp4"],
            scan_json=None,
            include_subfolders=False,
            keep_hevc=False,
            keep_av1=False,
            preset="efficient",
            encoder="av1_nvenc",
            wait=False,
            wait_timeout=45,
        )
        with (
            patch.object(cli, "_api_get", side_effect=fake_get),
            patch.object(cli, "_api_post", side_effect=fake_post),
            patch.object(cli, "_api_stream_post", side_effect=StopAfterScan),
        ):
            with self.assertRaises(StopAfterScan):
                cli._analyze_command(args)

        self.assertEqual(posted[0][0], "/scan")
        self.assertIs(posted[0][1].get("preview"), True)


if __name__ == "__main__":
    unittest.main()
