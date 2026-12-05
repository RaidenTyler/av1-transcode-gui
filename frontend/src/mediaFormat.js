import { sizePerMinuteMib } from "./workflowLogic.js";

export function basename(path) {
  if (!path) {
    return "";
  }
  return String(path).split("/").filter(Boolean).at(-1) ?? path;
}

export function defaultCodecOutputName(path, encoder) {
  const name = basename(path);
  const codec = encoder === "hevc_nvenc" ? "hevc" : "av1";
  const dot = name.lastIndexOf(".");
  if (dot <= 0) {
    return `${name}.${codec}`;
  }
  return `${name.slice(0, dot)}.${codec}${defaultOutputExtension(name)}`;
}

export function defaultOutputExtension(path) {
  const name = basename(path);
  const dot = name.lastIndexOf(".");
  if (dot < 0) {
    return "";
  }
  const extension = dot >= 0 ? name.slice(dot).toLowerCase() : "";
  return extension === ".wmv" || extension === ".avi" ? ".mp4" : name.slice(dot);
}

export function resolveOutputDisplayName(sourcePath, job, outputNames, recommendation) {
  if (Object.hasOwn(outputNames, sourcePath)) {
    const custom = outputNames[sourcePath];
    if (custom.trim()) {
      return custom;
    }
  }
  if (job?.output_path) {
    return basename(job.output_path);
  }
  return defaultCodecOutputName(sourcePath, recommendation?.recommended_encoder);
}

export function formatBytes(bytes) {
  if (bytes === null || bytes === undefined) {
    return "-";
  }
  const units = ["B", "KB", "MB", "GB", "TB"];
  const sign = Number(bytes) < 0 ? "-" : "";
  let value = Math.abs(Number(bytes));
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return `${sign}${value.toFixed(value >= 10 || unit === 0 ? 0 : 1)} ${units[unit]}`;
}

export function formatSizePerMinute(item) {
  const ratio = sizePerMinuteMib(item);
  if (!ratio) {
    return "Unknown MB/min";
  }
  return `${ratio.toFixed(ratio >= 10 ? 0 : 1)} MB/min`;
}

export function formatDurationSeconds(item) {
  const durationSeconds = Number(item?.duration_seconds);
  if (!Number.isFinite(durationSeconds) || durationSeconds <= 0) {
    return "Unknown sec";
  }
  return `${Math.round(durationSeconds)} sec`;
}

export function sourceSearchText(item, windowSeconds = 3) {
  const filename = basename(item?.path).trim();
  const firstWord = filename.split(/\s+/)[0] || filename;
  const durationSeconds = Number(item?.duration_seconds);
  const roundedDuration = Number.isFinite(durationSeconds) && durationSeconds > 0
    ? Math.round(durationSeconds)
    : 0;
  const rangeStart = Math.max(0, roundedDuration - windowSeconds);
  return `${firstWord} dur:${rangeStart}-${roundedDuration + windowSeconds}`;
}

export function formatSimpleCodec(item) {
  const label = item?.codec_label || item?.codec_name;
  if (!label) {
    return "Unknown";
  }
  return String(label).replace(/\s*\(.+\)\s*$/, "");
}

export function formatSignedBytes(bytes) {
  if (bytes === null || bytes === undefined || Number.isNaN(Number(bytes))) {
    return "-";
  }
  const value = Number(bytes);
  if (value === 0) {
    return "exact";
  }
  return `${value > 0 ? "+" : ""}${formatBytes(value)}`;
}

export function formatPercent(value) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) {
    return "-";
  }
  return `${Number(value).toFixed(0)}%`;
}

export function formatSavings(job) {
  if (job.savings_bytes === null || job.savings_bytes === undefined) {
    return "-";
  }
  return `${formatBytes(job.savings_bytes)} saved`;
}

export function formatDateTime(value) {
  if (!value) {
    return "-";
  }
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) {
    return "-";
  }
  return date.toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });
}

export function truncateMiddle(text, max = 52) {
  if (!text || text.length <= max) {
    return text;
  }
  const head = Math.ceil((max - 1) / 2);
  const tail = Math.floor((max - 1) / 2);
  return `${text.slice(0, head)}…${text.slice(-tail)}`;
}
