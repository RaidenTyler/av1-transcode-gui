export const RESOLUTION_FILTER_OPTIONS = [
  { id: "720", label: "720p and below" },
  { id: "1080", label: "1080p" },
  { id: "4k", label: "4K" },
  { id: "unknown", label: "Unknown" },
];

export const EXTENSION_FILTER_OPTIONS = [
  { id: ".mp4", label: "MP4" },
  { id: ".mkv", label: "MKV" },
  { id: ".mov", label: "MOV" },
  { id: ".wmv", label: "WMV" },
  { id: ".avi", label: "AVI" },
];

const HEVC_CODECS = new Set(["hevc", "h265", "h.265"]);
const AV1_CODECS = new Set(["av1"]);
const ADVANCED_SORT_KEYS = new Set(["filename", "size", "mb_min", "duration", "resolution", "codec"]);

export function normalizeAdvancedSortPreference(value) {
  const key = ADVANCED_SORT_KEYS.has(value?.key) ? value.key : "filename";
  const direction = value?.direction === "desc" ? "desc" : "asc";
  return { key, direction };
}

export function getAdvancedDisplayState(preview, filterOptions, convertOnly, queuedPaths = new Set()) {
  const previewItems = preview?.items ?? [];
  const baseMatchedItems = filterAdvancedPreviewItems(previewItems, {
    ...filterOptions,
    hideNotWorth: false,
  });
  const matchedItems = filterOptions.hideNotWorth
    ? baseMatchedItems.filter((item) => !notWorthAnalysisDecision(item))
    : baseMatchedItems;
  const displayItems = convertOnly
    ? matchedItems.filter((item) => item.action === "convert")
    : matchedItems;
  const convertItems = displayItems.filter((item) => item.action === "convert");
  const convertCount = convertItems.length;
  const unqueuedConvertCount = convertItems.filter(
    (item) => !queuedPaths.has(item.path) && !notWorthAnalysisDecision(item),
  ).length;
  const filteredOutCount = Math.max(
    previewItems.length - baseMatchedItems.length,
    preview?.filter_summary?.excluded ?? 0,
  );
  const skippedHiddenCount = convertOnly ? matchedItems.length - displayItems.length : 0;
  const notWorthHiddenCount = baseMatchedItems.length - matchedItems.length;
  return {
    displayItems,
    convertCount,
    unqueuedConvertCount,
    filteredOutCount,
    skippedHiddenCount,
    notWorthHiddenCount,
  };
}

export function sortAdvancedPreviewItems(items, sortKey = "filename", direction = "asc") {
  const multiplier = direction === "desc" ? -1 : 1;
  return [...items].sort((left, right) => {
    const leftValue = advancedSortValue(left, sortKey);
    const rightValue = advancedSortValue(right, sortKey);
    let comparison;
    if (typeof leftValue === "number" && typeof rightValue === "number") {
      comparison = leftValue - rightValue;
    } else {
      comparison = String(leftValue).localeCompare(String(rightValue), undefined, {
        numeric: true,
        sensitivity: "base",
      });
    }
    if (comparison !== 0) {
      return comparison * multiplier;
    }
    return String(left.path).localeCompare(String(right.path), undefined, {
      numeric: true,
      sensitivity: "base",
    });
  });
}

function advancedSortValue(item, sortKey) {
  if (sortKey === "size") {
    return Number(item.size_bytes) || 0;
  }
  if (sortKey === "mb_min") {
    return sizePerMinuteMib(item);
  }
  if (sortKey === "duration") {
    return Number(item.duration_seconds) || 0;
  }
  if (sortKey === "resolution") {
    return (Number(item.width) || 0) * (Number(item.height) || 0);
  }
  if (sortKey === "codec") {
    return item.codec_label || item.codec_name || "";
  }
  return String(item.path).split(/[\\/]/).pop() || "";
}

export function notWorthAnalysisDecision(item) {
  const decision = item?.analysis_decision;
  return decision?.status === "not_worth" ? decision : null;
}

export function sizePerMinuteMib(item) {
  const fromApi = Number(item?.size_per_minute_mib);
  if (Number.isFinite(fromApi) && fromApi > 0) {
    return fromApi;
  }
  const sizeBytes = Number(item?.size_bytes);
  const durationSeconds = Number(item?.duration_seconds);
  if (!Number.isFinite(sizeBytes) || !Number.isFinite(durationSeconds) || durationSeconds <= 0) {
    return 0;
  }
  return (sizeBytes / 1024 / 1024) / (durationSeconds / 60);
}

