import { useState } from "react";
import {
  FolderOpen,
  ListChecks,
  LoaderCircle,
  Trash2,
  XCircle,
} from "lucide-react";
import { CheckboxLabel } from "./uiComponents.jsx";
import {
  basename,
  formatBytes,
  formatDateTime,
  formatPercent,
  formatSignedBytes,
} from "./mediaFormat.js";
import {
  ANALYSIS_ENCODER,
  formatLogQuality,
  formatLogSavings,
  formatLogVmaf,
} from "./analysisComponents.jsx";
import { formatStatusLabel } from "./runStatus.js";

const HISTORY_LIMIT = 8;

export function ActivityPanel({
  runs,
  onShowAllHistory,
  autoReplaceHistory,
  setAutoReplaceHistory,
  cleanupJob,
  deleteOutputJob,
  removeHistoryItem,
  clearHistory,
  busy,
  openPath,
}) {
  const [showAllHistory, setShowAllHistory] = useState(false);
  const [showTranscodeLog, setShowTranscodeLog] = useState(false);
  const logJobs = transcodeLogJobs(runs);
  const savedJobs = historyJobs(runs);
  const totalSaved = savedJobs.reduce((sum, job) => sum + (Number(job.savings_bytes) || 0), 0);
  const pendingCleanupCount = savedJobs.filter((job) => job.cleanup_state === "review_pending").length;
  const historyTruncated = savedJobs.length > HISTORY_LIMIT;
  const visibleHistoryJobs = showAllHistory ? savedJobs : savedJobs.slice(0, HISTORY_LIMIT);
  const historyHeaderMeta = showAllHistory || !historyTruncated
    ? `Saved ${formatBytes(totalSaved)} · ${savedJobs.length} Files`
    : `Saved ${formatBytes(totalSaved)} · ${HISTORY_LIMIT} of ${savedJobs.length} Files`;
  const headerMeta = pendingCleanupCount
    ? `${historyHeaderMeta} · ${pendingCleanupCount} Pending Cleanup`
    : historyHeaderMeta;

  return (
    <section className="activity-panel" aria-label="History">
      <div className="panel-header activity-header">
        <div className="panel-title">
          <ListChecks size={18} />
          <h2>History</h2>
        </div>
        <div className="activity-header-meta">
          <span>{headerMeta}</span>
          <div className="history-header-actions">
            <CheckboxLabel
              checked={autoReplaceHistory}
              title="Auto-replace eligible outputs"
              onChange={(event) => {
                const checked = event.target.checked;
                if (checked) {
                  const countText = pendingCleanupCount
                    ? `${pendingCleanupCount} pending output${pendingCleanupCount === 1 ? "" : "s"}`
                    : "future eligible outputs";
                  const okay = window.confirm(
                    `Enable auto-replace for ${countText}? Eligible outputs can replace originals automatically after validation and savings checks.`,
                  );
                  if (!okay) {
                    return;
                  }
                }
                setAutoReplaceHistory(checked);
              }}
            />
            <button
              className="ghost-action small"
              type="button"
              onClick={() => setShowTranscodeLog(true)}
            >
              <ListChecks size={14} />
              Log
            </button>
            {historyTruncated || onShowAllHistory ? (
              <button
                className="ghost-action small"
                type="button"
                onClick={() => {
                  if (showAllHistory) {
                    setShowAllHistory(false);
                    return;
                  }
                  setShowAllHistory(true);
                  if (onShowAllHistory) {
                    onShowAllHistory();
                  }
                }}
              >
                {showAllHistory ? "Show Recent" : "View All History"}
              </button>
            ) : null}
            {runs.length ? (
              <button
                className="ghost-action small"
                type="button"
                onClick={clearHistory}
                disabled={busy === "clear-history"}
              >
                Clear All
              </button>
            ) : null}
          </div>
        </div>
      </div>
      <SavingsHistoryPanel
        jobs={visibleHistoryJobs}
        expanded={showAllHistory && historyTruncated}
        openPath={openPath}
        cleanupJob={cleanupJob}
        deleteOutputJob={deleteOutputJob}
        removeHistoryItem={removeHistoryItem}
        busy={busy}
      />
      {showTranscodeLog ? (
        <TranscodeLogDialog jobs={logJobs} onClose={() => setShowTranscodeLog(false)} />
      ) : null}
    </section>
  );
}

