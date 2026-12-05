import { useEffect, useState } from "react";
import {
  File,
  FolderOpen,
  LoaderCircle,
  Square,
  Trash2,
} from "lucide-react";

const TABLE_LIST_LIMIT = 50;

export function RadioLabel({ name, checked, title, onChange, disabled = false }) {
  return (
    <label className={`radio-row ${disabled ? "disabled" : ""}`}>
      <input
        type="radio"
        name={name}
        checked={checked}
        onChange={onChange}
        disabled={disabled}
      />
      <span className="radio-dot" />
      <span className="radio-label">{title}</span>
    </label>
  );
}

export function CheckboxLabel({ checked, title, onChange }) {
  return (
    <label className="checkbox-row">
      <input type="checkbox" checked={checked} onChange={onChange} />
      <span className="checkbox-label">{title}</span>
    </label>
  );
}

export function PanelHeader({ icon: Icon, title, meta, titleId }) {
  const headingId = titleId ?? title.toLowerCase().replaceAll(" ", "-");
  return (
    <div className="panel-header">
      <div className="panel-title">
        <Icon size={18} />
        <h2 id={headingId}>{title}</h2>
      </div>
      <span>{meta}</span>
    </div>
  );
}

export function RowActions({ open, folder, remove }) {
  return (
    <span className="row-actions">
      <button className="row-action icon-only" type="button" onClick={open} title="Open file">
        <File size={14} />
      </button>
      <button className="row-action icon-only" type="button" onClick={folder} title="Open folder">
        <FolderOpen size={14} />
      </button>
      {remove ? (
        <button className="row-action icon-only danger-icon" type="button" onClick={remove} title="Remove input">
          <Trash2 size={14} />
        </button>
      ) : null}
    </span>
  );
}

export function useLimitedList(items, resetKey) {
  const [showAll, setShowAll] = useState(false);

  useEffect(() => {
    setShowAll(false);
  }, [resetKey]);

  const needsLimit = items.length > TABLE_LIST_LIMIT;
  const visibleItems = showAll || !needsLimit ? items : items.slice(0, TABLE_LIST_LIMIT);

  return {
    visibleItems,
    showAll,
    setShowAll,
    needsLimit,
    total: items.length,
    limit: TABLE_LIST_LIMIT,
  };
}

export function TableListFooter({ total, limit, showAll, needsLimit, onShowAll, onShowFewer }) {
  if (!needsLimit) {
    return null;
  }

  return (
    <div className="table-list-footer">
      <span>
        {showAll ? `Showing all ${total} items` : `Showing ${limit} of ${total} items`}
      </span>
      <button
        className="ghost-action small"
        type="button"
        onClick={showAll ? onShowFewer : onShowAll}
      >
        {showAll ? "Show fewer" : `Show all ${total}`}
      </button>
    </div>
  );
}

export function StatusStrip({
  message,
  analysisRunning = false,
  analysisCanceling = false,
  cancelAnalysis,
  scanRunning = false,
  cancelScan,
}) {
  if (!message && !analysisRunning && !scanRunning) {
    return null;
  }
  const tone = /fail|error/i.test(message)
    ? "error"
    : /scan|queue/i.test(message)
      ? "attention"
      : "neutral";
  return (
    <div className={`status-strip ${tone}`} role="status">
      <span>{message}</span>
      {analysisRunning ? (
        <button
          className="ghost-action danger-action small status-cancel-action"
          type="button"
          onClick={cancelAnalysis}
          disabled={analysisCanceling}
        >
          {analysisCanceling ? <LoaderCircle className="spin" size={14} /> : <Square size={14} />}
          {analysisCanceling ? "Canceling" : "Cancel Analysis"}
        </button>
      ) : null}
      {scanRunning ? (
        <button
          className="ghost-action danger-action small status-cancel-action"
          type="button"
          onClick={cancelScan}
        >
          <Square size={14} />
          Cancel Scan
        </button>
      ) : null}
    </div>
  );
}

export function ScanProgressBar({ progress }) {
  if (!progress) {
    return null;
  }
  if (progress.phase === "finalizing") {
    return (
      <div className="scan-progress-row" role="progressbar" aria-label="Finishing scan">
        <div className="scan-progress-shell">
          <div className="scan-progress-bar indeterminate" />
        </div>
        <span className="scan-progress-label">Finishing scan...</span>
      </div>
    );
  }
  if (!progress.total) {
    const count = Number(progress.done);
    const label = Number.isFinite(count) && count > 0
      ? `${progress.phase === "discovering" ? "Found" : "Scanning"} ${count} files...`
      : "Scanning...";
    return (
      <div className="scan-progress-row" role="progressbar" aria-label="Scanning">
        <div className="scan-progress-shell">
          <div className="scan-progress-bar indeterminate" />
        </div>
        <span className="scan-progress-label">{label}</span>
      </div>
    );
  }
  const percent = Math.min(100, Math.round((progress.done / progress.total) * 100));
  return (
    <div className="scan-progress-row" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent}>
      <div className="scan-progress-shell">
        <div className="scan-progress-bar" style={{ width: `${percent}%` }} />
      </div>
      <span className="scan-progress-label">
        Probing {progress.done} / {progress.total}
      </span>
    </div>
  );
}
