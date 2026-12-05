import { useEffect, useRef, useState } from "react";
import {
  ArrowLeftRight,
  Columns2,
  Eye,
  LoaderCircle,
  Maximize2,
  Minimize2,
  XCircle,
} from "lucide-react";
import {
  basename,
  formatBytes,
  formatPercent,
} from "./mediaFormat.js";
import { formatStatusLabel } from "./runStatus.js";
import {
  ANALYSIS_ENCODER,
  ANALYSIS_PREPARING_PHASE,
  COMPARE_MODE_AB_LOOP,
  COMPARE_MODE_SIDE_BY_SIDE,
  analysisDecisionTitle,
  analysisStatusFromProgress,
  analysisStatusText,
  compareModeLabel,
  comparePreviewButtonKey,
  encoderLabel,
  encoderRank,
  formatCompareWindowLabel,
  formatCurrentReveal,
  formatAnalyzedAt,
  formatLogQuality,
  formatLogSavings,
  formatLogVmaf,
  formatScanItemStatus,
  formatScore,
  manualCqButtonKey,
  parseCompareWindowInput,
  swapPreviewTime,
  updateAnalysisProgress,
} from "./analysisHelpers.js";

export {
  ANALYSIS_ENCODER,
  ANALYSIS_PREPARING_PHASE,
  COMPARE_MODE_AB_LOOP,
  COMPARE_MODE_SIDE_BY_SIDE,
  analysisDecisionTitle,
  analysisStatusFromProgress,
  analysisStatusText,
  compareModeLabel,
  comparePreviewButtonKey,
  encoderLabel,
  encoderRank,
  formatCompareWindowLabel,
  formatCurrentReveal,
  formatAnalyzedAt,
  formatLogQuality,
  formatLogSavings,
  formatLogVmaf,
  formatScanItemStatus,
  formatScore,
  manualCqButtonKey,
  parseCompareWindowInput,
  swapPreviewTime,
  updateAnalysisProgress,
};

