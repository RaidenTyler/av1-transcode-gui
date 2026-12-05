from __future__ import annotations

import json
import os
import fcntl
from contextlib import contextmanager
from datetime import UTC, datetime
from json import JSONDecodeError
from pathlib import Path
from typing import Any
from uuid import uuid4

from .constants import default_state_dir
from .analysis_results import merge_analysis_results
from .inventory import inventory_paths, merge_scan_rows
from .models import utc_now

_WARNINGS_BY_PATH: dict[Path, str] = {}


class SessionStore:
    def __init__(self, path: str | Path | None = None) -> None:
        if path is None:
            path = default_state_dir() / "session.json"
        self.path = Path(path).expanduser()
        self.last_warning: str | None = _WARNINGS_BY_PATH.get(self.path)

    def load(self) -> dict[str, Any]:
        return self._load_unlocked()

    def _load_unlocked(self) -> dict[str, Any]:
        if not self.path.exists():
            self.last_warning = self.last_warning or _WARNINGS_BY_PATH.get(self.path)
            return empty_session()
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except JSONDecodeError as exc:
            self._preserve_corrupt_file(f"Session file was corrupt: {exc.msg}")
            return empty_session()
        except OSError:
            return empty_session()
        if not isinstance(payload, dict):
            self._preserve_corrupt_file("Session file was not a JSON object")
            return empty_session()
        return normalize_session(payload)

    def save(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._write_lock():
            current = self._load_unlocked()
            session = normalize_session(payload)
            session["scan_result"] = compact_scan_result(
                merge_scan_rows(current.get("scan_result"), session.get("scan_result"))
            )
            incoming_analysis = session.get("analysis_result")
            if isinstance(incoming_analysis, dict):
                allowed_paths = inventory_paths(session.get("scan_result"))
                if not allowed_paths:
                    ui_paths = session.get("ui", {}).get("paths")
                    if isinstance(ui_paths, list):
                        allowed_paths = [str(path) for path in ui_paths]
                # UI autosave is authoritative for rows it still has. Do not let a
                # prior manual_selected flag block a re-analyze the user already
                # accepted in the live client state.
                session["analysis_result"] = merge_analysis_results(
                    current.get("analysis_result"),
                    incoming_analysis,
                    allowed_paths=allowed_paths,
                    preserve_manual=False,
                )
            elif isinstance(current.get("analysis_result"), dict):
                allowed_paths = inventory_paths(session.get("scan_result"))
                if allowed_paths:
                    current_analysis = current["analysis_result"]
                    session["analysis_result"] = merge_analysis_results(
                        current_analysis,
                        {
                            "preset": current_analysis.get("preset"),
                            "by_source": {},
                        },
                        allowed_paths=allowed_paths,
                    )
            return self._write_unlocked(session)

    def merge_analysis_result(
        self,
        result: dict[str, Any],
        *,
        preserve_manual: bool = True,
    ) -> dict[str, Any]:
        """Atomically merge one job's results into the latest inventory snapshot."""
        with self._write_lock():
            session = self._load_unlocked()
            session["analysis_result"] = merge_analysis_results(
                session.get("analysis_result"),
                result,
                allowed_paths=inventory_paths(session.get("scan_result")),
                preserve_manual=preserve_manual,
            )
            return self._write_unlocked(session)

    def replace(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Atomically replace a fully asserted session during recovery."""
        with self._write_lock():
            return self._write_unlocked(normalize_session(payload))

    def _write_unlocked(self, session: dict[str, Any]) -> dict[str, Any]:
        session["saved_at"] = utc_now()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = self.path.with_name(f"{self.path.name}.{uuid4().hex}.tmp")
        try:
            with temp_path.open("w", encoding="utf-8") as handle:
                json.dump(session, handle, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            temp_path.replace(self.path)
            directory_fd = os.open(self.path.parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        finally:
            temp_path.unlink(missing_ok=True)
        return session

    @contextmanager
    def _write_lock(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = self.path.with_suffix(f"{self.path.suffix}.lock")
        with lock_path.open("a+", encoding="utf-8") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    def _preserve_corrupt_file(self, reason: str) -> None:
        timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        backup = self.path.with_name(f"{self.path.name}.corrupt-{timestamp}")
        try:
            self.path.replace(backup)
        except OSError:
            self.last_warning = f"{reason}; could not preserve corrupt session file"
            _WARNINGS_BY_PATH[self.path] = self.last_warning
            return
        self.last_warning = f"{reason}; preserved as {backup}"
        _WARNINGS_BY_PATH[self.path] = self.last_warning


def empty_session() -> dict[str, Any]:
    return {
        "version": 1,
        "saved_at": None,
        "ui": {},
        "scan_result": None,
        "plan_result": None,
        "analysis_result": None,
    }


def normalize_session(payload: dict[str, Any]) -> dict[str, Any]:
    from .payload_compact import compact_analysis_result

    analysis = (
        payload.get("analysis_result")
        if isinstance(payload.get("analysis_result"), dict)
        else None
    )
    scan = payload.get("scan_result") if isinstance(payload.get("scan_result"), dict) else None
    plan = payload.get("plan_result") if isinstance(payload.get("plan_result"), dict) else None
    return {
        "version": _safe_int(payload.get("version"), default=1),
        "saved_at": payload.get("saved_at"),
        "ui": normalize_ui(payload.get("ui")),
        "scan_result": compact_scan_result(scan),
        "plan_result": compact_plan_result(plan),
        "analysis_result": compact_analysis_result(analysis),
    }


def compact_scan_result(scan: dict[str, Any] | None) -> dict[str, Any] | None:
    """Keep the scan fields the UI needs; drop unexpected bulk keys on items."""
    if not isinstance(scan, dict):
        return None
    keep_item_keys = {
        "path",
        "root_path",
        "relative_path",
        "extension",
        "size_bytes",
        "codec_name",
        "codec_label",
        "width",
        "height",
        "duration_seconds",
        "bit_rate",
        "action",
        "reason",
        "resolution",
        "analysis_status",
        "analysis_reason",
        "errors",
        "analysis_decision",
    }
    items_in = scan.get("items") if isinstance(scan.get("items"), list) else []
    items: list[dict[str, Any]] = []
    for item in items_in:
        if not isinstance(item, dict):
            continue
        slim = {key: item[key] for key in keep_item_keys if key in item}
        if "path" in item and "path" not in slim:
            slim["path"] = item["path"]
        items.append(slim)
    out = {
        key: value
        for key, value in scan.items()
        if key
        in {
            "input_paths",
            "include_subfolders",
            "skip_hevc",
            "skip_av1",
            "filters",
            "filter_summary",
            "summary",
            "created_at",
        }
    }
    out["items"] = items
    out = merge_scan_rows(None, out) or out
    out["summary"] = {
        "total": len(out["items"]),
        "convert": sum(1 for item in out["items"] if item.get("action") == "convert"),
        "skip": sum(1 for item in out["items"] if item.get("action") == "skip"),
        "error": sum(1 for item in out["items"] if item.get("action") == "error"),
        "total_size_bytes": sum(int(item.get("size_bytes") or 0) for item in out["items"]),
    }
    return out


def compact_plan_result(plan: dict[str, Any] | None) -> dict[str, Any] | None:
    from .payload_compact import compact_run_settings

    if not isinstance(plan, dict):
        return None
    out = dict(plan)
    settings = out.get("settings")
    if isinstance(settings, dict):
        jobs = out.get("jobs") if isinstance(out.get("jobs"), list) else []
        paths = {
            str(job.get("source_path"))
            for job in jobs
            if isinstance(job, dict) and job.get("source_path")
        }
        out["settings"] = compact_run_settings(settings, job_source_paths=paths or None)
    return out


def normalize_ui(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    ui = dict(value)
    advanced = ui.get("advanced")
    if isinstance(advanced, dict):
        # Keep advanced preview across refresh, but compact item fields so
        # very large inventories do not re-bloat session.json.
        slim_advanced = dict(advanced)
        preview = slim_advanced.get("preview")
        if isinstance(preview, dict):
            slim_advanced["preview"] = compact_scan_result(preview)
        elif preview is not None:
            slim_advanced["preview"] = None
        ui["advanced"] = slim_advanced
    return ui


def _safe_int(value: Any, *, default: int) -> int:
    try:
        return int(value or default)
    except (TypeError, ValueError):
        return default
