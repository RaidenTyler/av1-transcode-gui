import {
  LoaderCircle,
  Pause,
  Play,
  RefreshCcw,
  SlidersHorizontal,
  Square,
  Trash2,
} from "lucide-react";
import {
  basename,
  formatPercent,
} from "./mediaFormat.js";
import {
  TERMINAL_JOB_STATUSES,
  formatJobStatus,
  formatPresetLabel,
  formatStatusLabel,
  isActiveRunStatus,
} from "./runStatus.js";
import { analysisStatusText } from "./analysisComponents.jsx";

export function getItemRunState(sourcePath, currentRun, completedPaths) {
  if (currentRun && isActiveRunStatus(currentRun.status)) {
    const runJobs = (currentRun.jobs ?? []).filter((job) => job.source_path === sourcePath);
    if (runJobs.some((job) => job.status === "running")) {
      return "running";
    }
    if (runJobs.some((job) => job.status === "queued")) {
      return "waiting";
    }
    if (runJobs.some((job) => job.status === "failed")) {
      return "failed";
    }
    if (runJobs.some((job) => job.status === "success")) {
      return "done";
    }
  }
  if (completedPaths.has(sourcePath)) {
    return "done";
  }
  return "ready";
}

export function activeRunJobForPath(currentRun, sourcePath) {
  if (!currentRun || !isActiveRunStatus(currentRun.status)) {
    return null;
  }
  return (currentRun.jobs ?? []).find((job) => job.source_path === sourcePath && !TERMINAL_JOB_STATUSES.has(job.status)) ?? null;
}

export function ItemRunControl({ runState, disabled, onStart, label }) {
  if (runState === "done") {
    return (
      <button
        className="row-action start-action done"
        type="button"
        onClick={onStart}
        disabled={disabled}
        title={`Run ${label} again`}
      >
        <Play size={14} />
        Run Again
      </button>
    );
  }
  if (runState === "running") {
    return <span className="run-status running">Running</span>;
  }
  if (runState === "waiting") {
    return <span className="run-status waiting">Waiting</span>;
  }
  if (runState === "failed") {
    return (
      <button
        className="row-action start-action failed"
        type="button"
        onClick={onStart}
        disabled={disabled}
        title={`Retry ${label}`}
      >
        <Play size={14} />
        Retry
      </button>
    );
  }
  return (
    <button
      className="row-action start-action"
      type="button"
      onClick={onStart}
      disabled={disabled}
      title={`Start ${label}`}
    >
      <Play size={14} />
      Start
    </button>
  );
}

