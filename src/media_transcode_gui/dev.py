from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from .constants import default_state_dir
from .analysis_queue import AnalysisQueueStore
from .queue_store import WorkerQueueStore


API_HOST = "127.0.0.1"
API_PORT = "8765"
FRONTEND_HOST = "127.0.0.1"
FRONTEND_PORT = "5173"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the local Media Transcode GUI dev stack.")
    subparsers = parser.add_subparsers(dest="command")
    start_parser = subparsers.add_parser("start", help="start worker, API, and frontend")
    start_parser.add_argument("--no-reload", action="store_true", help="disable API auto-reload")
    subparsers.add_parser("status", help="print local worker/API status")
    args = parser.parse_args(argv)

    if args.command == "status":
        return _status()
    return _start(no_reload=bool(getattr(args, "no_reload", False)))


def _start(*, no_reload: bool) -> int:
    root = _repo_root()
    env = os.environ.copy()
    env["PYTHONPATH"] = str(root / "src")
    env.setdefault("VITE_API_BASE", "")
    env.setdefault("VITE_API_PROXY_TARGET", f"http://{API_HOST}:{API_PORT}")

    processes = [
        _spawn(
            "transcode-worker",
            [sys.executable, "-m", "media_transcode_gui.worker"],
            cwd=root,
            env=env,
        ),
        _spawn(
            "analysis-worker",
            [sys.executable, "-m", "media_transcode_gui.analysis_worker"],
            cwd=root,
            env=env,
        ),
        _spawn(
            "api",
            _api_command(no_reload=no_reload),
            cwd=root,
            env=env,
        ),
        _spawn(
            "frontend",
            ["npm", "run", "dev", "--", "--host", FRONTEND_HOST, "--port", FRONTEND_PORT],
            cwd=root / "frontend",
            env=env,
        ),
    ]

    stopping = False

    def stop_all(_signum=None, _frame=None) -> None:
        nonlocal stopping
        if stopping:
            return
        stopping = True
        for process in processes:
            if process.poll() is None:
                process.terminate()

    signal.signal(signal.SIGINT, stop_all)
    signal.signal(signal.SIGTERM, stop_all)

    print(f"API: http://{API_HOST}:{API_PORT}")
    print(f"UI:  http://{FRONTEND_HOST}:{FRONTEND_PORT}")
    print("Workers: separate processes; API reloads do not kill transcodes or analysis.")

    try:
        while True:
            for process in processes:
                returncode = process.poll()
                if returncode is not None:
                    stop_all()
                    return returncode
            time.sleep(0.5)
    finally:
        stop_all()
        for process in processes:
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()


def _status() -> int:
    transcode_store = WorkerQueueStore(default_state_dir() / "worker-queue.sqlite3")
    analysis_store = AnalysisQueueStore(default_state_dir() / "analysis-queue.sqlite3")
    payload = {
        "worker": transcode_store.worker_status(),
        "analysis_worker": analysis_store.worker_status(),
        "api": _api_status(),
        "state_dir": str(default_state_dir()),
    }
    print(json.dumps(payload, indent=2))
    return 0


def _api_status() -> dict[str, object]:
    try:
        with urllib.request.urlopen(f"http://{API_HOST}:{API_PORT}/health", timeout=2) as response:
            payload = json.loads(response.read().decode("utf-8"))
        return {"alive": True, "status": payload.get("status")}
    except (OSError, urllib.error.URLError, json.JSONDecodeError) as exc:
        return {"alive": False, "error": str(exc)}


def _api_command(*, no_reload: bool) -> list[str]:
    command = [
        sys.executable,
        "-m",
        "uvicorn",
        "media_transcode_gui.api:app",
        "--host",
        API_HOST,
        "--port",
        API_PORT,
    ]
    if not no_reload:
        command.extend(["--reload", "--reload-dir", "src"])
    return command


def _spawn(name: str, command: list[str], *, cwd: Path, env: dict[str, str]) -> subprocess.Popen:
    print(f"Starting {name}: {' '.join(command)}")
    return subprocess.Popen(command, cwd=cwd, env=env)


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


if __name__ == "__main__":
    raise SystemExit(main())