/** Merge a polled/active run into history without a full /history reload. */
export function upsertRunInHistory(runs, run) {
  if (!run?.id) {
    return runs ?? [];
  }
  const existing = Array.isArray(runs) ? runs : [];
  const index = existing.findIndex((item) => item.id === run.id);
  if (index === -1) {
    return [run, ...existing];
  }
  const next = existing.slice();
  next[index] = run;
  return next;
}

export function historyJobIdentity(job) {
  return {
    run_id: job.run_id,
    job_id: job.job_id,
    source_path: job.source_path,
    output_path: job.output_path,
  };
}

export function applyCleanupResultToRuns(runs, result) {
  return runs.map((run) => {
    if (run.id !== result.run_id) {
      return run;
    }
    return {
      ...run,
      jobs: (run.jobs ?? []).map((job) => {
        if (!cleanupResultMatchesJob(job, result)) {
          return job;
        }
        return {
          ...job,
          cleanup_state: result.cleanup_state ?? (result.allowed ? "cleaned" : "refused"),
          cleanup_result: result.reason,
          reason: result.reason,
          output_path: result.output_path || job.output_path,
        };
      }),
    };
  });
}

export function cleanupActionForJob(job) {
  return job?.can_replace_original ? "replace" : null;
}

export function deleteOutputAvailableForJob(job) {
  return Boolean(job?.can_delete_output);
}

function SavingsHistoryPanel({
  jobs,
  expanded = false,
  openPath,
  cleanupJob,
  deleteOutputJob,
  removeHistoryItem,
  busy,
}) {
  return (
    <div className={`activity-body${expanded ? " activity-body-expanded" : ""}`}>
      <div className="mini-table">
        {jobs.length ? (
          jobs.map((job, index) => (
            <HistoryJobRow
              key={activityJobKey(job, index, "history")}
              job={job}
              busy={busy}
              openPath={openPath}
              cleanupJob={cleanupJob}
              deleteOutputJob={deleteOutputJob}
              removeHistoryItem={removeHistoryItem}
            />
          ))
        ) : (
          <div className="empty-list">No Successful Transcodes Yet</div>
        )}
      </div>
    </div>
  );
}

function HistoryJobRow({ job, busy, openPath, cleanupJob, deleteOutputJob, removeHistoryItem }) {
  const removeBusy = busy === historyBusyKey("remove-history", job);
  const operatorLabel = job.operator_message?.label
    || (job.cleanup_state === "not_enough_savings" ? "Not enough savings" : null)
    || (job.cleanup_state === "cleaned" ? null : null);
  return (
    <ActivityRow
      sourceName={basename(job.source_path)}
      outputName={basename(job.output_path)}
      inputSize={job.original_size_bytes}
      outputSize={job.output_size_bytes}
      savedBytes={job.savings_bytes}
      savingsRatio={job.savings_ratio}
      statusNote={operatorLabel}
      onInputOpen={() => openPath("open_file", job.source_path)}
      onInputFolder={() => openPath("open_folder", job.source_path)}
      onOutputOpen={() => openPath("open_file", job.output_path)}
      onOutputFolder={() => openPath("reveal_output", job.output_path)}
    >
      <HistoryCleanupActions
        job={job}
        busy={busy}
        onCleanup={() => cleanupJob(job)}
        onDelete={() => deleteOutputJob(job)}
      />
      <button
        className="row-action icon-only history-remove"
        type="button"
        onClick={() => removeHistoryItem(job)}
        disabled={removeBusy}
        title="Remove from history"
      >
        {removeBusy ? <LoaderCircle className="spin" size={15} /> : <XCircle size={15} />}
      </button>
    </ActivityRow>
  );
}

