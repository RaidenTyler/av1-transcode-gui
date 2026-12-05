# Example user systemd units

These are optional examples for keeping the transcode worker, analysis worker and API running in the background.
They assume the repo is cloned at `~/media-transcode-gui` with a `.venv` created as described in the main README. Edit the paths if yours differ.

```bash
mkdir -p ~/.config/systemd/user
cp docs/systemd/*.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now media-transcode-gui-worker media-transcode-gui-analysis-worker media-transcode-gui-api
```

The API binds to `127.0.0.1` only. The UI is the Vite dev server (`cd frontend && npm run dev`), which also binds to `127.0.0.1`.

Restart the API freely; it does not interrupt running transcodes or analysis. Restart a worker only when you intend to stop or recover its queue.
