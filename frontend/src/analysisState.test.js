import assert from "node:assert/strict";
import test from "node:test";

import {
  compactAnalysisForSession,
  markAnalysisNotWorth,
  mergeAnalysisResults,
  planJobsMatchAnalysis,
} from "./analysisState.js";


test("subset results merge field by field without deleting richer saved values", () => {
  const path = "/media/movie.mp4";
  const existing = {
    preset: "efficient",
    by_source: {
      [path]: {
        source_path: path,
        status: "recommended",
        recommended_cq: 30,
        candidates: [{ quality_value: 30, encoder: "av1_nvenc" }],
      },
    },
  };
  const incoming = {
    preset: "efficient",
    by_source: {
      [path]: {
        source_path: path,
        status: "recommended",
        reason: "fresh result",
      },
    },
  };

  const merged = mergeAnalysisResults(existing, incoming, [path], "efficient");

  assert.equal(merged.by_source[path].reason, "fresh result");
  assert.equal(merged.by_source[path].recommended_cq, 30);
  assert.deepEqual(merged.by_source[path].candidates, [
    { quality_value: 30, encoder: "av1_nvenc" },
  ]);
});

test("job results cannot add a path outside current inventory", () => {
  const kept = "/media/kept.mp4";
  const removed = "/media/removed.mp4";
  const merged = mergeAnalysisResults(
    {
      preset: "efficient",
      by_source: { [kept]: { source_path: kept, status: "recommended" } },
    },
    {
      preset: "efficient",
      by_source: { [removed]: { source_path: removed, status: "recommended" } },
    },
    [kept],
    "efficient",
  );

  assert.deepEqual(Object.keys(merged.by_source), [kept]);
});

test("normalized aliases collide into one analysis row", () => {
  const canonical = "/media/movie.mp4";
  const merged = mergeAnalysisResults(
    {
      preset: "efficient",
      by_source: {
        "/media/folder/../movie.mp4": {
          source_path: "/media/folder/../movie.mp4",
          status: "recommended",
          recommended_cq: 30,
        },
      },
    },
    {
      preset: "efficient",
      by_source: { [canonical]: { source_path: canonical, reason: "fresh" } },
    },
    [canonical],
    "efficient",
  );

  assert.deepEqual(Object.keys(merged.by_source), [canonical]);
  assert.equal(merged.by_source[canonical].recommended_cq, 30);
  assert.equal(merged.by_source[canonical].reason, "fresh");
});

test("session autosave keeps every selectable analysis candidate", () => {
  const path = "/media/movie.mp4";
  const result = compactAnalysisForSession({
    preset: "efficient",
    by_source: {
      [path]: {
        source_path: path,
        status: "recommended",
        recommended_cq: 30,
        windows: [{ start_seconds: 120, duration_seconds: 8 }],
        size_windows: [{ start_seconds: 240, duration_seconds: 8 }],
        candidates: [32, 30, 28, 26, 24].map((qualityValue) => ({
          quality_value: qualityValue,
          encoder: "av1_nvenc",
          vmaf_score: 95,
          sample_vmaf_scores: [94, 96],
        })),
      },
    },
  });

  assert.deepEqual(
    result.by_source[path].candidates.map((candidate) => candidate.quality_value),
    [32, 30, 28, 26, 24],
  );
  assert.ok(
    result.by_source[path].candidates.every(
      (candidate) => !("sample_vmaf_scores" in candidate),
    ),
  );
  assert.deepEqual(
    result.by_source[path].windows,
    [{ start_seconds: 120, duration_seconds: 8 }],
  );
  assert.ok(!("size_windows" in result.by_source[path]));
});

test("manual not worth preserves analysis provenance and choices", () => {
  const path = "/media/movie.mp4";
  const result = markAnalysisNotWorth(
    {
      preset: "efficient",
      by_source: {
        [path]: {
          source_path: path,
          status: "recommended",
          analyzed_at: "2026-07-15T18:54:32+00:00",
          recommended_cq: 30,
          recommended_encoder: "av1_nvenc",
          candidates: [
            { quality_value: 30, encoder: "av1_nvenc" },
            { quality_value: 28, encoder: "av1_nvenc" },
          ],
        },
      },
    },
    path,
    { reason: "Manually marked not worth" },
  );

  const recommendation = result.by_source[path];
  assert.equal(recommendation.status, "not_worth");
  assert.equal(recommendation.analyzed_at, "2026-07-15T18:54:32+00:00");
  assert.equal(recommendation.recommended_cq, null);
  assert.equal(recommendation.manual_not_worth, true);
  assert.deepEqual(recommendation.candidates.map((candidate) => candidate.quality_value), [30, 28]);
});

test("status poll keeps manual not worth for the same analysis stamp", () => {
  const path = "/media/movie.mp4";
  const analyzedAt = "2026-07-15T18:54:32+00:00";
  const merged = mergeAnalysisResults(
    {
      preset: "efficient",
      by_source: {
        [path]: {
          source_path: path,
          status: "not_worth",
          analyzed_at: analyzedAt,
          recommended_cq: null,
          manual_not_worth: true,
          reason: "Manually marked not worth",
        },
      },
    },
    {
      preset: "efficient",
      by_source: {
        [path]: {
          source_path: path,
          status: "recommended",
          analyzed_at: analyzedAt,
          recommended_cq: 30,
          reason: "Quality and savings targets met",
        },
      },
    },
    [path],
    "efficient",
    { preserveManual: true },
  );

  assert.equal(merged.by_source[path].status, "not_worth");
  assert.equal(merged.by_source[path].recommended_cq, null);
  assert.equal(merged.by_source[path].manual_not_worth, true);
  assert.equal(merged.by_source[path].reason, "Manually marked not worth");
});

