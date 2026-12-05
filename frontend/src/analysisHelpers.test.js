import assert from "node:assert/strict";
import test from "node:test";

import {
  COMPARE_MODE_AB_LOOP,
  COMPARE_MODE_SIDE_BY_SIDE,
  compareModeLabel,
  currentPreviewTruth,
  formatAnalyzedAt,
  formatCompareWindowLabel,
  formatCurrentReveal,
  parseCompareWindowInput,
  swapPreviewTime,
} from "./analysisHelpers.js";

test("compare mode labels stay plain", () => {
  assert.equal(compareModeLabel(COMPARE_MODE_AB_LOOP), "A/B loop");
  assert.equal(compareModeLabel(COMPARE_MODE_SIDE_BY_SIDE), "Side-by-side");
});

test("window labels and reveal text show current truth only after requested", () => {
  assert.equal(formatCompareWindowLabel({ source_start: 64.5 }), "1:04.5");
  const reveal = { first_half: "encoded", second_half: "source" };
  assert.equal(currentPreviewTruth(reveal, 0, 8), "encoded");
  assert.equal(currentPreviewTruth(reveal, 7.99, 8), "encoded");
  assert.equal(currentPreviewTruth(reveal, 8, 8), "source");
  assert.equal(currentPreviewTruth(reveal, 15.99, 8), "source");
  assert.equal(currentPreviewTruth(reveal, 16, 8), "encoded");
  assert.equal(
    formatCurrentReveal(reveal, 9, 8),
    "Currently playing: Source",
  );
});

test("swap preview time jumps to the same moment in the other half", () => {
  assert.equal(swapPreviewTime(0, 8), 8);
  assert.equal(swapPreviewTime(7.5, 8), 15.5);
  assert.equal(swapPreviewTime(8, 8), 0);
  assert.equal(swapPreviewTime(15.5, 8), 7.5);
  assert.equal(swapPreviewTime(10, 0), 0);
});

test("side-by-side parser still accepts timestamp ranges", () => {
  assert.deepEqual(
    parseCompareWindowInput("31:30-32:00", "30"),
    {
      window: {
        start_seconds: 1890,
        duration_seconds: 30,
      },
      label: "31:30-32:00",
    },
  );
});

test("analysis timestamps are clear and honest about missing legacy dates", () => {
  assert.match(
    formatAnalyzedAt("2026-07-15T18:54:32+00:00"),
    /^Last analyzed /,
  );
  assert.equal(formatAnalyzedAt(null), "Analysis time unavailable");
  assert.equal(formatAnalyzedAt("not-a-date"), "Analysis time unavailable");
});
