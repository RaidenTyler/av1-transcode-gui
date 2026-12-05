from __future__ import annotations

import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

from .constants import SUPPORTED_EXTENSIONS
from .models import PlanResult, RunRecord, ScanResult
from .inventory import normalize_path_identity

LaunchFn = Callable[[list[str]], object]


class OpenActionError(ValueError):
    pass


def normalize_known_path(path: str | Path) -> Path:
    """Normalize without symlink resolve.

    ``Path.resolve()`` hits the filesystem (and media mounts) for every path.
    Rebuilding the open-path registry from full history was multi-second and
    blocked Start → append while the UI held ``busy === "run"``.
    """
    return Path(normalize_path_identity(path))


@dataclass
class KnownPathRegistry:
    paths: set[Path] = field(default_factory=set)

    def add(self, path: str | Path | None) -> None:
        if not path:
            return
        self.paths.add(normalize_known_path(path))

    def add_many(self, paths: Iterable[str | Path | None]) -> None:
        for path in paths:
            self.add(path)

    def add_scan(self, scan: ScanResult | None) -> None:
        if not scan:
            return
        self.add_many(item.path for item in scan.items)
        self.add_many(item.root_path for item in scan.items)

    def add_plan(self, plan: PlanResult | None) -> None:
        if not plan:
            return
        for job in plan.jobs:
            self.add(job.source_path)
            self.add(job.output_path)
            self.add(job.temp_output_path)
            self.add(job.replacement_target_path)

    def add_history(self, runs: Iterable[RunRecord]) -> None:
        for run in runs:
            self.add(run.log_path)
            for job in run.jobs:
                self.add(job.source_path)
                self.add(job.output_path)
                self.add(job.log_path)

    def contains(self, path: str | Path) -> bool:
        return normalize_known_path(path) in self.paths


def open_known_path(
    *,
    action: str,
    path: str | Path,
    registry: KnownPathRegistry,
    launcher: LaunchFn | None = None,
) -> dict[str, str]:
    requested = normalize_known_path(path)
    if not registry.contains(requested):
        raise OpenActionError("Path is not known from scan, plan, or history")

    if action == "open_file":
        target = requested
        if not target.exists():
            raise OpenActionError("File does not exist")
    elif action in {"open_folder", "reveal_output"}:
        target = requested if requested.is_dir() else requested.parent
        if not target.exists():
            raise OpenActionError("Containing folder does not exist")
    else:
        raise OpenActionError(f"Unsupported open action: {action}")

    launch = launcher or _default_launcher
    launch(_open_command(target, video=action == "open_file"))
    return {"action": action, "target": str(target)}


def _open_command(target: Path, *, video: bool) -> list[str]:
    if video and target.suffix.lower() in SUPPORTED_EXTENSIONS:
        return [
            "mpv",
            "--player-operation-mode=pseudo-gui",
            "--force-window=immediate",
            "--",
            str(target),
        ]
    return ["xdg-open", str(target)]


def _default_launcher(command: list[str]) -> subprocess.Popen[str]:
    try:
        process = subprocess.Popen(command, stdout=subprocess.DEVNULL)
    except OSError as exc:
        raise OpenActionError(f"Could not launch {command[0]}: {exc}") from exc
    if command[0] == "mpv":
        window_id = _require_visible_video_window(process)
        threading.Thread(
            target=_stop_video_if_window_disappears,
            args=(process,),
            daemon=True,
        ).start()
        subprocess.run(
            ["xdotool", "windowactivate", window_id],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=2,
        )
    return process


def _require_visible_video_window(process: subprocess.Popen[str], *, timeout: float = 5.0) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        window_ids = _video_window_ids(process.pid, only_visible=True)
        if window_ids:
            return window_ids[0]
        if process.poll() is not None:
            raise OpenActionError("Video player exited before opening a window")
        time.sleep(0.1)
    _terminate_process(process)
    raise OpenActionError("Video player failed to open a visible window")


def _stop_video_if_window_disappears(process: subprocess.Popen[str]) -> None:
    missing_checks = 0
    while process.poll() is None:
        time.sleep(1)
        if _video_window_ids(process.pid):
            missing_checks = 0
            continue
        missing_checks += 1
        if missing_checks >= 2 and process.poll() is None:
            _terminate_process(process)
            return


def _video_window_ids(pid: int, *, only_visible: bool = False) -> list[str]:
    command = ["xdotool", "search"]
    if only_visible:
        command.append("--onlyvisible")
    command.extend(["--pid", str(pid)])
    try:
        completed = subprocess.run(
            command,
            check=False,
            capture_output=True,
            text=True,
            timeout=1,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if completed.returncode != 0:
        return []
    return [line for line in completed.stdout.splitlines() if line]


def _terminate_process(process: subprocess.Popen[str]) -> None:
    process.terminate()
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        process.kill()