export function DetectedActions({
  itemCount,
  convertCount,
  jobCount,
  pendingJobCount,
  planBlocked,
  planImpactLabel,
  running,
  busy,
  analyzeDetected,
  reanalyzeSelected,
  reanalyzeAllDetected,
  startAll,
  startSelected,
  clearDetected,
  selectedAnalysisCount,
  selectedStartCount,
  pendingManualAnalysisCount,
  analysisResult,
  analysisStale,
  preset,
  analysisProgress,
  analysisRunning,
  analysisCanceling,
  analysisPauseAfterCurrent,
  analysisQueuePaused,
  pauseAnalysisAfterCurrent,
  resumeAnalysisQueue,
  cancelAnalysis,
}) {
  if (!itemCount) {
    return null;
  }

  const hasAnalysis = Boolean(analysisResult);
  const activeAnalysis = Object.entries(analysisProgress ?? {}).find(([, progress]) => progress.active);
  const canStartSelected = !planBlocked && !analysisStale && selectedStartCount > 0;
  const canStartAll = !planBlocked && !analysisStale && jobCount > 0 && pendingJobCount >= 1;
  const readyLabel = pendingJobCount === 1
    ? "1 file ready"
    : `${pendingJobCount} files ready`;
  const readyWithImpact = planImpactLabel
    ? `${readyLabel} · ${planImpactLabel}`
    : readyLabel;
  const statusText = analysisRunning && activeAnalysis
    ? [
        analysisStatusText(activeAnalysis[0], activeAnalysis[1]),
        pendingManualAnalysisCount ? `${pendingManualAnalysisCount} queued next` : "",
      ].filter(Boolean).join(" · ")
    : analysisRunning
      ? [
          analysisPauseAfterCurrent ? "Pausing after current file" : "Preparing analysis",
          pendingManualAnalysisCount ? `${pendingManualAnalysisCount} queued next` : "",
        ].filter(Boolean).join(" · ")
      : pendingManualAnalysisCount
      ? [
          `${pendingManualAnalysisCount} queued for analysis`,
          analysisQueuePaused ? "Paused" : "",
        ].filter(Boolean).join(" · ")
      : planBlocked
    ? "Choose an output folder before starting"
    : analysisStale
      ? `Analysis was for ${formatPresetLabel(analysisResult?.preset)}; re-analyze for ${formatPresetLabel(preset)}`
    : running
      ? "Queue running; Start adds new jobs to the current queue"
    : !jobCount && hasAnalysis
      ? "No recommended jobs to start"
      : !jobCount
        ? "Preparing transcode plan"
        : readyWithImpact;

  return (
    <div className="detected-actions">
      <span>{statusText}</span>
      <div className="detected-action-buttons">
        <button
          className="ghost-action"
          type="button"
          onClick={analyzeDetected}
          disabled={busy === "scan" || busy === "run" || analysisRunning || !convertCount}
        >
          <SlidersHorizontal size={17} />
          {analysisRunning ? "Analyzing" : "Analyze Missing"}
        </button>
        {analysisRunning ? (
          <button
            className="ghost-action"
            type="button"
            onClick={pauseAnalysisAfterCurrent}
            disabled={analysisCanceling || analysisPauseAfterCurrent}
          >
            {analysisPauseAfterCurrent ? <LoaderCircle className="spin" size={17} /> : <Pause size={17} />}
            {analysisPauseAfterCurrent ? "Pausing After Current" : "Pause After Current"}
          </button>
        ) : null}
        {analysisRunning && analysisPauseAfterCurrent ? (
          <button
            className="ghost-action"
            type="button"
            onClick={resumeAnalysisQueue}
            disabled={analysisCanceling}
          >
            <Play size={17} />
            Keep Going
          </button>
        ) : null}
        {analysisRunning ? (
          <button
            className="ghost-action danger-action"
            type="button"
            onClick={cancelAnalysis}
            disabled={analysisCanceling}
          >
            {analysisCanceling ? <LoaderCircle className="spin" size={17} /> : <Square size={17} />}
            {analysisCanceling ? "Canceling" : "Cancel Analysis"}
          </button>
        ) : null}
        {!analysisRunning && analysisQueuePaused ? (
          <button
            className="ghost-action"
            type="button"
            onClick={pendingManualAnalysisCount ? resumeAnalysisQueue : analyzeDetected}
          >
            <Play size={17} />
            Resume Analysis
          </button>
        ) : null}
        <button
          className="ghost-action"
          type="button"
          onClick={reanalyzeSelected}
          disabled={busy === "scan" || busy === "run" || !selectedAnalysisCount}
        >
          <SlidersHorizontal size={17} />
          Re-analyze Selected{selectedAnalysisCount ? ` (${selectedAnalysisCount})` : ""}
        </button>
        <button
          className="ghost-action"
          type="button"
          onClick={reanalyzeAllDetected}
          disabled={busy === "scan" || busy === "run" || !convertCount}
        >
          <SlidersHorizontal size={17} />
          Re-analyze All
        </button>
        <button
          className="ghost-action danger-action"
          type="button"
          onClick={clearDetected}
          disabled={busy === "scan" || busy === "run" || analysisRunning}
        >
          <Trash2 size={17} />
          Clear List
        </button>
        {canStartSelected ? (
          <button
            className="primary-action"
            type="button"
            onClick={startSelected}
            disabled={busy === "run"}
          >
            <Play size={17} />
            Start Selected ({selectedStartCount})
          </button>
        ) : null}
        {canStartAll ? (
          <button
            className="primary-action"
            type="button"
            onClick={startAll}
            disabled={busy === "run"}
          >
            <Play size={17} />
            {pendingJobCount === 1 ? "Start" : `Start All (${pendingJobCount})`}
          </button>
        ) : null}
      </div>
    </div>
  );
}