export function AnalysisBadge({
  item,
  recommendation,
  analyzing,
  progress,
  queued,
  stale,
  onSelectCq,
  onCompareCq,
  comparePreviewKey,
  manualCqValue,
  manualCqBusy,
  onManualCqChange,
  onManualCqAnalyze,
  onManualCqUse,
  onReanalyze,
  onMarkNotWorth,
  notWorthBusy,
  notWorthDisabled,
}) {
  const state = analysisDisplayState(item, recommendation, analyzing, stale, progress, queued);
  const percent = progress?.total
    ? Math.round(((progress.done + (progress.phaseRatio ?? 0)) / progress.total) * 100)
    : 0;
  const candidates = analysisCandidateRows(recommendation);
  const compareActiveForItem = Boolean(
    comparePreviewKey
      && candidates.some((candidate) => comparePreviewButtonKey(item.path, candidate) === comparePreviewKey),
  );
  const showManualAnalyze = item.action === "convert" && !analyzing;
  const showManualCq = item.action === "convert" && !analyzing;
  const showMarkNotWorth = Boolean(
    item.action === "convert"
      && recommendation
      && recommendation.status !== "not_worth"
      && !analyzing,
  );
  const manualAnalyzeLabel = recommendation ? "Re-analyze" : "Analyze";
  return (
    <div className="analysis-stack">
      <div className="analysis-status-row">
        <span className={`analysis-pill ${state.tone} ${candidates.length ? "compact" : ""}`}>
          <span className="analysis-label">{state.label}</span>
          {state.detail ? <span className="analysis-detail">{state.detail}</span> : null}
          {analyzing && progress?.active && !progress?.complete ? (
            <span className="analysis-progress" aria-label={`${percent}% analyzed`}>
              <span style={{ width: `${Math.max(6, percent)}%` }} />
            </span>
          ) : null}
        </span>
        <div className="analysis-status-actions">
          {showMarkNotWorth ? (
            <button
              className="analysis-not-worth"
              type="button"
              onClick={onMarkNotWorth}
              disabled={notWorthBusy || notWorthDisabled}
              title={`Mark ${basename(item.path)} as not worth transcoding`}
            >
              {notWorthBusy ? <LoaderCircle className="spin" size={12} /> : <XCircle size={12} />}
              {notWorthBusy ? "Saving" : "Not worth"}
            </button>
          ) : null}
          {showManualAnalyze ? (
            <button
              className="analysis-rerun"
              type="button"
              onClick={onReanalyze}
              title={`Run fresh analysis for ${basename(item.path)}`}
            >
              {manualAnalyzeLabel}
            </button>
          ) : null}
        </div>
      </div>
      {recommendation ? (
        <span className="analysis-timestamp" title={recommendation.analyzed_at || "No saved analysis time"}>
          {formatAnalyzedAt(recommendation.analyzed_at)}
        </span>
      ) : null}
      {candidates.length ? (
        <div className="analysis-codec-grid" aria-label={`CQ analysis for ${basename(item.path)}`}>
          {analysisCandidateGroups(candidates).map((group) => (
            <div className="analysis-cq-list" key={group.encoder}>
              <div className="analysis-codec-label">{encoderLabel(group.encoder)}</div>
              <div className="analysis-quality-guide">
                Quality curve targets average VMAF 94 · 92 · 90 · 88+
              </div>
              <div className="analysis-cq-head" aria-hidden="true">
                <span>CQ</span>
                <span>Output</span>
                <span>Saved</span>
                <span title="Average low-tail / worst-window low-tail VMAF">Avg / worst</span>
                <span />
              </div>
              {group.candidates.map((candidate) => {
                const selected = Number(candidate.quality_value) === Number(recommendation?.recommended_cq)
                  && String(candidate.encoder || ANALYSIS_ENCODER) === String(recommendation?.recommended_encoder || ANALYSIS_ENCODER);
                const vmafTitle = candidateVmafTitle(candidate);
                const compareKey = comparePreviewButtonKey(item.path, candidate);
                const compareBusy = comparePreviewKey === compareKey;
                return (
                  <div
                    className={`cq-row ${selected ? "active" : ""}`}
                    key={`${candidate.encoder || ANALYSIS_ENCODER}-${candidate.quality_value}`}
                  >
                    <button
                      className={`cq-select ${selected ? "active" : ""}`}
                      type="button"
                      onClick={() => onSelectCq?.(candidate.quality_value, candidate.encoder || ANALYSIS_ENCODER)}
                      aria-pressed={selected}
                    >
                      <strong>
                        {candidate.quality_value}
                        {selected ? <small>{candidateSelectionLabel(candidate)}</small> : null}
                      </strong>
                      <span>{formatBytes(candidate.estimated_output_size_bytes)}</span>
                      <span>{formatPercent(Number(candidate.estimated_savings_ratio ?? 0) * 100)} saved</span>
                      <span title={vmafTitle}>
                        {formatScore(candidate.vmaf_score)}/{formatScore(candidate.vmaf_min_score)}
                      </span>
                    </button>
                    <button
                      className={`cq-compare ${compareBusy ? "busy" : ""}`}
                      type="button"
                      disabled={Boolean(comparePreviewKey)}
                      onClick={() => onCompareCq?.(candidate)}
                      title={
                        compareBusy
                          ? `Building compare preview for ${encoderLabel(candidate.encoder)} CQ ${candidate.quality_value}`
                          : `Build compare preview for ${encoderLabel(candidate.encoder)} CQ ${candidate.quality_value}`
                      }
                      aria-label={
                        compareBusy
                          ? `Building compare preview for ${basename(item.path)} ${encoderLabel(candidate.encoder)} CQ ${candidate.quality_value}`
                          : `Build compare preview for ${basename(item.path)} ${encoderLabel(candidate.encoder)} CQ ${candidate.quality_value}`
                      }
                      aria-busy={compareBusy}
                    >
                      {compareBusy ? <LoaderCircle className="spin" size={14} /> : <Columns2 size={14} />}
                    </button>
                  </div>
                );
              })}
            </div>
          ))}
          {compareActiveForItem ? (
            <div className="compare-status" aria-live="polite">
              <LoaderCircle className="spin" size={13} />
              Building compare preview...
            </div>
          ) : null}
        </div>
      ) : null}
      {showManualCq ? (
        <div className="manual-cq-row">
          <input
            type="number"
            min="20"
            max="50"
            step="1"
            inputMode="numeric"
            value={manualCqValue ?? ""}
            onChange={(event) => onManualCqChange?.(event.target.value)}
            placeholder="CQ"
            aria-label={`Manual CQ for ${basename(item.path)}`}
          />
          <button
            type="button"
            onClick={onManualCqUse}
            disabled={manualCqBusy}
            title="Use this CQ without analysis"
          >
            Use CQ
          </button>
          <button
            type="button"
            onClick={onManualCqAnalyze}
            disabled={manualCqBusy}
            title="Analyze this CQ and select it"
          >
            {manualCqBusy ? (
              <>
                <LoaderCircle className="spin" size={13} />
                Analyzing
              </>
            ) : (
              "Analyze CQ"
            )}
          </button>
        </div>
      ) : null}
    </div>
  );
}

