import {
  basename,
  formatPercent,
} from "./mediaFormat.js";
import { formatPresetLabel } from "./runStatus.js";

export const ANALYSIS_ENCODER = "av1_nvenc";
export const ANALYSIS_PREPARING_PHASE = "Preparing CQ sample";
export const COMPARE_MODE_AB_LOOP = "ab_loop";
export const COMPARE_MODE_SIDE_BY_SIDE = "side_by_side";

export function comparePreviewButtonKey(sourcePath, candidate) {
  const qualityValue = Number(candidate?.quality_value);
  const encoder = candidate?.encoder || ANALYSIS_ENCODER;
  return `${sourcePath || ""}:${encoder}:${Number.isNaN(qualityValue) ? "" : qualityValue}`;
}

export function parseCompareWindowInput(timestampValue, durationValue) {
  const rawTimestamp = String(timestampValue ?? "").trim();
  if (!rawTimestamp) {
    return { error: "Enter a timestamp first" };
  }
  const normalized = rawTimestamp.replace(/[–—]/g, "-");
  const rangeParts = normalized.includes("-")
    ? normalized.split("-")
    : normalized.split(/\s+to\s+/i);
  const parts = rangeParts.map((part) => part.trim()).filter(Boolean);
  if (parts.length < 1 || parts.length > 2) {
    return { error: "Use a timestamp like 31:30 or a range like 31:30-32:00" };
  }

  const startSeconds = parseTimecode(parts[0]);
  if (startSeconds === null) {
    return { error: "Start timestamp is not valid" };
  }

  let durationSeconds = parseTimecode(String(durationValue ?? "30").trim() || "30");
  if (parts.length === 2) {
    const endSeconds = parseTimecode(parts[1]);
    if (endSeconds === null) {
      return { error: "End timestamp is not valid" };
    }
    durationSeconds = endSeconds - startSeconds;
  }

  if (durationSeconds === null || durationSeconds <= 0) {
    return { error: "Duration must be greater than zero" };
  }
  if (durationSeconds > 120) {
    return { error: "Side-by-side samples are limited to 120 seconds" };
  }

  const start = roundSeconds(startSeconds);
  const duration = roundSeconds(durationSeconds);
  return {
    window: { start_seconds: start, duration_seconds: duration },
    label: `${formatTimecode(start)}-${formatTimecode(start + duration)}`,
  };
}

export function compareModeLabel(mode) {
  return mode === COMPARE_MODE_SIDE_BY_SIDE ? "Side-by-side" : "A/B loop";
}

export function formatCompareWindowLabel(preview) {
  return formatTimecode(preview?.source_start);
}

export function currentPreviewTruth(reveal, currentTime, halfDuration) {
  const half = Number(halfDuration);
  if (!reveal || !Number.isFinite(half) || half <= 0) {
    return null;
  }
  const total = half * 2;
  const time = ((Number(currentTime) || 0) % total + total) % total;
  return time < half ? reveal.first_half : reveal.second_half;
}

export function formatCurrentReveal(reveal, currentTime, halfDuration) {
  return `Currently playing: ${truthLabel(currentPreviewTruth(reveal, currentTime, halfDuration))}`;
}

export function swapPreviewTime(currentTime, halfDuration) {
  const half = Number(halfDuration);
  if (!Number.isFinite(half) || half <= 0) {
    return 0;
  }
  const total = half * 2;
  const next = (Number(currentTime) || 0) + half;
  return roundSeconds(((next % total) + total) % total);
}

function truthLabel(value) {
  return value === "source" ? "Source" : "Encoded";
}

export function manualCqButtonKey(sourcePath, value) {
  const qualityValue = Number.parseInt(String(value ?? ""), 10);
  return `${sourcePath || ""}:${Number.isFinite(qualityValue) ? qualityValue : ""}:${ANALYSIS_ENCODER}`;
}

export function encoderLabel(encoder) {
  return encoder === "hevc_nvenc" ? "HEVC" : "AV1";
}

