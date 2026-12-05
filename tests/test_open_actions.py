from __future__ import annotations

from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from media_transcode_gui.open_actions import (
    KnownPathRegistry,
    OpenActionError,
    _default_launcher,
    _require_visible_video_window,
    open_known_path,
)


class OpenActionsTest(unittest.TestCase):
    def test_unknown_path_is_refused(self) -> None:
        with TemporaryDirectory() as temp:
            path = Path(temp) / "movie.mp4"
            path.write_bytes(b"movie")
            registry = KnownPathRegistry()

            with self.assertRaises(OpenActionError):
                open_known_path(
                    action="open_file",
                    path=path,
                    registry=registry,
                    launcher=lambda command: None,
                )

    def test_known_file_opens_without_shell_text(self) -> None:
        launched: list[list[str]] = []
        with TemporaryDirectory() as temp:
            path = Path(temp) / "movie.mp4"
            path.write_bytes(b"movie")
            registry = KnownPathRegistry()
            registry.add(path)

            result = open_known_path(
                action="open_file",
                path=path,
                registry=registry,
                launcher=lambda command: launched.append(command),
            )

        from media_transcode_gui.open_actions import normalize_known_path

        expected = str(normalize_known_path(path))
        self.assertEqual(result["target"], expected)
        self.assertEqual(
            launched,
            [
                [
                    "mpv",
                    "--player-operation-mode=pseudo-gui",
                    "--force-window=immediate",
                    "--",
                    expected,
                ]
            ],
        )

    def test_known_non_video_file_keeps_desktop_association(self) -> None:
        launched: list[list[str]] = []
        with TemporaryDirectory() as temp:
            path = Path(temp) / "run.log"
            path.write_text("done", encoding="utf-8")
            registry = KnownPathRegistry()
            registry.add(path)

            open_known_path(
                action="open_file",
                path=path,
                registry=registry,
                launcher=lambda command: launched.append(command),
            )

        self.assertEqual(launched, [["xdg-open", str(path)]])

    def test_default_video_launcher_requires_and_activates_visible_window(self) -> None:
        process = Mock(pid=4242)
        with (
            patch("media_transcode_gui.open_actions.subprocess.Popen", return_value=process),
            patch(
                "media_transcode_gui.open_actions._require_visible_video_window",
                return_value="99",
            ) as require_window,
            patch("media_transcode_gui.open_actions.threading.Thread") as thread,
            patch(
                "media_transcode_gui.open_actions.subprocess.run",
                return_value=CompletedProcess([], 0, "", ""),
            ) as run,
        ):
            result = _default_launcher(["mpv", "--", "/tmp/movie.mp4"])

        self.assertIs(result, process)
        require_window.assert_called_once_with(process)
        thread.return_value.start.assert_called_once_with()
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], ["xdotool", "windowactivate", "99"])

    def test_missing_video_window_stops_player_and_raises(self) -> None:
        process = Mock(pid=4242)
        process.poll.return_value = None
        with (
            patch("media_transcode_gui.open_actions._video_window_ids", return_value=[]),
            patch("media_transcode_gui.open_actions.time.monotonic", side_effect=[0.0, 6.0]),
            patch("media_transcode_gui.open_actions._terminate_process") as terminate,
        ):
            with self.assertRaisesRegex(OpenActionError, "failed to open a visible window"):
                _require_visible_video_window(process, timeout=5)

        terminate.assert_called_once_with(process)


if __name__ == "__main__":
    unittest.main()
