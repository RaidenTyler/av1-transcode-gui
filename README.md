# Media Transcode GUI

A local, scan-first batch transcoder for shrinking video files with AV1 (NVENC). It has a web GUI and a command-line interface, and it runs only on your own machine.

![Media Transcode GUI after Scan and Analyze on three demo clips](docs/screenshot.png)

*Scan and Analyze on three short excerpts of Big Buck Bunny (see [Credits](#credits)). Each row lists the tested CQ levels with estimated output size, space saved and VMAF, and highlights the suggested level. A fourth file in the folder was already HEVC and was filtered out.*

The workflow: scan a folder, see what would happen, test quality on short samples, and only then queue the real work. An original is never replaced until the new file passes the checks listed under Safety rules.

## Features

- **Folder preview** - scan files or folders (optionally recursive) for `.mkv`, `.mp4`, `.mov`, `.wmv` and `.avi`, with filters, then queue what you want from the preview. Files that are already HEVC are skipped by default.
- **Analyze** - samples a few short windows of each file, encodes them at several quality (CQ) levels, and scores them with VMAF. For each file it shows the tested levels (aiming at average VMAF of roughly 94, 92, 90 and 88+) with estimated output size, space saved and VMAF, and suggests one. Files that would not shrink are marked **Not worth**. You can also enter your own CQ and test it, and preview any tested level as a side-by-side or A/B loop comparison.
- **Queue** - one ffmpeg job at a time with per-row Start, Start Selected, append-to-running-queue, progress, pause, resume and cancel. Workers are separate processes, so restarting the API or UI does not kill a running transcode.
- **History** - every run is recorded with output size, savings, validation result and a log you can open. Session state (queue, settings, preview) survives a page refresh.
- **Replace with checks** - see the safety rules below.

## Safety rules

- Scan before plan or run. The UI never builds shell commands.
- By default the new file is written *beside* the original as `name.av1.ext` (a numeric suffix is added if the name is taken). An output-folder mode keeps the original and mirrors the folder structure.
- Replacing an original only happens from History, either by clicking **Replace Original** or, if you turn it on, with **Auto-replace eligible outputs**. Before replacing, the backend re-checks that:
  - the original still exists;
  - the output exists and ffprobe validates it as AV1 or HEVC;
  - the output saves at least 20% against the original's current size.
- Before encoding, a job refuses to run if its source file is missing, empty, or a different size than when it was planned.
- Cleanup only accepts a history row identity (`run_id`, `job_id` and that row's original and output paths), never an arbitrary path.
- `.wmv` and `.avi` originals are replaced by an `.mp4`.
- Output-folder runs never offer a destructive cleanup.
- The only thing deleted without that review is a zero-byte output left by a failed encoder attempt that this app created.
- Setting `MEDIA_TRANSCODE_PROTECT_LIBRARY=1` blocks cleanup on paths containing a protected marker (default: a folder named `Protected Library`; override with `MEDIA_TRANSCODE_PROTECTED_PATH_MARKERS`, pipe-separated).
- The API and the dev UI bind to `127.0.0.1`. There is no authentication, so do not expose them to a network.

This tool can delete originals when you tell it to. Try it on copies first and keep backups of anything you care about.

## Requirements

- Linux
- `ffmpeg` and `ffprobe` on `PATH`, with the `av1_nvenc` encoder and the `libvmaf` filter (check with `ffmpeg -encoders | grep av1_nvenc` and `ffmpeg -filters | grep libvmaf`)
- An NVIDIA GPU with AV1 encoding (RTX 40 series or newer) and a current driver
- Python 3.11+ and [uv](https://docs.astral.sh/uv/) (or pip)
- Node.js and npm (for the web UI)
- Optional: `kdialog` or `zenity` for the Add Files / Add Folder dialogs (you can always type a path instead), and `xdg-open` for the open-file buttons

## Install

```bash
git clone <this repository> media-transcode-gui
cd media-transcode-gui

uv venv
uv pip install -e ".[api]"

cd frontend
npm install
```

## Usage

### GUI

Start the worker, analysis worker, API and UI together:

```bash
PYTHONPATH=src .venv/bin/python -m media_transcode_gui.dev start
```

Then open <http://127.0.0.1:5173>. The API runs on `127.0.0.1:8765`. Press Ctrl+C to stop everything. Check status from another shell with `PYTHONPATH=src .venv/bin/python -m media_transcode_gui.dev status`.

To keep the services running in the background, see the example user units in [`docs/systemd/`](docs/systemd/).

Typical flow: pick a folder, **Scan**, **Analyze**, review the recommended CQ and compare previews, queue the files, **Start**, then review results in **History**.

App state (history, session, logs, scan cache, analysis decisions and the queue databases) is stored in `~/.local/state/media-transcode-gui/`. Set `MEDIA_TRANSCODE_STATE_DIR` to use another location, for example a temporary directory for a trial run.

### CLI

The entry point is `media-transcode` (or `python -m media_transcode_gui.cli`). All commands print JSON.

```bash
# Offline scan, no API needed
media-transcode scan /path/to/videos --include-subfolders > scan.json

# With the stack running (see GUI above): queue adaptive analysis, check status
media-transcode analyze /path/to/videos --preset efficient --wait
media-transcode status

# Recorded runs, and manual replace of one eligible output
media-transcode history
media-transcode cleanup --run-id <run-id> --job-id <job-id>
```

`plan` and `run` are available for scripting: `media-transcode plan --scan-json scan.json --preset balanced --output-mode beside_original > plan.json`, then `media-transcode run --plan-json plan.json --encoder av1_nvenc`. A plan only contains files that have an analysis recommendation or a chosen CQ, so a plan built straight from a bare scan lists every file as "Analyze or choose a CQ before starting". Analysis results come from the GUI or API, so for day-to-day use the GUI is the main path.

Run `media-transcode <command> --help` for all options. `status` and `analyze` use `http://127.0.0.1:8765` unless you pass `--api-base` or set `MEDIA_TRANSCODE_API`.

## Tests

```bash
PYTHONPATH=src .venv/bin/python -m unittest discover -s tests
cd frontend && npm test && npm run build
```

The tests use mocks and a few tiny ffmpeg-generated clips; they do not touch your media.

## Limitations

- Linux only. There is no Windows or macOS support.
- Encoding needs an NVIDIA GPU with NVENC. AV1 needs RTX 40 series or newer. HEVC NVENC and software x265 are accepted by the backend, but the normal UI path is AV1/NVENC.
- Single user, single machine. No authentication, no hosted mode, no watch folders, no scheduler, no distributed workers.
- Video only. No audio or subtitle cleanup and no arbitrary ffmpeg flag editor.
- The UI is run with the Vite dev server; there is no production bundle served by the backend.
- Analysis can take a while on long files, because it encodes and scores several samples at several quality levels.

## Documentation

- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) - how the processes and modules fit together
- [`docs/systemd/`](docs/systemd/) - example user service units

## License

MIT. See [LICENSE](LICENSE).

## Credits

The demo clips in the screenshot are short excerpts of *Big Buck Bunny*, cut from the official 720p H.264 release. One excerpt was re-encoded to HEVC to show how already-HEVC files are filtered out.

(c) copyright 2008, Blender Foundation / www.bigbuckbunny.org. Licensed under [CC BY 3.0](https://creativecommons.org/licenses/by/3.0/).