export function formatScore(score) {
  if (score === null || score === undefined || Number.isNaN(Number(score))) {
    return "-";
  }
  return Number(score).toFixed(1);
}

export function analysisStatusFromProgress(progress) {
  const active = Object.entries(progress ?? {}).find(([, row]) => row?.active);
  if (active) {
    return analysisStatusText(active[0], active[1]);
  }
  const rows = Object.values(progress ?? {});
  const complete = rows.filter((row) => row?.complete).length;
  const total = rows.reduce((max, row) => Math.max(max, Number(row?.fileTotal) || 0), 0);
  if (total) {
    return `Analyzing ${complete} of ${total}`;
  }
  return "";
}

export function formatScanItemStatus(item) {
  if (item.action === "skip") {
    return item.reason || "Skipped";
  }
  if (item.action === "error") {
    return item.reason || "Error";
  }
  return item.reason || "";
}

export function analysisDecisionTitle(decision) {
  const parts = ["Previously analyzed as not worth transcoding"];
  if (decision?.reason) {
    parts.push(decision.reason);
  }
  if (decision?.estimated_savings_ratio !== null && decision?.estimated_savings_ratio !== undefined) {
    parts.push(`${formatPercent(Number(decision.estimated_savings_ratio) * 100)} estimated savings`);
  }
  if (decision?.preset) {
    parts.push(`Preset: ${formatPresetLabel(decision.preset)}`);
  }
  return parts.join(" · ");
}

export function updateAnalysisProgress(event, setAnalysisProgress) {
  const path = event.source_path;
  if (!path) {
    return;
  }
  setAnalysisProgress((current) => {
    const existing = current[path] ?? {};
    if (event.type === "item_complete") {
      return {
        ...current,
        [path]: {
          ...existing,
          done: existing.total || existing.done || 1,
          total: existing.total || existing.done || 1,
          complete: true,
          active: false,
        },
      };
    }
    if (event.type === "item_start") {
      return {
        ...current,
        [path]: {
          ...existing,
          done: 0,
          total: event.candidate_total ?? existing.total ?? 0,
          qualityValue: null,
          fileIndex: event.file_index,
          fileTotal: event.file_total,
          active: true,
          complete: false,
        },
      };
    }
    if (event.type === "candidate_start") {
      return {
        ...current,
        [path]: {
          ...existing,
          done: Math.max(0, (event.candidate_index ?? 1) - 1),
          total: event.candidate_total ?? existing.total ?? 0,
          qualityValue: event.quality_value ?? existing.qualityValue,
          encoder: event.encoder ?? existing.encoder,
          candidateIndex: event.candidate_index ?? existing.candidateIndex,
          phaseLabel: ANALYSIS_PREPARING_PHASE,
          phaseRatio: 0.03,
          active: true,
        },
      };
    }
    if (event.type === "candidate_progress") {
      const phaseTotal = Number(event.phase_total ?? 0);
      const phaseDone = Number(event.phase_done ?? 0);
      const rawPhaseRatio = phaseTotal > 0 ? Math.max(0, Math.min(0.95, phaseDone / phaseTotal)) : 0;
      const phaseRatio = event.candidate_index === existing.candidateIndex
        ? Math.max(existing.phaseRatio ?? 0, rawPhaseRatio)
        : rawPhaseRatio;
      return {
        ...current,
        [path]: {
          ...existing,
          done: Math.max(0, (event.candidate_index ?? 1) - 1),
          total: event.candidate_total ?? existing.total ?? 0,
          qualityValue: event.quality_value ?? existing.qualityValue,
          encoder: event.encoder ?? existing.encoder,
          candidateIndex: event.candidate_index ?? existing.candidateIndex,
          phaseLabel: event.phase_label ?? existing.phaseLabel,
          phaseRatio,
          active: true,
        },
      };
    }
    if (event.type === "candidate_complete") {
      return {
        ...current,
        [path]: {
          ...existing,
          done: event.candidate_index ?? existing.done ?? 0,
          total: event.candidate_total ?? existing.total ?? 0,
          qualityValue: event.quality_value ?? existing.qualityValue,
          encoder: event.encoder ?? existing.encoder,
          candidateIndex: event.candidate_index ?? existing.candidateIndex,
          phaseLabel: "Candidate complete",
          phaseRatio: 0,
          active: true,
        },
      };
    }
    return current;
  });
}

