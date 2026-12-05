from __future__ import annotations

from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch

from media_transcode_gui.dialogs import (
    _dialog_backend,
    _spawn_window_raise,
    directory_for_selection,
    pick_files,
    pick_folder,
)


class DialogTest(unittest.TestCase):
    def test_cancelled_kdialog_file_picker_does_not_open_zenity(self) -> None:
        with (
            patch("media_transcode_gui.dialogs.shutil.which", return_value="/usr/bin/kdialog"),
            patch(
                "media_transcode_gui.dialogs.subprocess.run",
                return_value=CompletedProcess(["kdialog"], 1, "", ""),
            ) as run,
        ):
            self.assertEqual(pick_files(), [])

        run.assert_called_once()

    def test_cancelled_kdialog_folder_picker_does_not_open_zenity(self) -> None:
        with (
            patch("media_transcode_gui.dialogs.shutil.which", return_value="/usr/bin/kdialog"),
            patch(
                "media_transcode_gui.dialogs.subprocess.run",
                return_value=CompletedProcess(["kdialog"], 1, "", ""),
            ) as run,
        ):
            self.assertEqual(pick_folder(), [])

        run.assert_called_once()

    def test_defaults_to_kdialog_on_kde_when_available(self) -> None:
        env = {"XDG_CURRENT_DESKTOP": "KDE"}
        with (
            patch.dict("os.environ", env, clear=False),
            patch(
                "media_transcode_gui.dialogs.shutil.which",
                side_effect=lambda name: f"/usr/bin/{name}",
            ),
        ):
            self.assertEqual(_dialog_backend(), "kdialog")

    def test_missing_kdialog_override_falls_back_to_zenity(self) -> None:
        env = {"MEDIA_TRANSCODE_FILE_PICKER": "kdialog"}
        with (
            patch.dict("os.environ", env, clear=False),
            patch(
                "media_transcode_gui.dialogs.shutil.which",
                side_effect=lambda name: "/usr/bin/zenity" if name == "zenity" else None,
            ),
        ):
            self.assertEqual(_dialog_backend(), "zenity")

    def test_zenity_raise_override_raises_window(self) -> None:
        env = {
            "MEDIA_TRANSCODE_FILE_PICKER": "zenity-raise",
            "XDG_SESSION_TYPE": "x11",
        }
        zenity_proc = MagicMock()
        zenity_proc.pid = 4242
        zenity_proc.returncode = 0
        zenity_proc.communicate.return_value = ("/tmp/a.mkv\n", "")

        with (
            patch.dict("os.environ", env, clear=False),
            patch(
                "media_transcode_gui.dialogs.shutil.which",
                side_effect=lambda name: f"/usr/bin/{name}",
            ),
            patch("media_transcode_gui.dialogs.subprocess.Popen", return_value=zenity_proc) as popen,
            patch("media_transcode_gui.dialogs._spawn_window_raise") as raise_window,
        ):
            paths = pick_files()

        self.assertEqual(paths, ["/tmp/a.mkv"])
        raise_window.assert_called_once_with(4242)
        popen.assert_called_once()
        self.assertEqual(popen.call_args.args[0][0], "zenity")

    def test_plain_zenity_override_does_not_raise_window(self) -> None:
        env = {"MEDIA_TRANSCODE_FILE_PICKER": "zenity"}
        with (
            patch.dict("os.environ", env, clear=False),
            patch(
                "media_transcode_gui.dialogs.shutil.which",
                side_effect=lambda name: f"/usr/bin/{name}",
            ),
            patch(
                "media_transcode_gui.dialogs.subprocess.run",
                return_value=CompletedProcess(["zenity"], 0, "/tmp/a.mkv\n", ""),
            ) as run,
            patch("media_transcode_gui.dialogs._spawn_window_raise") as raise_window,
        ):
            self.assertEqual(pick_files(), ["/tmp/a.mkv"])

        run.assert_called_once()
        raise_window.assert_not_called()

    def test_kdialog_file_picker_uses_start_dir(self) -> None:
        with TemporaryDirectory() as temp:
            with (
                patch("media_transcode_gui.dialogs.shutil.which", return_value="/usr/bin/kdialog"),
                patch("media_transcode_gui.dialogs.subprocess.run") as run,
            ):
                run.return_value = CompletedProcess(["kdialog"], 0, f"{temp}/movie.mp4\n", "")
                self.assertEqual(pick_files(temp), [f"{temp}/movie.mp4"])

            self.assertEqual(run.call_args.args[0][2], temp)

    def test_zenity_file_picker_uses_start_dir(self) -> None:
        env = {"MEDIA_TRANSCODE_FILE_PICKER": "zenity"}
        with TemporaryDirectory() as temp:
            with (
                patch.dict("os.environ", env, clear=False),
                patch(
                    "media_transcode_gui.dialogs.shutil.which",
                    side_effect=lambda name: f"/usr/bin/{name}",
                ),
                patch("media_transcode_gui.dialogs.subprocess.run") as run,
            ):
                run.return_value = CompletedProcess(["zenity"], 0, f"{temp}/movie.mp4\n", "")
                self.assertEqual(pick_files(temp), [f"{temp}/movie.mp4"])

            self.assertIn(f"--filename={temp}/", run.call_args.args[0])

    def test_directory_for_file_selection_uses_parent(self) -> None:
        self.assertEqual(directory_for_selection("/tmp/media/movie.mp4"), Path("/tmp/media"))

    def test_directory_for_folder_selection_uses_folder(self) -> None:
        with patch("media_transcode_gui.dialogs.Path.is_dir", return_value=True):
            self.assertEqual(directory_for_selection("/tmp/media"), Path("/tmp/media"))

    def test_window_raise_uses_timeout_when_available(self) -> None:
        with (
            patch("media_transcode_gui.dialogs.shutil.which", return_value="/usr/bin/timeout"),
            patch("media_transcode_gui.dialogs.subprocess.Popen") as popen,
        ):
            _spawn_window_raise(4242)

        popen.assert_called_once_with(
            [
                "timeout",
                "5",
                "xdotool",
                "search",
                "--sync",
                "--pid",
                "4242",
                "windowactivate",
            ],
            stdout=-3,
            stderr=-3,
        )

    def test_window_raise_can_run_without_timeout(self) -> None:
        with (
            patch("media_transcode_gui.dialogs.shutil.which", return_value=None),
            patch("media_transcode_gui.dialogs.subprocess.Popen") as popen,
        ):
            _spawn_window_raise(4242)

        popen.assert_called_once_with(
            ["xdotool", "search", "--sync", "--pid", "4242", "windowactivate"],
            stdout=-3,
            stderr=-3,
        )


if __name__ == "__main__":
    unittest.main()
