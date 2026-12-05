import assert from "node:assert/strict";
import test from "node:test";

import {
  buildAdvancedScanFilters,
  filterAdvancedPreviewItems,
  getAdvancedDisplayState,
  normalizeAdvancedSortPreference,
  sortAdvancedPreviewItems,
  validateAdvancedFilterValues,
} from "./workflowLogic.js";

const ALL_RESOLUTIONS = {
  "720": true,
  "1080": true,
  "4k": true,
  unknown: true,
};

const ALL_EXTENSIONS = {
  ".mp4": true,
  ".mkv": true,
  ".mov": true,
  ".wmv": true,
  ".avi": true,
};

function previewItem({
  path,
  action = "convert",
  extension = ".mp4",
  codecName = "h264",
  sizeBytes = 2 * 1024 * 1024 * 1024,
  durationSeconds = 1200,
  height = 1080,
  analysisDecision = null,
}) {
  return {
    path,
    action,
    extension,
    codec_name: codecName,
    size_bytes: sizeBytes,
    duration_seconds: durationSeconds,
    height,
    analysis_decision: analysisDecision,
  };
}

test("hide previously not worth removes those files from Add All candidates", () => {
  const preview = {
    items: [
      previewItem({
        path: "/media/good.mp4",
        sizeBytes: 4 * 1024 * 1024 * 1024,
      }),
      previewItem({
        path: "/media/not-worth.mp4",
        analysisDecision: { status: "not_worth", reason: "Low savings" },
      }),
      previewItem({
        path: "/media/already-av1.mp4",
        action: "skip",
      }),
    ],
  };

  const state = getAdvancedDisplayState(
    preview,
    {
      minSizeGb: "",
      maxSizeGb: "",
      minSizePerMinute: "",
      resolutionBuckets: ALL_RESOLUTIONS,
      extensions: ALL_EXTENSIONS,
      hideNotWorth: true,
    },
    true,
  );

  assert.deepEqual(state.displayItems.map((item) => item.path), ["/media/good.mp4"]);
  assert.equal(state.convertCount, 1);
  assert.equal(state.unqueuedConvertCount, 1);
  assert.equal(state.notWorthHiddenCount, 1);
  assert.equal(state.skippedHiddenCount, 1);
});

test("visible not-worth files are still excluded from Add All", () => {
  const preview = {
    items: [
      previewItem({ path: "/media/good.mp4" }),
      previewItem({
        path: "/media/not-worth.mp4",
        analysisDecision: { status: "not_worth", reason: "Manual choice" },
      }),
    ],
  };

  const state = getAdvancedDisplayState(
    preview,
    {
      minSizeGb: "",
      maxSizeGb: "",
      minSizePerMinute: "",
      resolutionBuckets: ALL_RESOLUTIONS,
      extensions: ALL_EXTENSIONS,
      hideNotWorth: false,
    },
    true,
  );

  assert.deepEqual(state.displayItems.map((item) => item.path).sort(), [
    "/media/good.mp4",
    "/media/not-worth.mp4",
  ]);
  assert.equal(state.convertCount, 2);
  assert.equal(state.unqueuedConvertCount, 1);
});

test("queued paths are excluded from Add All count without hiding the preview row", () => {
  const preview = {
    items: [
      previewItem({ path: "/media/queued.mp4" }),
      previewItem({ path: "/media/new.mp4" }),
    ],
  };

  const state = getAdvancedDisplayState(
    preview,
    {
      minSizeGb: "",
      maxSizeGb: "",
      minSizePerMinute: "",
      resolutionBuckets: ALL_RESOLUTIONS,
      extensions: ALL_EXTENSIONS,
      hideNotWorth: false,
    },
    true,
    new Set(["/media/queued.mp4"]),
  );

  assert.deepEqual(state.displayItems.map((item) => item.path).sort(), [
    "/media/new.mp4",
    "/media/queued.mp4",
  ]);
  assert.equal(state.convertCount, 2);
  assert.equal(state.unqueuedConvertCount, 1);
});

test("hide not worth and queued paths leave only actually addable preview targets", () => {
  const preview = {
    items: [
      previewItem({ path: "/media/Scene [A] #1's cut.wmv", extension: ".wmv" }),
      previewItem({ path: "/media/already queued #2.avi", extension: ".avi" }),
      previewItem({
        path: "/media/not worth; still just a filename.mp4",
        analysisDecision: { status: "not_worth", reason: "Not enough savings" },
      }),
      previewItem({ path: "/media/already-av1.mp4", action: "skip" }),
    ],
  };

  const state = getAdvancedDisplayState(
    preview,
    {
      minSizeGb: "",
      maxSizeGb: "",
      minSizePerMinute: "",
      resolutionBuckets: ALL_RESOLUTIONS,
      extensions: ALL_EXTENSIONS,
      hideNotWorth: true,
    },
    true,
    new Set(["/media/already queued #2.avi"]),
  );

  assert.deepEqual(state.displayItems.map((item) => item.path).sort(), [
    "/media/Scene [A] #1's cut.wmv",
    "/media/already queued #2.avi",
  ]);
  assert.equal(state.convertCount, 2);
  assert.equal(state.unqueuedConvertCount, 1);
  assert.equal(state.notWorthHiddenCount, 1);
  assert.equal(state.skippedHiddenCount, 1);
});

