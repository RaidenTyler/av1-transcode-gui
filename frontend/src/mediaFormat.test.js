import assert from "node:assert/strict";
import test from "node:test";

import {
  basename,
  defaultCodecOutputName,
  defaultOutputExtension,
  formatBytes,
  formatDurationSeconds,
  formatSignedBytes,
  formatSizePerMinute,
  resolveOutputDisplayName,
  sourceSearchText,
  truncateMiddle,
} from "./mediaFormat.js";

test("default output names use mp4 for wmv and avi sources", () => {
  assert.equal(defaultOutputExtension("/media/movie.wmv"), ".mp4");
  assert.equal(defaultCodecOutputName("/media/movie.wmv", "av1_nvenc"), "movie.av1.mp4");
  assert.equal(defaultCodecOutputName("/media/movie.avi", "hevc_nvenc"), "movie.hevc.mp4");
});

test("output display prefers custom name, then planned output, then default codec name", () => {
  assert.equal(
    resolveOutputDisplayName(
      "/media/movie.mp4",
      { output_path: "/media/movie.av1.mp4" },
      { "/media/movie.mp4": "custom.mp4" },
      { recommended_encoder: "av1_nvenc" },
    ),
    "custom.mp4",
  );
  assert.equal(
    resolveOutputDisplayName(
      "/media/movie.mp4",
      { output_path: "/media/movie.av1.mp4" },
      {},
      { recommended_encoder: "av1_nvenc" },
    ),
    "movie.av1.mp4",
  );
  assert.equal(
    resolveOutputDisplayName(
      "/media/movie.mp4",
      null,
      {},
      { recommended_encoder: "hevc_nvenc" },
    ),
    "movie.hevc.mp4",
  );
});

test("byte and duration formatters stay compact for table cells", () => {
  assert.equal(formatBytes(1536), "1.5 KB");
  assert.equal(formatBytes(-93 * 1024 * 1024), "-93 MB");
  assert.equal(formatSignedBytes(0), "exact");
  assert.equal(formatSignedBytes(1024), "+1.0 KB");
  assert.equal(formatDurationSeconds({ duration_seconds: 92.2 }), "92 sec");
});

test("size per minute uses API value before deriving from size and duration", () => {
  assert.equal(formatSizePerMinute({ size_per_minute_mib: 64.4 }), "64 MB/min");
  assert.equal(
    formatSizePerMinute({ size_bytes: 1024 * 1024 * 100, duration_seconds: 120 }),
    "50 MB/min",
  );
});

test("basename and middle truncation are stable for long paths", () => {
  assert.equal(basename("/media/folder/movie.mp4"), "movie.mp4");
  const truncated = truncateMiddle("abcdefghijklmnopqrstuvwxyz", 10);
  assert.equal(truncated.length, 10);
  assert.ok(truncated.includes("…"));
});

test("source search text uses the first filename word and a three-second duration window", () => {
  assert.equal(
    sourceSearchText({ path: "/media/Riley Reid 18.mp4", duration_seconds: 4795.2 }),
    "Riley dur:4792-4798",
  );
  assert.equal(
    sourceSearchText({ path: "/media/Short clip.mp4", duration_seconds: 2 }),
    "Short dur:0-5",
  );
});
