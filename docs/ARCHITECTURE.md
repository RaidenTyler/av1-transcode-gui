# Architecture

A short map of how the pieces fit together, for contributors.

## Processes

The app runs as four local processes. The API and the frontend bind to `127.0.0.1`; the workers do not listen on any port.

| Process | Entry point | Role |
| --- | --- | --- |
| API | `media_transcode_gui.api:app` (FastAPI, port 8765) | Source of truth for scan, plan, history and session. Enqueues work; never runs ffmpeg itself. |
| Transcode worker | `media_transcode_gui.worker` | Owns the ffmpeg process for full-file transcodes. Reads jobs and control commands (pause, resume, cancel) from a durable SQLite queue. |
| Analysis worker | `media_transcode_gui.analysis_worker` | Owns the sample encodes and VMAF scoring for Analyze, using a second SQLite queue. |
| Frontend | `frontend/` (React, Vite dev server, port 5173) | The UI. Proxies API routes to the backend. |

Because the workers own ffmpeg, restarting the API or the UI does not interrupt a transcode or an analysis. Restart a worker only when you mean to stop or recover its queue.

## Backend modules (`src/media_transcode_gui/`)

- `scan.py`, `probe.py`, `scan_filters.py`, `scan_cache.py` - ffprobe-based scanning, filters, and a cache of probed metadata.
- `analysis.py`, `analysis_queue.py`, `analysis_results.py`, `analysis_decisions.py` - sample selection, CQ search, VMAF scoring, and remembered per-file decisions (keyed by path and size).
- `compare_preview.py` - on-demand side-by-side and A/B comparison clips for a tested CQ.
- `plan.py`, `presets.py` - turn a scan plus analysis results into jobs and build ffmpeg arguments. Output paths are decided here (`name.av1.ext` beside the original, or mirrored into an output folder).
- `run.py`, `worker.py`, `worker_queue.py`, `queue_store.py` - queue records, job execution and durable queue storage.
- `validation.py`, `cleanup.py`, `path_safety.py` - output validation (ffprobe, size savings), the replace-original gate, and the optional protected-folder guard.
- `history.py`, `session.py`, `payload_compact.py` - persisted history and UI session, kept small by compacting analysis payloads.
- `open_actions.py`, `dialogs.py` - open-file and open-folder actions limited to paths the app already knows, plus kdialog/zenity pickers.
- `cli.py`, `dev.py` - the command-line interface and the dev launcher.

## Design rules

- The backend decides paths, plans and cleanup eligibility. The UI sends identities (run and job ids), not arbitrary paths or commands.
- Scan comes before plan, and plan before run. A job refuses to start if its source file is missing, empty or a different size than when it was planned.
- Replacing an original needs a history record, a validated AV1 or HEVC output, and at least 20% savings, measured against the current size of the original.
- Analysis only reads originals. Sample outputs live under the app state directory.
- Logs and history live under the app state directory (`~/.local/state/media-transcode-gui/` by default, or `MEDIA_TRANSCODE_STATE_DIR`), never in media folders.
- The UI hides ffmpeg commands and gives plain-language reasons for skipped files and refused actions.

## Tests

Backend tests use `unittest` and generate tiny ffmpeg clips; they do not touch real media. Frontend logic tests use `node --test`.