export function validateAdvancedFilterValues(minSizeGb, maxSizeGb, minSizePerMinute) {
  const minValue = parseOptionalPositiveNumber(minSizeGb);
  const maxValue = parseOptionalPositiveNumber(maxSizeGb);
  const minRatioValue = parseOptionalPositiveNumber(minSizePerMinute);
  if (minValue === false || maxValue === false || minRatioValue === false) {
    return "Size filters must be greater than 0";
  }
  if (minValue !== null && maxValue !== null && minValue > maxValue) {
    return "Min size cannot be larger than max size";
  }
  return "";
}

export function parseOptionalPositiveNumber(value) {
  if (value === null || value === undefined || value === "") {
    return null;
  }
  const parsed = Number(value);
  if (!Number.isFinite(parsed) || parsed <= 0) {
    return false;
  }
  return parsed;
}

export function resolutionBucketForHeight(height) {
  if (height === null || height === undefined) {
    return "unknown";
  }
  if (height <= 720) {
    return "720";
  }
  if (height >= 2160) {
    return "4k";
  }
  return "1080";
}

export function filterAdvancedPreviewItems(
  items,
  {
    minSizeGb,
    maxSizeGb,
    minSizePerMinute,
    resolutionBuckets,
    extensions,
    skipHevc = false,
    skipAv1 = false,
  },
) {
  const minBytes = gibToBytes(minSizeGb);
  const maxBytes = gibToBytes(maxSizeGb);
  const minRatio = parseOptionalPositiveNumber(minSizePerMinute);
  const selectedBuckets = RESOLUTION_FILTER_OPTIONS.map((option) => option.id).filter(
    (id) => resolutionBuckets[id],
  );
  const allBucketsSelected = selectedBuckets.length === RESOLUTION_FILTER_OPTIONS.length;
  const selectedExtensions = EXTENSION_FILTER_OPTIONS.map((option) => option.id).filter(
    (id) => extensions[id],
  );
  const allExtensionsSelected = selectedExtensions.length === EXTENSION_FILTER_OPTIONS.length;

  return items.filter((item) => {
    const codecName = String(item.codec_name ?? "").toLowerCase();
    if (skipAv1 && AV1_CODECS.has(codecName)) {
      return false;
    }
    if (skipHevc && HEVC_CODECS.has(codecName)) {
      return false;
    }
    if (!allExtensionsSelected && !selectedExtensions.includes(item.extension)) {
      return false;
    }
    if (minBytes !== null && item.size_bytes < minBytes) {
      return false;
    }
    if (maxBytes !== null && item.size_bytes > maxBytes) {
      return false;
    }
    if (minRatio !== null && minRatio !== false && sizePerMinuteMib(item) < minRatio) {
      return false;
    }
    if (!allBucketsSelected) {
      const bucket = resolutionBucketForHeight(item.height);
      if (!selectedBuckets.includes(bucket)) {
        return false;
      }
    }
    return true;
  });
}

export function buildAdvancedScanFilters({
  minSizeGb,
  maxSizeGb,
  minSizePerMinute,
  resolutionBuckets,
  extensions,
  convertOnly,
}) {
  const selectedBuckets = RESOLUTION_FILTER_OPTIONS.map((option) => option.id).filter(
    (id) => resolutionBuckets[id],
  );
  const selectedExtensions = EXTENSION_FILTER_OPTIONS.map((option) => option.id).filter(
    (id) => extensions[id],
  );
  const filters = {
    min_size_bytes: gibToBytes(minSizeGb),
    max_size_bytes: gibToBytes(maxSizeGb),
    min_size_per_minute_mib: parseOptionalPositiveNumber(minSizePerMinute),
    resolution_buckets:
      selectedBuckets.length === RESOLUTION_FILTER_OPTIONS.length ? [] : selectedBuckets,
    extensions:
      selectedExtensions.length === EXTENSION_FILTER_OPTIONS.length ? [] : selectedExtensions,
    convert_only: Boolean(convertOnly),
  };
  return Object.fromEntries(
    Object.entries(filters).filter(([, value]) => {
      if (Array.isArray(value)) {
        return value.length > 0;
      }
      return value !== null && value !== false;
    }),
  );
}

function gibToBytes(value) {
  if (value === null || value === undefined || value === "") {
    return null;
  }
  const parsed = Number(value);
  if (!Number.isFinite(parsed) || parsed <= 0) {
    return null;
  }
  return Math.round(parsed * 1024 * 1024 * 1024);
}