export function ComparePreviewDialog({ dialog, busy, status, mediaUrlForPath, onChange, onClose, onSubmit }) {
  const playerPanelRef = useRef(null);
  const videoRef = useRef(null);
  const [fullscreen, setFullscreen] = useState(false);
  const [previewTime, setPreviewTime] = useState(0);
  const qualityValue = dialog?.candidate?.quality_value;
  const encoder = dialog?.candidate?.encoder || ANALYSIS_ENCODER;
  const mode = dialog?.mode || COMPARE_MODE_AB_LOOP;
  const sideBySide = mode === COMPARE_MODE_SIDE_BY_SIDE;
  const previews = Array.isArray(dialog?.previewResult?.previews) ? dialog.previewResult.previews : [];
  const activePreviewIndex = Math.min(Math.max(Number(dialog?.activePreviewIndex) || 0, 0), Math.max(previews.length - 1, 0));
  const activePreview = previews[activePreviewIndex] || null;
  const activeRevealKey = activePreview?.window_index ?? activePreviewIndex;
  const revealVisible = Boolean(dialog?.revealVisibleByWindow?.[activeRevealKey]);
  const activePreviewUrl = activePreview?.path ? mediaUrlForPath?.(activePreview.path) : "";
  useEffect(() => {
    setPreviewTime(0);
  }, [activePreview?.path]);
  useEffect(() => {
    function updateFullscreenState() {
      setFullscreen(document.fullscreenElement === playerPanelRef.current);
    }
    document.addEventListener("fullscreenchange", updateFullscreenState);
    return () => document.removeEventListener("fullscreenchange", updateFullscreenState);
  }, []);
  function swapActivePreview() {
    const video = videoRef.current;
    if (!video || !activePreview?.half_duration) {
      return;
    }
    const nextTime = swapPreviewTime(video.currentTime, activePreview.half_duration);
    video.currentTime = nextTime;
    setPreviewTime(nextTime);
    video.focus();
  }
  function updatePreviewTime() {
    const video = videoRef.current;
    if (video) {
      setPreviewTime(video.currentTime || 0);
    }
  }
  function toggleActiveReveal() {
    onChange({
      revealVisibleByWindow: {
        ...(dialog?.revealVisibleByWindow || {}),
        [activeRevealKey]: !revealVisible,
      },
    });
  }
  async function toggleFullscreen() {
    const panel = playerPanelRef.current;
    if (!panel) {
      return;
    }
    try {
      if (document.fullscreenElement === panel) {
        await document.exitFullscreen?.();
      } else {
        await panel.requestFullscreen?.();
        videoRef.current?.focus();
      }
    } catch {
      // Some browser/embed contexts can reject fullscreen; keep the dialog usable.
    }
  }
  return (
    <div className="dialog-backdrop" role="presentation" onClick={busy ? undefined : onClose}>
      <form
        className="compare-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="compare-dialog-title"
        onSubmit={onSubmit}
        onClick={(event) => event.stopPropagation()}
      >
        <div className="compare-dialog-header">
          <div>
            <h2 id="compare-dialog-title">{compareModeLabel(mode)} sample</h2>
            <span>{basename(dialog.sourcePath)} · {encoderLabel(encoder)} CQ {qualityValue}</span>
          </div>
          <button className="row-action icon-only" type="button" onClick={onClose} disabled={busy} title="Close">
            <XCircle size={16} />
          </button>
        </div>
        <div className={`compare-dialog-body ${sideBySide ? "" : "ab-loop-mode"}`}>
          <div className="compare-mode-toggle" role="group" aria-label="Compare preview mode">
            {[
              { id: COMPARE_MODE_AB_LOOP, label: "A/B loop" },
              { id: COMPARE_MODE_SIDE_BY_SIDE, label: "Side-by-side" },
            ].map((option) => (
              <button
                className={`segment-button ${mode === option.id ? "active" : ""}`}
                type="button"
                key={option.id}
                onClick={() => onChange({
                  mode: option.id,
                  previewResult: null,
                  activePreviewIndex: 0,
                  revealVisibleByWindow: {},
                })}
                disabled={busy}
              >
                {option.label}
              </button>
            ))}
          </div>
          {sideBySide ? (
            <>
              <label className="compare-field">
                <span>Timestamp or range</span>
                <input
                  autoFocus
                  value={dialog.timestamp}
                  onChange={(event) => onChange({ timestamp: event.target.value })}
                  placeholder="31:30 or 31:30-32:00"
                  disabled={busy}
                />
              </label>
              <label className="compare-field duration-field">
                <span>Length</span>
                <input
                  value={dialog.duration}
                  onChange={(event) => onChange({ duration: event.target.value })}
                  placeholder="30"
                  disabled={busy}
                />
              </label>
            </>
          ) : null}
          {status?.text ? (
            <div className={`compare-dialog-status ${status.tone || "neutral"}`} aria-live="polite">
              {busy ? <LoaderCircle className="spin" size={14} /> : null}
              <span>{status.text}</span>
            </div>
          ) : null}
          {previews.length ? (
            <div
              className="compare-player-panel"
              ref={playerPanelRef}
              onKeyDown={(event) => {
                if (["BUTTON", "INPUT", "TEXTAREA", "SELECT"].includes(event.target?.tagName)) {
                  return;
                }
                if (event.code === "Space" && activePreview?.reveal) {
                  event.preventDefault();
                  swapActivePreview();
                }
                if (event.key?.toLowerCase() === "f" && activePreview) {
                  event.preventDefault();
                  toggleFullscreen();
                }
              }}
            >
              {previews.length > 1 ? (
                <div className="compare-window-tabs" role="tablist" aria-label="Compare preview windows">
                  {previews.map((preview, index) => (
                    <button
                      className={`compare-window-tab ${index === activePreviewIndex ? "active" : ""}`}
                      type="button"
                      role="tab"
                      aria-selected={index === activePreviewIndex}
                      key={`${preview.path}-${preview.window_index}`}
                      onClick={() => onChange({ activePreviewIndex: index })}
                      disabled={busy}
                    >
                      {formatCompareWindowLabel(preview)}
                    </button>
                  ))}
                </div>
              ) : null}
              <video
                className="compare-player"
                key={activePreview?.path}
                ref={videoRef}
                src={activePreviewUrl}
                controls
                loop
                tabIndex={0}
                onKeyDown={(event) => {
                  if (event.code === "Space" && activePreview?.reveal) {
                    event.preventDefault();
                    event.stopPropagation();
                    swapActivePreview();
                  }
                  if (event.key?.toLowerCase() === "f" && activePreview) {
                    event.preventDefault();
                    event.stopPropagation();
                    toggleFullscreen();
                  }
                }}
                onLoadedMetadata={updatePreviewTime}
                onSeeked={updatePreviewTime}
                onTimeUpdate={updatePreviewTime}
              />
              <div className="compare-player-actions">
                {activePreview?.reveal ? (
                  <button
                    className="ghost-action"
                    type="button"
                    onClick={swapActivePreview}
                    disabled={busy}
                  >
                    <ArrowLeftRight size={14} />
                    Swap
                  </button>
                ) : null}
                <button
                  className="ghost-action"
                  type="button"
                  onClick={toggleFullscreen}
                  disabled={busy || !activePreview}
                  title={fullscreen ? "Exit full screen" : "Full screen"}
                >
                  {fullscreen ? <Minimize2 size={14} /> : <Maximize2 size={14} />}
                  {fullscreen ? "Exit Fullscreen" : "Fullscreen"}
                </button>
                {activePreview?.reveal ? (
                  <button
                    className="compare-reveal-button"
                    type="button"
                    onClick={toggleActiveReveal}
                    disabled={busy}
                  >
                    <Eye size={14} />
                    {revealVisible ? "Hide reveal" : "Reveal"}
                  </button>
                ) : null}
              </div>
              {activePreview?.reveal && revealVisible ? (
                <div className="compare-reveal-list">
                  <div className="compare-reveal-row">
                    {formatCurrentReveal(activePreview.reveal, previewTime, activePreview.half_duration)}
                  </div>
                </div>
              ) : null}
            </div>
          ) : null}
        </div>
        <div className="compare-dialog-actions">
          <button className="ghost-action" type="button" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <button className="primary-action" type="submit" disabled={busy}>
            {busy ? (
              <>
                <LoaderCircle className="spin" size={15} />
                Building
              </>
            ) : (
              <>
                {sideBySide ? <Columns2 size={15} /> : <Eye size={15} />}
                Build
              </>
            )}
          </button>
        </div>
      </form>
    </div>
  );
}