export function QueuePanel({ run, controlRun, removeQueuedJob, busy }) {
  const running = run && isActiveRunStatus(run.status);
  if (!running) {
    return null;
  }

  const activeRows = (run.jobs ?? []).filter((job) => !TERMINAL_JOB_STATUSES.has(job.status));
  const rows = activeRows.slice(0, 8);
  const hiddenRowCount = Math.max(0, activeRows.length - rows.length);
  const paused = run.status === "paused";
  const canceling = run.status === "canceling";
  const supportsPauseAfterCurrent = Object.hasOwn(run, "pause_after_current");
  const pauseAfterCurrent = Boolean(run.pause_after_current);
  const queueMeta = queueSummaryMeta(run);

  return (
    <section className="queue-panel" aria-label="Transcoding">
      <div className="post-run-section-header">
        <div className="panel-title">
          <Play size={18} />
          <h2>Transcoding</h2>
        </div>
        <span className="post-run-meta">
          {pauseAfterCurrent ? `Pausing after current · ${queueMeta}` : queueMeta}
        </span>
      </div>
      <div className="progress-shell">
        <div className="progress-bar" style={{ width: `${run.progress_percent ?? 0}%` }} />
      </div>
      {rows.length ? (
        <div className="mini-table">
          <div className="mini-row mini-row-head">
            <span>File</span>
            <span>Status</span>
            <span>Progress</span>
            <span></span>
          </div>
          {rows.map((row) => (
            <div className="mini-row" key={row.job_id ?? row.id}>
              <span>{basename(row.source_path)}</span>
              <span>{paused && row.status === "running" ? "Paused" : formatJobStatus(row)}</span>
              <span>{formatRunProgress(row)}</span>
              <span className="mini-row-actions">
                {row.status === "queued" ? (
                  <button
                    className="row-action icon-only danger-icon"
                    type="button"
                    onClick={() => removeQueuedJob(row)}
                    disabled={busy === `remove-queue-${row.job_id}`}
                    title="Remove from queue"
                  >
                    {busy === `remove-queue-${row.job_id}` ? (
                      <LoaderCircle className="spin" size={14} />
                    ) : (
                      <Trash2 size={14} />
                    )}
                  </button>
                ) : null}
              </span>
            </div>
          ))}
          {hiddenRowCount ? (
            <div className="mini-row queue-more-row">
              <span>{hiddenRowCount} more waiting</span>
              <span></span>
              <span></span>
              <span></span>
            </div>
          ) : null}
        </div>
      ) : (
        <div className="queue-idle">Waiting for jobs</div>
      )}
      <div className="button-row">
        {supportsPauseAfterCurrent ? (
          <button
            className="ghost-action"
            type="button"
            onClick={() => controlRun("pause-after-current")}
            disabled={
              paused
              || canceling
              || pauseAfterCurrent
              || busy === "run-control-pause-after-current"
            }
          >
            {busy === "run-control-pause-after-current" ? (
              <LoaderCircle className="spin" size={17} />
            ) : (
              <Pause size={17} />
            )}
            {pauseAfterCurrent ? "Pausing After Current" : "Pause After Current"}
          </button>
        ) : null}
        <button
          className="ghost-action"
          type="button"
          onClick={() => controlRun("pause")}
          disabled={paused || canceling || busy === "run-control-pause"}
        >
          {busy === "run-control-pause" ? <LoaderCircle className="spin" size={17} /> : <Pause size={17} />}
          {paused ? "Paused" : "Pause"}
        </button>
        <button
          className="ghost-action"
          type="button"
          onClick={() => controlRun("resume")}
          disabled={(!paused && !pauseAfterCurrent) || canceling || busy === "run-control-resume"}
        >
          {busy === "run-control-resume" ? <LoaderCircle className="spin" size={17} /> : <RefreshCcw size={17} />}
          {pauseAfterCurrent && !paused ? "Keep Going" : "Resume"}
        </button>
        <button
          className="danger-action"
          type="button"
          onClick={() => controlRun("cancel")}
          disabled={canceling || busy === "run-control-cancel"}
        >
          {busy === "run-control-cancel" ? <LoaderCircle className="spin" size={17} /> : <Square size={17} />}
          {canceling ? "Canceling" : "Cancel"}
        </button>
      </div>
    </section>
  );
}

function formatRunProgress(row) {
  if (row.status !== "running") {
    return formatPercent(row.progress_percent);
  }
  const parts = [];
  if (row.progress_indeterminate) {
    parts.push("Running");
  } else {
    parts.push(formatPercent(row.progress_percent));
  }
  const speed = Number(row.progress_speed);
  if (Number.isFinite(speed) && speed > 0) {
    parts.push(`${speed.toFixed(speed >= 10 ? 1 : 2)}x`);
  }
  const eta = Number(row.progress_eta_seconds);
  if (Number.isFinite(eta) && eta > 0) {
    parts.push(`~${formatEta(eta)} left`);
  }
  return parts.join(" · ");
}

function formatEta(seconds) {
  const rounded = Math.max(1, Math.round(seconds));
  if (rounded < 60) {
    return `${rounded} sec`;
  }
  const minutes = Math.round(rounded / 60);
  if (minutes < 90) {
    return `${minutes} min`;
  }
  const hours = Math.floor(minutes / 60);
  const remainder = minutes % 60;
  return remainder ? `${hours} hr ${remainder} min` : `${hours} hr`;
}

function queueSummaryMeta(run) {
  const jobs = run.jobs ?? [];
  const total = jobs.length;
  const queued = jobs.filter((job) => job.status === "queued").length;
  const running = jobs.filter((job) => job.status === "running").length;
  const success = jobs.filter((job) => job.status === "success").length;
  const failed = jobs.filter((job) => job.status === "failed").length;
  const canceled = jobs.filter((job) => job.status === "canceled").length;
  const remaining = queued + running;
  const parts = [
    `${formatStatusLabel(run.status)} · ${total} total`,
    `${remaining} remaining`,
    success ? `${success} done` : "",
    failed ? `${failed} failed` : "",
    canceled ? `${canceled} canceled` : "",
  ].filter(Boolean);
  return parts.join(" · ");
}