test("advanced preview filters use size, MB per minute, resolution, and extension together", () => {
  const items = [
    previewItem({
      path: "/media/match.mp4",
      extension: ".mp4",
      height: 1080,
      sizeBytes: 2 * 1024 * 1024 * 1024,
      durationSeconds: 1200,
    }),
    previewItem({
      path: "/media/too-small.mp4",
      extension: ".mp4",
      height: 1080,
      sizeBytes: 500 * 1024 * 1024,
      durationSeconds: 1200,
    }),
    previewItem({
      path: "/media/wrong-extension.wmv",
      extension: ".wmv",
      height: 1080,
      sizeBytes: 3 * 1024 * 1024 * 1024,
      durationSeconds: 1200,
    }),
    previewItem({
      path: "/media/wrong-resolution.mp4",
      extension: ".mp4",
      height: 2160,
      sizeBytes: 3 * 1024 * 1024 * 1024,
      durationSeconds: 1200,
    }),
  ];

  const matched = filterAdvancedPreviewItems(items, {
    minSizeGb: "1",
    maxSizeGb: "",
    minSizePerMinute: "90",
    resolutionBuckets: { ...ALL_RESOLUTIONS, "4k": false, "720": false, unknown: false },
    extensions: { ...ALL_EXTENSIONS, ".wmv": false, ".mkv": false, ".mov": false, ".avi": false },
  });

  assert.deepEqual(matched.map((item) => item.path), ["/media/match.mp4"]);
});

test("advanced codec filters update the inventory without another scan", () => {
  const items = [
    previewItem({ path: "/media/h264.mp4", codecName: "h264" }),
    previewItem({ path: "/media/hevc.mkv", extension: ".mkv", codecName: "hevc" }),
    previewItem({ path: "/media/av1.mp4", codecName: "av1" }),
  ];
  const baseFilters = {
    minSizeGb: "",
    maxSizeGb: "",
    minSizePerMinute: "",
    resolutionBuckets: ALL_RESOLUTIONS,
    extensions: ALL_EXTENSIONS,
  };

  const skipBoth = filterAdvancedPreviewItems(items, {
    ...baseFilters,
    skipHevc: true,
    skipAv1: true,
  });
  const keepHevc = filterAdvancedPreviewItems(items, {
    ...baseFilters,
    skipHevc: false,
    skipAv1: true,
  });

  assert.deepEqual(skipBoth.map((item) => item.path), ["/media/h264.mp4"]);
  assert.deepEqual(keepHevc.map((item) => item.path), [
    "/media/h264.mp4",
    "/media/hevc.mkv",
  ]);
});

test("advanced preview sorting supports filename, size, density, resolution, and codec", () => {
  const items = [
    {
      ...previewItem({ path: "/media/Beta 10.mkv", codecName: "hevc", sizeBytes: 4 * 1024 ** 3 }),
      codec_label: "HEVC",
      width: 3840,
      height: 2160,
    },
    {
      ...previewItem({ path: "/media/alpha 2.mp4", codecName: "h264", sizeBytes: 2 * 1024 ** 3 }),
      codec_label: "H.264",
      width: 1920,
      height: 1080,
    },
  ];

  assert.deepEqual(
    sortAdvancedPreviewItems(items, "filename", "asc").map((item) => item.path),
    ["/media/alpha 2.mp4", "/media/Beta 10.mkv"],
  );
  assert.equal(sortAdvancedPreviewItems(items, "size", "desc")[0].path, "/media/Beta 10.mkv");
  assert.equal(sortAdvancedPreviewItems(items, "mb_min", "asc")[0].path, "/media/alpha 2.mp4");
  assert.equal(sortAdvancedPreviewItems(items, "resolution", "desc")[0].path, "/media/Beta 10.mkv");
  assert.equal(sortAdvancedPreviewItems(items, "codec", "asc")[0].path, "/media/alpha 2.mp4");
  assert.equal(items[0].path, "/media/Beta 10.mkv");
});

test("advanced sort preference rejects stale or invalid browser values", () => {
  assert.deepEqual(normalizeAdvancedSortPreference({ key: "mb_min", direction: "desc" }), {
    key: "mb_min",
    direction: "desc",
  });
  assert.deepEqual(normalizeAdvancedSortPreference({ key: "bogus", direction: "sideways" }), {
    key: "filename",
    direction: "asc",
  });
});

test("advanced scan filters only send active backend filters", () => {
  const filters = buildAdvancedScanFilters({
    minSizeGb: "2",
    maxSizeGb: "",
    minSizePerMinute: "",
    resolutionBuckets: { ...ALL_RESOLUTIONS, "720": false },
    extensions: ALL_EXTENSIONS,
    convertOnly: true,
  });

  assert.equal(filters.min_size_bytes, 2 * 1024 * 1024 * 1024);
  assert.deepEqual(filters.resolution_buckets, ["1080", "4k", "unknown"]);
  assert.equal(filters.extensions, undefined);
  assert.equal(filters.convert_only, true);
});

test("advanced numeric filters reject impossible ranges", () => {
  assert.equal(validateAdvancedFilterValues("4", "2", ""), "Min size cannot be larger than max size");
  assert.equal(validateAdvancedFilterValues("-1", "", ""), "Size filters must be greater than 0");
  assert.equal(validateAdvancedFilterValues("", "", "75"), "");
});