function analysisDisplayState(item, recommendation, analyzing, stale, progress, queued = false) {
  if (item.action !== "convert") {
    return { tone: "muted", label: "Skipped", detail: formatScanItemStatus(item) };
  }
  if (analyzing) {
    if (recommendation) {
      return recommendationDisplayState(recommendation, stale);
    }
    if (progress?.complete) {
      return { tone: "muted", label: "Analyzed", detail: "Finishing" };
    }
    if (progress && !progress.active) {
      const position = progress.fileIndex && progress.fileTotal ? `${progress.fileIndex}/${progress.fileTotal}` : "";
      return { tone: "muted", label: "Queued", detail: ["Waiting", position].filter(Boolean).join(" · ") };
    }
    const quality = progress?.qualityValue ? `${encoderLabel(progress?.encoder)} CQ ${progress.qualityValue}` : "";
    const phaseLabel = progress?.phaseLabel || ANALYSIS_PREPARING_PHASE;
    const phase = phaseLabel === "Starting" ? ANALYSIS_PREPARING_PHASE : phaseLabel;
    const count = progress?.total ? `${Math.min(progress.done + 1, progress.total)}/${progress.total}` : "";
    return { tone: "active", label: "Analyzing", detail: [quality, phase, count].filter(Boolean).join(" · ") };
  }
  if (queued) {
    return { tone: "muted", label: "Queued", detail: "Waiting for current analysis" };
  }
  if (!recommendation) {
    return { tone: "muted", label: "Not analyzed", detail: "" };
  }
  return recommendationDisplayState(recommendation, stale);
}

