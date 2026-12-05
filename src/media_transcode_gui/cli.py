from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from .cleanup import cleanup_original
from .history import HistoryStore
from .models import PlanJob, PlanResult, PlanSettings, ScanResult
from .plan import PlanValidationError, build_plan
from .run import run_plan_sync
from .scan import scan_paths
from .constants import SUPPORTED_EXTENSIONS
from .scan_filters import RESOLUTION_BUCKETS, ScanFilters

DEFAULT_API_BASE = "http://127.0.0.1:8765"


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        payload = args.func(args)
    except (PlanValidationError, ValueError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(json.dumps(payload, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="media-transcode")
    subparsers = parser.add_subparsers(required=True)

    scan_parser = subparsers.add_parser("scan", help="Scan files or folders")
    scan_parser.add_argument("paths", nargs="+")
    scan_parser.add_argument("--include-subfolders", action="store_true")
    scan_parser.add_argument("--keep-hevc", action="store_true")
    scan_parser.add_argument("--keep-av1", action="store_true")
    scan_parser.add_argument("--max-size-mib", type=float)
    scan_parser.add_argument("--min-size-mib", type=float)
    scan_parser.add_argument("--min-size-per-minute-mib", type=float)
    scan_parser.add_argument(
        "--resolution",
        action="append",
        choices=sorted(RESOLUTION_BUCKETS),
    )
    scan_parser.add_argument("--extension", action="append")
    scan_parser.add_argument("--convert-only", action="store_true")
    scan_parser.set_defaults(func=_scan_command)

    plan_parser = subparsers.add_parser("plan", help="Build a transcode plan from scan JSON")
    plan_parser.add_argument("--scan-json", required=True)
    plan_parser.add_argument(
        "--preset",
        choices=["efficient", "balanced", "quality"],
        default="efficient",
    )
    plan_parser.add_argument(
        "--output-mode",
        choices=["beside_original", "output_folder", "replace_after_validation"],
        default="beside_original",
    )
    plan_parser.add_argument("--output-root")
    plan_parser.set_defaults(func=_plan_command)

    run_parser = subparsers.add_parser("run", help="Run a transcode plan")
    run_parser.add_argument("--plan-json", required=True)
    run_parser.add_argument("--history-path")
    run_parser.add_argument("--state-dir")
    run_parser.add_argument("--encoder", choices=["av1_nvenc", "hevc_nvenc", "libx265"], default="av1_nvenc")
    run_parser.set_defaults(func=_run_command)

    cleanup_parser = subparsers.add_parser(
        "cleanup",
        help="Replace one reviewed original from replacement-mode history",
    )
    cleanup_parser.add_argument("--run-id", required=True)
    cleanup_parser.add_argument("--job-id", required=True)
    cleanup_parser.add_argument("--history-path")
    cleanup_parser.set_defaults(func=_cleanup_command)

    history_parser = subparsers.add_parser("history", help="Read stored run history")
    history_parser.add_argument("--history-path")
    history_parser.set_defaults(func=_history_command)

    status_parser = subparsers.add_parser(
        "status",
        help="Local API health + analysis/transcode worker status (requires app stack running)",
    )
    _add_api_base_arg(status_parser)
    status_parser.set_defaults(func=_status_command)

    analyze_parser = subparsers.add_parser(
        "analyze",
        help="Scan paths then queue adaptive CQ analysis via the local API worker",
    )
    analyze_parser.add_argument(
        "paths",
        nargs="*",
        help="Files or folders to analyze (optional if --scan-json is set)",
    )
    analyze_parser.add_argument(
        "--scan-json",
        help="Existing scan JSON from `media-transcode scan` or API /scan",
    )
    analyze_parser.add_argument("--include-subfolders", action="store_true")
    analyze_parser.add_argument("--keep-hevc", action="store_true")
    analyze_parser.add_argument("--keep-av1", action="store_true")
    analyze_parser.add_argument(
        "--preset",
        choices=["efficient", "balanced", "quality"],
        default="efficient",
    )
    analyze_parser.add_argument(
        "--encoder",
        choices=["av1_nvenc", "hevc_nvenc", "libx265"],
        default="av1_nvenc",
    )
    analyze_parser.add_argument(
        "--wait",
        action="store_true",
        help="Block until analysis completes (default: start and return job id)",
    )
    analyze_parser.add_argument(
        "--wait-timeout",
        type=int,
        default=12 * 60 * 60,
        help="Seconds to wait with --wait (default 12h)",
    )
    _add_api_base_arg(analyze_parser)
    analyze_parser.set_defaults(func=_analyze_command)

    return parser


def _add_api_base_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--api-base",
        default=os.environ.get("MEDIA_TRANSCODE_API", DEFAULT_API_BASE),
        help=f"Local API base (default {DEFAULT_API_BASE} or $MEDIA_TRANSCODE_API)",
    )


def _scan_command(args: argparse.Namespace) -> dict[str, Any]:
    filters = _scan_filters_from_args(args)
    result = scan_paths(
        args.paths,
        include_subfolders=args.include_subfolders,
        skip_hevc=not args.keep_hevc,
        skip_av1=not args.keep_av1,
        filters=filters,
    )
    return result.to_dict()


def _scan_filters_from_args(args: argparse.Namespace) -> ScanFilters | None:
    max_size = int(args.max_size_mib * 1024 * 1024) if args.max_size_mib is not None else None
    min_size = int(args.min_size_mib * 1024 * 1024) if args.min_size_mib is not None else None
    buckets = frozenset(args.resolution or [])
    extensions = frozenset(
        extension if extension.startswith(".") else f".{extension}"
        for extension in (args.extension or [])
        if (extension if extension.startswith(".") else f".{extension}").lower()
        in SUPPORTED_EXTENSIONS
    )
    filters = ScanFilters(
        max_size_bytes=max_size,
        min_size_bytes=min_size,
        min_size_per_minute_mib=args.min_size_per_minute_mib,
        resolution_buckets=buckets,
        extensions=extensions,
        convert_only=bool(args.convert_only),
    )
    return filters if filters.active() else None


def _plan_command(args: argparse.Namespace) -> dict[str, Any]:
    scan = ScanResult.from_dict(_read_json(args.scan_json))
    result = build_plan(
        scan,
        PlanSettings(
            preset=args.preset,
            output_mode=args.output_mode,
            output_root=args.output_root,
        ),
    )
    return result.to_dict()


def _run_command(args: argparse.Namespace) -> dict[str, Any]:
    plan = _plan_from_payload(_read_json(args.plan_json))
    record = run_plan_sync(
        plan,
        history=HistoryStore(args.history_path),
        state_dir=args.state_dir,
        encoder=args.encoder,
    )
    return record.to_dict()


def _cleanup_command(args: argparse.Namespace) -> dict[str, Any]:
    result = cleanup_original(
        args.run_id,
        args.job_id,
        history=HistoryStore(args.history_path),
    )
    return result.to_dict()


def _plan_from_payload(plan_payload: dict[str, Any]) -> PlanResult:
    jobs = plan_payload.get("jobs", [])
    skipped = plan_payload.get("skipped", [])
    settings = PlanSettings.from_dict(plan_payload["settings"])

    return PlanResult(
        settings=settings,
        jobs=[
            PlanJob(
                id=job["id"],
                source_path=job["source_path"],
                output_path=job["output_path"],
                temp_output_path=job.get("temp_output_path"),
                replacement_target_path=job.get("replacement_target_path"),
                preset=job["preset"],
                output_mode=job["output_mode"],
                original_size_bytes=job["original_size_bytes"],
                width=job.get("width"),
                height=job.get("height"),
                codec_name=job.get("codec_name"),
                codec_label=job.get("codec_label"),
                reason=job["reason"],
                cleanup_review_required=bool(job["cleanup_review_required"]),
                duration_seconds=job.get("duration_seconds"),
                quality_value=_optional_int(job.get("quality_value")),
                encoder=job.get("encoder"),
                analysis_status=job.get("analysis_status"),
                analysis_reason=job.get("analysis_reason"),
                estimated_output_size_bytes=_optional_int(
                    job.get("estimated_output_size_bytes")
                ),
                estimated_savings_ratio=_optional_float(job.get("estimated_savings_ratio")),
            )
            for job in jobs
        ],
        skipped=list(skipped),
        warnings=list(plan_payload.get("warnings") or []),
    )


def _history_command(args: argparse.Namespace) -> dict[str, Any]:
    runs = HistoryStore(args.history_path).list_runs()
    return {"runs": [run.to_dict() for run in runs]}


def _status_command(args: argparse.Namespace) -> dict[str, Any]:
    base = _normalize_api_base(args.api_base)
    health = _api_get(base, "/health")
    analysis_worker = _api_get(base, "/analysis/worker/status")
    analysis = _api_get(base, "/analysis/status")
    try:
        worker = _api_get(base, "/worker/status")
    except RuntimeError:
        worker = {"error": "unavailable"}
    progress = analysis.get("progress") if isinstance(analysis, dict) else None
    progress_files = len(progress) if isinstance(progress, dict) else 0
    active = 0
    complete = 0
    file_total = None
    if isinstance(progress, dict):
        for item in progress.values():
            if not isinstance(item, dict):
                continue
            if item.get("active"):
                active += 1
            if item.get("complete"):
                complete += 1
            if file_total is None and item.get("fileTotal") is not None:
                file_total = item.get("fileTotal")
    return {
        "ok": True,
        "apiBase": base,
        "health": health,
        "worker": worker,
        "analysisWorker": analysis_worker,
        "analysis": {
            "running": analysis.get("running"),
            "status": analysis.get("status"),
            "jobId": analysis.get("job_id"),
            "progressFiles": progress_files,
            "activeFiles": active,
            "completeFiles": complete,
            "fileTotal": file_total,
            "summary": (analysis.get("result") or {}).get("summary")
            if isinstance(analysis.get("result"), dict)
            else None,
        },
        "message": (
            f"analysis {analysis.get('status')} job={analysis.get('job_id')} "
            f"active={active}/{file_total or progress_files}"
            if analysis.get("running")
            else f"analysis idle (last status={analysis.get('status')})"
        ),
    }


def _analyze_command(args: argparse.Namespace) -> dict[str, Any]:
    base = _normalize_api_base(args.api_base)
    if not args.paths and not args.scan_json:
        raise ValueError("Provide path(s) and/or --scan-json")

    # Fail fast if stack is down / busy
    analysis_worker = _api_get(base, "/analysis/worker/status")
    if not analysis_worker.get("alive"):
        raise RuntimeError(
            "Analysis worker is not running. Start the app stack "
            "(python -m media_transcode_gui.dev start)."
        )
    current = _api_get(base, "/analysis/status")
    if current.get("running"):
        raise RuntimeError(
            f"Analysis already running (job_id={current.get('job_id')}). "
            "Wait or cancel via the GUI / POST /analysis/cancel."
        )

    if args.scan_json:
        scan = _read_json(args.scan_json)
    else:
        # CLI analysis owns only its job scope; it must not replace GUI inventory.
        scan = _api_post(
            base,
            "/scan",
            {
                "paths": list(args.paths),
                "include_subfolders": bool(args.include_subfolders),
                "skip_hevc": not bool(args.keep_hevc),
                "skip_av1": not bool(args.keep_av1),
                "preset": args.preset,
                "encoder": args.encoder,
                "preview": True,
            },
        )

    items = scan.get("items") if isinstance(scan, dict) else None
    item_count = len(items) if isinstance(items, list) else 0
    if item_count == 0:
        raise RuntimeError("Scan returned zero items; nothing to analyze")

    # Start job by consuming the first stream events, then detach unless --wait.
    body = {
        "scan_result": scan,
        "preset": args.preset,
        "encoder": args.encoder,
    }
    events: list[dict[str, Any]] = []
    job_id: str | None = None
    with _api_stream_post(base, "/analyze/stream", body) as resp:
        deadline = time.monotonic() + (args.wait_timeout if args.wait else 45)
        while time.monotonic() < deadline:
            line = resp.readline()
            if not line:
                break
            text = line.decode("utf-8", "replace").strip()
            if not text:
                continue
            try:
                event = json.loads(text)
            except json.JSONDecodeError:
                continue
            if isinstance(event, dict):
                events.append(event)
                if event.get("type") == "error":
                    raise RuntimeError(str(event.get("detail") or event))
                # Prefer job id from status poll; stream may not always include it.
                if event.get("job_id"):
                    job_id = str(event["job_id"])
                if event.get("type") == "complete":
                    result = event.get("result") if isinstance(event.get("result"), dict) else event
                    return {
                        "ok": True,
                        "started": True,
                        "waited": True,
                        "apiBase": base,
                        "scanItemCount": item_count,
                        "jobId": job_id,
                        "eventsSample": events[:5],
                        "result": result,
                        "message": f"Analysis complete for {item_count} scan item(s)",
                    }
                if not args.wait and len(events) >= 1:
                    break
            if not args.wait and len(events) >= 2:
                break

    status = _api_get(base, "/analysis/status")
    job_id = job_id or status.get("job_id")
    if args.wait:
        status = _wait_analysis(base, timeout_seconds=int(args.wait_timeout))
        return {
            "ok": True,
            "started": True,
            "waited": True,
            "apiBase": base,
            "scanItemCount": item_count,
            "jobId": status.get("job_id") or job_id,
            "eventsSample": events[:5],
            "analysis": {
                "running": status.get("running"),
                "status": status.get("status"),
                "jobId": status.get("job_id"),
                "summary": (status.get("result") or {}).get("summary")
                if isinstance(status.get("result"), dict)
                else None,
            },
            "message": f"Analysis finished ({status.get('status')}) for {item_count} scan item(s)",
        }

    return {
        "ok": True,
        "started": True,
        "waited": False,
        "apiBase": base,
        "scanItemCount": item_count,
        "jobId": job_id or status.get("job_id"),
        "eventsSample": events[:5],
        "analysis": {
            "running": status.get("running"),
            "status": status.get("status"),
            "jobId": status.get("job_id"),
        },
        "message": (
            f"Analysis started for {item_count} scan item(s); "
            f"poll `media-transcode status` (job={job_id or status.get('job_id')})"
        ),
        "next": ["media-transcode status"],
    }


def _wait_analysis(base: str, *, timeout_seconds: int) -> dict[str, Any]:
    started = time.monotonic()
    last: dict[str, Any] = {}
    while time.monotonic() - started < timeout_seconds:
        last = _api_get(base, "/analysis/status")
        if not last.get("running"):
            return last
        time.sleep(2)
    raise RuntimeError(
        f"Timed out after {timeout_seconds}s waiting for analysis "
        f"(job_id={last.get('job_id')})"
    )


def _normalize_api_base(value: str) -> str:
    base = (value or DEFAULT_API_BASE).strip().rstrip("/")
    if not base.startswith("http://") and not base.startswith("https://"):
        raise ValueError(f"Invalid --api-base: {value!r}")
    return base


def _api_get(base: str, path: str, *, timeout: float = 30) -> dict[str, Any]:
    url = f"{base}{path}"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        raise RuntimeError(f"API GET {path} failed HTTP {exc.code}: {body[:300]}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(
            f"API unreachable at {base} ({exc.reason}). "
            "Start the app stack (python -m media_transcode_gui.dev start); the API listens on :8765."
        ) from exc
    if not isinstance(payload, dict):
        raise RuntimeError(f"API GET {path} returned non-object JSON")
    return payload


def _api_post(base: str, path: str, payload: dict[str, Any], *, timeout: float = 600) -> dict[str, Any]:
    url = f"{base}{path}"
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", "replace")
        raise RuntimeError(f"API POST {path} failed HTTP {exc.code}: {err_body[:400]}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(
            f"API unreachable at {base} ({exc.reason}). "
            "Start the app stack (python -m media_transcode_gui.dev start); the API listens on :8765."
        ) from exc
    if not isinstance(body, dict):
        raise RuntimeError(f"API POST {path} returned non-object JSON")
    return body


def _api_stream_post(base: str, path: str, payload: dict[str, Any], *, timeout: float = 120):
    url = f"{base}{path}"
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Accept": "application/x-ndjson",
        },
    )
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", "replace")
        raise RuntimeError(f"API POST {path} failed HTTP {exc.code}: {err_body[:400]}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(
            f"API unreachable at {base} ({exc.reason}). "
            "Start the app stack (python -m media_transcode_gui.dev start); the API listens on :8765."
        ) from exc


def _read_json(path: str) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _optional_int(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _optional_float(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


if __name__ == "__main__":
    raise SystemExit(main())
