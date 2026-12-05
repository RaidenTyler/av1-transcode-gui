export const ACTIVE_RUN_STATUSES = new Set(["queued", "running", "paused", "canceling"]);
export const TERMINAL_JOB_STATUSES = new Set(["success", "failed", "canceled"]);

export function formatStatusLabel(status) {
  if (!status) {
    return "";
  }
  return String(status)
    .split("_")
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(" ");
}

export function isActiveRunStatus(status) {
  return ACTIVE_RUN_STATUSES.has(status);
}

export function isWorkerManagedActiveRun(run) {
  if (!run || !isActiveRunStatus(run.status)) {
    return false;
  }
  return run.worker_managed !== false;
}

export function successSourcePathSet(run) {
  return new Set(
    (run?.jobs ?? [])
      .filter((job) => job.status === "success" && job.source_path)
      .map((job) => job.source_path),
  );
}

export function runControlMessage(action, status) {
  if (action === "pause-after-current") {
    return status === "paused" ? "Paused before next transcode" : "Will pause after current transcode";
  }
  if (action === "pause") {
    return status === "paused" ? "Queue paused" : "Pause requested";
  }
  if (action === "resume") {
    return status === "running" ? "Queue resumed" : "Resume requested";
  }
  if (action === "cancel") {
    return status === "canceling" ? "Canceling queue" : "Cancel requested";
  }
  return `${formatStatusLabel(action)} requested`;
}

export function formatPresetLabel(preset) {
  if (!preset) {
    return "";
  }
  const labels = {
    efficient: "Efficient",
    balanced: "Balanced",
    quality: "Quality",
  };
  return labels[preset] ?? formatStatusLabel(preset);
}

export function formatJobStatus(row) {
  if (row.status) {
    return formatStatusLabel(row.status);
  }
  if (row.preset) {
    return formatPresetLabel(row.preset);
  }
  return "-";
}