function TranscodeLogDialog({ jobs, onClose }) {
  const totalSaved = jobs.reduce((sum, job) => sum + (Number(job.savings_bytes) || 0), 0);
  return (
    <div className="dialog-backdrop" role="presentation" onClick={onClose}>
      <section
        className="transcode-log-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="transcode-log-title"
        onClick={(event) => event.stopPropagation()}
      >
        <div className="log-viewer-header">
          <div>
            <h2 id="transcode-log-title">Transcode Log</h2>
            <span>{jobs.length} jobs · {formatBytes(totalSaved)} saved</span>
          </div>
          <button className="row-action icon-only" type="button" onClick={onClose} title="Close log">
            <XCircle size={16} />
          </button>
        </div>
        <div className="transcode-log-body">
          {jobs.length ? (
            <div className="transcode-log-table">
              <div className="transcode-log-row transcode-log-head">
                <span>Date</span>
                <span>File</span>
                <span>CQ</span>
                <span>VMAF</span>
                <span>Size</span>
                <span>Saved</span>
                <span>Result</span>
              </div>
              {jobs.map((job, index) => {
                const candidate = historyAnalysisCandidate(job);
                const estimatedSize = job.estimated_output_size_bytes ?? candidate?.estimated_output_size_bytes;
                const actualSize = job.output_size_bytes;
                const delta = estimatedSize !== null && estimatedSize !== undefined
                  && actualSize !== null && actualSize !== undefined
                  ? Number(actualSize) - Number(estimatedSize)
                  : null;
                return (
                  <div className="transcode-log-row" key={activityJobKey(job, index, "transcode-log")}>
                    <span className="log-date" title={job.ended_at || job.run_completed_at || job.run_created_at}>
                      {formatDateTime(job.ended_at || job.run_completed_at || job.run_created_at)}
                    </span>
                    <span className="log-file" title={job.source_path}>{basename(job.source_path)}</span>
                    <span className="log-cq">{formatLogQuality(job)}</span>
                    <span className="log-vmaf">{formatLogVmaf(candidate)}</span>
                    <span className="log-size-cell">
                      <span>{formatBytes(estimatedSize)} est</span>
                      <span>{formatBytes(actualSize)} actual{delta === null ? "" : ` (${formatSignedBytes(delta)})`}</span>
                    </span>
                    <span>{formatLogSavings(job, candidate)}</span>
                    <span className={`log-result ${job.status === "success" ? "success" : job.status === "failed" ? "failed" : ""}`}>
                      {formatStatusLabel(job.status)}
                    </span>
                  </div>
                );
              })}
            </div>
          ) : (
            <div className="empty-list">No transcode history yet</div>
          )}
        </div>
      </section>
    </div>
  );
}

function CleanupActionButton({ job, busy, onCleanup }) {
  return (
    <button
      className="danger-action small cleanup-action"
      type="button"
      onClick={onCleanup}
      disabled={busy === historyBusyKey("cleanup", job)}
      title="Replace original with validated transcode"
    >
      Replace Original
    </button>
  );
}

function DeleteOutputButton({ job, busy, onDelete }) {
  return (
    <button
      className="danger-action small cleanup-action"
      type="button"
      onClick={onDelete}
      disabled={busy === historyBusyKey("delete-output", job)}
      title="Delete generated output file"
    >
      <Trash2 size={14} />
      Delete Output
    </button>
  );
}

function HistoryCleanupActions({ job, busy, onCleanup, onDelete }) {
  const cleanupAction = cleanupActionForJob(job);
  const unavailableReason = cleanupUnavailableReason(job);
  const deleteAvailable = deleteOutputAvailableForJob(job);
  return (
    <>
      {cleanupAction ? (
        <CleanupActionButton job={job} busy={busy} onCleanup={onCleanup} />
      ) : null}
      {!cleanupAction && unavailableReason ? (
        <span className="cleanup-note" title={unavailableReason}>
          {unavailableReason}
        </span>
      ) : null}
      {deleteAvailable ? (
        <DeleteOutputButton job={job} busy={busy} onDelete={onDelete} />
      ) : null}
    </>
  );
}