test("new analysis stamp replaces stale manual not worth", () => {
  const path = "/media/movie.mp4";
  const merged = mergeAnalysisResults(
    {
      preset: "efficient",
      by_source: {
        [path]: {
          source_path: path,
          status: "not_worth",
          analyzed_at: "2026-07-15T18:54:32+00:00",
          recommended_cq: null,
          manual_not_worth: true,
          reason: "Manually marked not worth",
        },
      },
    },
    {
      preset: "efficient",
      by_source: {
        [path]: {
          source_path: path,
          status: "recommended",
          analyzed_at: "2026-07-16T18:54:32+00:00",
          recommended_cq: 30,
          reason: "Quality and savings targets met",
        },
      },
    },
    [path],
    "efficient",
    { preserveManual: true },
  );

  assert.equal(merged.by_source[path].status, "recommended");
  assert.equal(merged.by_source[path].recommended_cq, 30);
  assert.equal(merged.by_source[path].manual_not_worth, undefined);
});

test("fresh re-analyze replaces a prior manual CQ pick", () => {
  const path = "/media/movie.mp4";
  const existing = {
    preset: "efficient",
    by_source: {
      [path]: {
        source_path: path,
        status: "recommended",
        recommended_cq: 40,
        recommended_encoder: "av1_nvenc",
        manual_selected: true,
        reason: "Selected AV1 CQ 40",
        candidates: [{ quality_value: 40, encoder: "av1_nvenc" }],
      },
    },
  };
  const incoming = {
    preset: "efficient",
    by_source: {
      [path]: {
        source_path: path,
        status: "recommended",
        recommended_cq: 32,
        recommended_encoder: "av1_nvenc",
        analyzed_at: "2026-07-18T18:28:53+00:00",
        reason: "Analysis complete; AV1 CQ 32 selected",
        candidates: [
          { quality_value: 36, encoder: "av1_nvenc" },
          { quality_value: 32, encoder: "av1_nvenc" },
        ],
      },
    },
  };

  const merged = mergeAnalysisResults(existing, incoming, [path], "efficient", {
    preserveManual: false,
  });

  assert.equal(merged.by_source[path].recommended_cq, 32);
  assert.equal(merged.by_source[path].manual_selected, undefined);
  assert.equal(merged.by_source[path].analyzed_at, "2026-07-18T18:28:53+00:00");
  assert.deepEqual(
    merged.by_source[path].candidates.map((candidate) => candidate.quality_value),
    [36, 32],
  );
});

test("status poll keeps a manual CQ when re-applying the same analysis stamp", () => {
  const path = "/media/movie.mp4";
  const analyzedAt = "2026-07-18T19:14:08+00:00";
  const merged = mergeAnalysisResults(
    {
      preset: "efficient",
      by_source: {
        [path]: {
          source_path: path,
          status: "recommended",
          recommended_cq: 24,
          manual_selected: true,
          analyzed_at: analyzedAt,
          reason: "Selected AV1 CQ 24",
          candidates: [{ quality_value: 24, encoder: "av1_nvenc" }],
        },
      },
    },
    {
      preset: "efficient",
      by_source: {
        [path]: {
          source_path: path,
          status: "not_worth",
          recommended_cq: null,
          analyzed_at: analyzedAt,
          reason: "No CQ met both quality and savings targets",
          candidates: [{ quality_value: 28, encoder: "av1_nvenc" }],
        },
      },
    },
    [path],
    "efficient",
    { preserveManual: true },
  );

  assert.equal(merged.by_source[path].recommended_cq, 24);
  assert.equal(merged.by_source[path].status, "recommended");
  assert.equal(merged.by_source[path].manual_selected, true);
});

test("new analysis stamp replaces a stale manual CQ pick", () => {
  const path = "/media/movie.mp4";
  const merged = mergeAnalysisResults(
    {
      preset: "efficient",
      by_source: {
        [path]: {
          source_path: path,
          status: "recommended",
          recommended_cq: 44,
          manual_selected: true,
          reason: "Selected AV1 CQ 44",
          candidates: [{ quality_value: 44, encoder: "av1_nvenc" }],
        },
      },
    },
    {
      preset: "efficient",
      by_source: {
        [path]: {
          source_path: path,
          status: "not_worth",
          recommended_cq: null,
          analyzed_at: "2026-07-21T05:44:40+00:00",
          reason: "No CQ met both quality and savings targets",
          candidates: [
            { quality_value: 28, encoder: "av1_nvenc" },
            { quality_value: 26, encoder: "av1_nvenc" },
          ],
        },
      },
    },
    [path],
    "efficient",
    { preserveManual: true },
  );

  assert.equal(merged.by_source[path].status, "not_worth");
  assert.equal(merged.by_source[path].recommended_cq, null);
  assert.equal(merged.by_source[path].manual_selected, undefined);
  assert.equal(merged.by_source[path].analyzed_at, "2026-07-21T05:44:40+00:00");
});

test("planJobsMatchAnalysis detects stale plan CQ after re-analyze", () => {
  const path = "/media/movie.mp4";
  const analysis = {
    by_source: {
      [path]: {
        source_path: path,
        status: "recommended",
        recommended_cq: 32,
        recommended_encoder: "av1_nvenc",
      },
    },
  };

  assert.equal(
    planJobsMatchAnalysis(
      [{ source_path: path, quality_value: 32, encoder: "av1_nvenc" }],
      analysis,
    ),
    true,
  );
  assert.equal(
    planJobsMatchAnalysis(
      [{ source_path: path, quality_value: 40, encoder: "av1_nvenc" }],
      analysis,
    ),
    false,
  );
});