function recommendationDisplayState(recommendation, stale) {
  if (stale) {
    return { tone: "warn", label: "Re-analyze", detail: "Preset changed" };
  }
  if (recommendation.status === "recommended") {
    const quality = qualityText(recommendation) || "Choose CQ";
    return { tone: "good", label: "Analyzed", detail: quality };
  }
  if (recommendation.status === "not_worth") {
    const savings = analysisSavingsText(recommendation);
    const reason = recommendation.reason || "";
    return {
      tone: "warn",
      label: "Not worth it",
      detail: [savings, reason].filter(Boolean).join(" · "),
    };
  }
  if (recommendation.status === "already_tried") {
    const matched = recommendation.matched_history;
    const output = matched?.output_path ? basename(matched.output_path) : "";
    return {
      tone: "warn",
      label: "Already tried",
      detail: [qualityText(recommendation), output].filter(Boolean).join(" · "),
    };
  }
  if (recommendation.status === "error") {
    return { tone: "error", label: "Error", detail: recommendation.reason || "" };
  }
  return { tone: "muted", label: formatStatusLabel(recommendation.status), detail: "" };
}

function qualityText(recommendation) {
  return recommendation?.recommended_cq ? `${encoderLabel(recommendation.recommended_encoder)} CQ ${recommendation.recommended_cq}` : "";
}

function analysisSavingsText(recommendation) {
  const ratio = recommendation.estimated_savings_ratio;
  if (ratio === null || ratio === undefined || Number.isNaN(Number(ratio))) {
    return "";
  }
  return `Est. ${formatPercent(Number(ratio) * 100)} saved`;
}

function analysisCandidateRows(recommendation) {
  if (!recommendation?.candidates?.length) {
    return [];
  }
  return recommendation.candidates.filter((candidate) => {
    const average = Number(candidate?.vmaf_score);
    return !Number.isFinite(average) || average >= 88;
  }).sort((left, right) => {
    const encoderOrder = encoderRank(left.encoder) - encoderRank(right.encoder);
    if (encoderOrder !== 0) {
      return encoderOrder;
    }
    return Number(right.quality_value) - Number(left.quality_value);
  });
}

function analysisCandidateGroups(candidates) {
  return ["av1_nvenc", "hevc_nvenc"]
    .map((encoder) => ({
      encoder,
      candidates: candidates.filter((candidate) => String(candidate.encoder || ANALYSIS_ENCODER) === encoder),
    }))
    .filter((group) => group.candidates.length);
}

function candidateVmafTitle(candidate) {
  const scores = Array.isArray(candidate?.sample_vmaf_scores)
    ? candidate.sample_vmaf_scores.filter((score) => !Number.isNaN(Number(score)))
    : [];
  const samples = scores.length
    ? ` · Samples ${scores.map((score) => Number(score).toFixed(1)).join(", ")}`
    : "";
  return `Average low-tail VMAF ${formatScore(candidate?.vmaf_score)} · Worst-window low-tail VMAF ${formatScore(candidate?.vmaf_min_score)}${samples}`;
}

function candidateSelectionLabel(candidate) {
  const average = Number(candidate?.vmaf_score);
  return Number.isFinite(average) && average >= 88 && average <= 90
    ? "Suggested"
    : "Selected";
}