function ActivityRow({
  sourceName,
  outputName,
  inputSize,
  outputSize,
  savedBytes,
  savingsRatio,
  statusNote,
  onInputOpen,
  onInputFolder,
  onOutputOpen,
  onOutputFolder,
  children,
}) {
  const percentText =
    savingsRatio === null || savingsRatio === undefined ? null : formatPercent(savingsRatio * 100);
  const savingsBytesText =
    savedBytes === null || savedBytes === undefined ? null : formatBytes(savedBytes);
  const hasSavings = Boolean(savingsBytesText || percentText);
  const savingsClass = Number(savedBytes) < 0 ? " negative" : "";

  return (
    <div className="activity-row">
      <div className="activity-flow">
        <ActivityFileSide
          name={sourceName}
          size={inputSize}
          onOpen={onInputOpen}
          onFolder={onInputFolder}
        />
        <span className="activity-connector" aria-hidden="true">
          →
        </span>
        <ActivityFileSide
          name={outputName}
          size={outputSize}
          onOpen={onOutputOpen}
          onFolder={onOutputFolder}
          output
        />
      </div>
      <div className="activity-savings">
        {statusNote ? <span className="activity-status-note">{statusNote}</span> : null}
        {hasSavings ? (
          <span className={`savings-label${savingsClass}`}>
            <span className="savings-prefix">Saved</span>
            {savingsBytesText ? <span className="savings-bytes">{savingsBytesText}</span> : null}
            {percentText ? (
              <span className="savings-percent">
                {savingsBytesText ? " " : ""}({percentText})
              </span>
            ) : null}
          </span>
        ) : null}
      </div>
      <div className="activity-actions">{children}</div>
    </div>
  );
}

function ActivityFileSide({ name, size, onOpen, onFolder, output = false }) {
  return (
    <div className={`activity-side${output ? " output-side" : ""}`}>
      <button className="file-label" type="button" onClick={onOpen} title={name}>
        <span className="file-name">{name}</span>
        <span className="file-size">({formatBytes(size)})</span>
      </button>
      <button className="row-action icon-only" type="button" onClick={onFolder} title="Open folder">
        <FolderOpen size={14} />
      </button>
    </div>
  );
}

function activityJobKey(job, index, scope) {
  return [
    scope,
    job.run_id,
    job.job_id,
    job.source_path,
    job.output_path,
    index,
  ].filter(Boolean).join("|");
}

export function historyBusyKey(action, job) {
  return [
    action,
    job.run_id,
    job.job_id,
    job.source_path,
    job.output_path,
  ].filter(Boolean).join("|");
}

function cleanupResultMatchesJob(job, result) {
  if (job.job_id !== result.job_id) {
    return false;
  }
  if (result.source_path && job.source_path !== result.source_path) {
    return false;
  }
  return true;
}

function historyJobSortKey(job) {
  const endedAt = job.ended_at ? Date.parse(job.ended_at) : Number.NaN;
  if (Number.isFinite(endedAt)) {
    return endedAt;
  }
  const runCompletedAt = job.run_completed_at ? Date.parse(job.run_completed_at) : Number.NaN;
  if (Number.isFinite(runCompletedAt)) {
    return runCompletedAt;
  }
  const runCreatedAt = job.run_created_at ? Date.parse(job.run_created_at) : 0;
  return Number.isFinite(runCreatedAt) ? runCreatedAt : 0;
}

function transcodeLogJobs(runs) {
  return runs
    .flatMap((run) =>
      (run.jobs ?? []).map((job) => {
        const recommendation = run.settings?.analysis_recommendations?.[job.source_path] ?? null;
        const expanded = {
          ...job,
          run_id: run.id,
          run_created_at: run.created_at,
          run_completed_at: run.completed_at,
          output_mode: job.output_mode ?? run.settings?.output_mode,
          output_names: run.settings?.output_names ?? {},
          analysis_recommendation: recommendation,
        };
        return {
          ...expanded,
          analysis_candidate: historyAnalysisCandidate(expanded),
        };
      }),
    )
    .sort((left, right) => historyJobSortKey(right) - historyJobSortKey(left));
}

function historyJobs(runs) {
  return transcodeLogJobs(runs)
    .filter((job) => job.status === "success" && job.output_size_bytes && !job.hidden_from_history);
}

function historyAnalysisCandidate(job) {
  const recommendation = job?.analysis_recommendation;
  const candidates = Array.isArray(recommendation?.candidates) ? recommendation.candidates : [];
  const quality = Number(job?.quality_value);
  const encoder = String(job?.encoder || ANALYSIS_ENCODER);
  if (!Number.isFinite(quality)) {
    return null;
  }
  return candidates.find(
    (candidate) =>
      Number(candidate?.quality_value) === quality
      && String(candidate?.encoder || ANALYSIS_ENCODER) === encoder,
  ) ?? null;
}

function cleanupUnavailableReason(job) {
  return job?.cleanup_unavailable_reason || "";
}