export function formatLogQuality(job) {
  const quality = job.quality_value ?? job.analysis_candidate?.quality_value;
  const encoder = job.encoder ?? job.analysis_candidate?.encoder;
  if (quality === null || quality === undefined) {
    return "-";
  }
  return `${encoderLabel(encoder)} ${quality}`;
}

export function formatLogVmaf(candidate) {
  if (!candidate) {
    return "-";
  }
  const average = formatScore(candidate.vmaf_score);
  const low = formatScore(candidate.vmaf_min_score);
  return `${average}/${low}`;
}

export function formatLogSavings(job, candidate) {
  const actualRatio = job.savings_ratio;
  const estimatedRatio = job.estimated_savings_ratio ?? candidate?.estimated_savings_ratio;
  const actual = actualRatio === null || actualRatio === undefined
    ? "-"
    : `${formatPercent(Number(actualRatio) * 100)} actual`;
  const estimated = estimatedRatio === null || estimatedRatio === undefined
    ? "-"
    : `${formatPercent(Number(estimatedRatio) * 100)} est`;
  return `${estimated} / ${actual}`;
}

export function encoderRank(encoder) {
  return encoder === "hevc_nvenc" ? 1 : 0;
}

export function analysisStatusText(path, progress) {
  const file = basename(path);
  const position = progress.fileIndex && progress.fileTotal ? `${progress.fileIndex} of ${progress.fileTotal}` : "";
  const quality = progress.qualityValue ? `${encoderLabel(progress.encoder)} CQ ${progress.qualityValue}` : "";
  const phase = analysisPhaseText(progress.phaseLabel || ANALYSIS_PREPARING_PHASE);
  return [`Analyzing ${position}`, file, quality, phase].filter(Boolean).join(" · ");
}

export function formatAnalyzedAt(value) {
  const date = new Date(value ?? "");
  if (!value || Number.isNaN(date.getTime())) {
    return "Analysis time unavailable";
  }
  return `Last analyzed ${new Intl.DateTimeFormat(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(date)}`;
}

function parseTimecode(value) {
  const text = String(value ?? "").trim();
  if (!text) {
    return null;
  }
  const parts = text.split(":");
  if (!parts.length || parts.length > 3) {
    return null;
  }
  const numbers = parts.map((part) => Number(part));
  if (numbers.some((number) => !Number.isFinite(number) || number < 0)) {
    return null;
  }
  if (parts.length > 1 && numbers.slice(1).some((number) => number >= 60)) {
    return null;
  }
  if (parts.length === 1) {
    return numbers[0];
  }
  if (parts.length === 2) {
    return numbers[0] * 60 + numbers[1];
  }
  return numbers[0] * 3600 + numbers[1] * 60 + numbers[2];
}

function roundSeconds(value) {
  return Math.round(Number(value) * 1000) / 1000;
}

function formatTimecode(value) {
  const totalSeconds = Math.max(0, Number(value) || 0);
  const hours = Math.floor(totalSeconds / 3600);
  const minutes = Math.floor((totalSeconds % 3600) / 60);
  const seconds = totalSeconds - hours * 3600 - minutes * 60;
  const wholeSeconds = Math.floor(seconds);
  const fractionText = seconds % 1
    ? (seconds - wholeSeconds).toFixed(3).slice(1).replace(/0+$/, "")
    : "";
  const secondsText = `${String(wholeSeconds).padStart(2, "0")}${fractionText}`;
  if (hours) {
    return `${hours}:${String(minutes).padStart(2, "0")}:${secondsText}`;
  }
  return `${minutes}:${secondsText}`;
}

function analysisPhaseText(phase) {
  return phase === "Starting" ? ANALYSIS_PREPARING_PHASE : phase;
}
