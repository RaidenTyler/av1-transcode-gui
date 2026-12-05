from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path


class DialogError(RuntimeError):
    pass


VIDEO_FILTER = "*.mkv *.mp4 *.mov *.wmv *.avi"
_FILE_PICKER_ENV = "MEDIA_TRANSCODE_FILE_PICKER"


def pick_files(start_dir: str | Path | None = None) -> list[str]:
    initial_dir = _initial_dir(start_dir)
    backend = _dialog_backend()
    if backend in {"zenity", "zenity-raise"}:
        return _run_dialog(
            _zenity_file_command(initial_dir),
            raise_window=backend == "zenity-raise" and _can_raise_x11_window(),
        )
    if backend == "kdialog":
        return _run_dialog(
            [
                "kdialog",
                "--getopenfilename",
                str(initial_dir),
                VIDEO_FILTER,
                "--multiple",
                "--separate-output",
            ]
        )
    raise DialogError("No supported file picker found")


def pick_folder(start_dir: str | Path | None = None) -> list[str]:
    initial_dir = _initial_dir(start_dir)
    backend = _dialog_backend()
    if backend in {"zenity", "zenity-raise"}:
        return _run_dialog(
            _zenity_folder_command(initial_dir),
            raise_window=backend == "zenity-raise" and _can_raise_x11_window(),
        )
    if backend == "kdialog":
        return _run_dialog(["kdialog", "--getexistingdirectory", str(initial_dir)])
    raise DialogError("No supported folder picker found")


def directory_for_selection(path: str | Path) -> Path:
    selected = Path(path).expanduser()
    if selected.is_dir():
        return selected
    return selected.parent


def _dialog_backend() -> str | None:
    override = os.environ.get(_FILE_PICKER_ENV, "").strip().lower()
    if override == "kdialog" and shutil.which("kdialog"):
        return "kdialog"
    if override == "zenity" and shutil.which("zenity"):
        return "zenity"
    if override == "zenity-raise" and shutil.which("zenity"):
        return "zenity-raise"
    if shutil.which("kdialog"):
        return "kdialog"
    if shutil.which("zenity"):
        return "zenity"
    return None


def _can_raise_x11_window() -> bool:
    if os.environ.get("WAYLAND_DISPLAY"):
        return False
    if os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland":
        return False
    return shutil.which("xdotool") is not None


def _zenity_file_command(start_dir: Path) -> list[str]:
    return [
        "zenity",
        "--file-selection",
        f"--filename={start_dir}/",
        "--multiple",
        "--separator=\n",
        f"--file-filter=Videos | {VIDEO_FILTER}",
    ]


def _zenity_folder_command(start_dir: Path) -> list[str]:
    return ["zenity", "--file-selection", f"--filename={start_dir}/", "--directory"]


def _initial_dir(start_dir: str | Path | None) -> Path:
    if start_dir:
        candidate = Path(start_dir).expanduser()
        if candidate.exists() and candidate.is_dir():
            return candidate
    return Path.home()


def _run_dialog(command: list[str], *, raise_window: bool = False) -> list[str]:
    if raise_window:
        proc = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        _spawn_window_raise(proc.pid)
        stdout, _stderr = proc.communicate()
        if proc.returncode != 0:
            return []
        return [line.strip() for line in stdout.splitlines() if line.strip()]

    completed = subprocess.run(
        command,
        check=False,
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        return []
    return [line.strip() for line in completed.stdout.splitlines() if line.strip()]


def _spawn_window_raise(pid: int) -> None:
    command = ["xdotool", "search", "--sync", "--pid", str(pid), "windowactivate"]
    if shutil.which("timeout"):
        command = ["timeout", "5", *command]
    subprocess.Popen(
        command,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
