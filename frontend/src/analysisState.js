import {
  ANALYSIS_ENCODER,
  encoderRank,
} from "./analysisHelpers.js";

export function normalizeSourcePath(value) {
  const raw = String(value ?? "").trim();
  if (!raw) {
    return "";
  }
  const absolute = raw.startsWith("/");
  const parts = [];
  for (const part of raw.split("/")) {
    if (!part || part === ".") {
      continue;
    }
    if (part === "..") {
      if (parts.length && parts.at(-1) !== "..") {
        parts.pop();
      } else if (!absolute) {
        parts.push(part);
      }
      continue;
    }
    parts.push(part);
  }
  return `${absolute ? "/" : ""}${parts.join("/")}` || (absolute ? "/" : ".");
}

function mergePresentFields(existing, incoming) {
  if (!existing || typeof existing !== "object" || Array.isArray(existing)
      || !incoming || typeof incoming !== "object" || Array.isArray(incoming)) {
    return incoming;
  }
  const merged = { ...existing };
  for (const [key, value] of Object.entries(incoming)) {
    merged[key] = (
      value && typeof value === "object" && !Array.isArray(value)
      && merged[key] && typeof merged[key] === "object" && !Array.isArray(merged[key])
    )
      ? mergePresentFields(merged[key], value)
      : value;
  }
  return merged;
}

function normalizedRecommendations(result) {
  const bySource = {};
  for (const [rawPath, rawRecommendation] of Object.entries(result?.by_source ?? {})) {
    if (!rawRecommendation || typeof rawRecommendation !== "object") {
      continue;
    }
    const path = normalizeSourcePath(rawRecommendation.source_path || rawPath);
    if (!path) {
      continue;
    }
    const recommendation = { ...rawRecommendation, source_path: path };
    bySource[path] = mergePresentFields(bySource[path] ?? {}, recommendation);
  }
  return bySource;
}

export function normalizeOutputDestination(value) {
  return value === "output_folder" ? "output_folder" : "beside_original";
}

/**
 * Keep a manual CQ pick or manual not-worth decision only when the incoming row
 * is the *same* analysis generation (identical analyzed_at) re-applied by a
 * status poll / bulk re-persist. A newer analysis always replaces a stale
 * manual decision.
 */
export function shouldPreserveManualRecommendation(
  existingRecommendation,
  incomingRecommendation,
  preserveManual = true,
) {
  if (
    !preserveManual
    || !(existingRecommendation?.manual_selected || existingRecommendation?.manual_not_worth)
  ) {
    return false;
  }
  if (!incomingRecommendation || incomingRecommendation.manual_selected) {
    return false;
  }
  const existingAnalyzed = existingRecommendation.analyzed_at || "";
  const incomingAnalyzed = incomingRecommendation.analyzed_at || "";
  // Same analysis stamp: the user overrode it after that run finished, so keep their pick.
  if (incomingAnalyzed && existingAnalyzed && incomingAnalyzed === existingAnalyzed) {
    return true;
  }
  // Fresh analysis (new stamp, or first stamp over a legacy manual row) replaces.
  if (incomingAnalyzed && incomingAnalyzed !== existingAnalyzed) {
    return false;
  }
  // Weak/partial update without an analysis stamp — keep manual.
  return true;
}

function mergeRecommendationRow(existingRecommendation, incomingRecommendation, { replace = false } = {}) {
  let next;
  if (replace || !existingRecommendation) {
    next = { ...incomingRecommendation };
  } else {
    next = mergePresentFields(existingRecommendation, incomingRecommendation);
  }
  // Field-merge keeps keys only present on the previous row. Sticky manual
  // flags must not survive a non-manual update that was allowed to apply.
  if (!incomingRecommendation.manual_selected) {
    delete next.manual_selected;
  }
  if (!incomingRecommendation.manual_not_worth) {
    delete next.manual_not_worth;
  }
  return next;
}

export function mergeAnalysisResults(existing, incoming, sourcePaths, preset, { preserveManual = true } = {}) {
  if (!existing || existing.preset !== incoming.preset) {
    existing = null;
  }
  const nextBySource = {};
  const existingBySource = normalizedRecommendations(existing);
  const incomingBySource = normalizedRecommendations(incoming);
  const normalizedPaths = [...new Set(sourcePaths.map(normalizeSourcePath).filter(Boolean))];
  for (const path of normalizedPaths) {
    const existingRecommendation = existingBySource[path];
    const incomingRecommendation = incomingBySource[path];
    let recommendation = existingRecommendation;
    if (incomingRecommendation) {
      if (shouldPreserveManualRecommendation(
        existingRecommendation,
        incomingRecommendation,
        preserveManual,
      )) {
        recommendation = existingRecommendation;
      } else {
        recommendation = {
          ...mergeRecommendationRow(
            existingRecommendation,
            incomingRecommendation,
            { replace: !preserveManual },
          ),
          source_path: path,
        };
      }
    }
    if (recommendation) {
      nextBySource[path] = recommendation;
    }
  }
  const recommendations = Object.values(nextBySource);
  return {
    ...(existing ?? {}),
    ...incoming,
    preset: incoming.preset ?? preset,
    recommendations,
    by_source: nextBySource,
    summary: analysisSummary(recommendations),
  };
}

export function mergeStreamedRecommendation(existing, recommendation, preset, { preserveManual = true } = {}) {
  if (!recommendation?.source_path) {
    return existing;
  }
  if (!existing || existing.preset !== preset) {
    const recommendations = [recommendation];
    return {
      preset,
      recommendations,
      by_source: { [recommendation.source_path]: recommendation },
      summary: analysisSummary(recommendations),
    };
  }
  const existingBySource = existing.by_source ?? {};
  const existingRecommendation = existingBySource[recommendation.source_path];
  if (shouldPreserveManualRecommendation(existingRecommendation, recommendation, preserveManual)) {
    return existing;
  }
  const bySource = {
    ...existingBySource,
    [recommendation.source_path]: recommendation,
  };
  const recommendations = Object.values(bySource);
  return {
    ...existing,
    recommendations,
    by_source: bySource,
    summary: analysisSummary(recommendations),
  };
}

export function mergeManualCqRecommendation(existing, incomingRecommendation, preset) {
  if (!incomingRecommendation?.source_path) {
    return existing;
  }
  const existingBySource = existing?.by_source ?? {};
  const current = existingBySource[incomingRecommendation.source_path];
  const mergedRecommendation = mergeRecommendationCandidates(current, incomingRecommendation);
  const bySource = {
    ...existingBySource,
    [incomingRecommendation.source_path]: mergedRecommendation,
  };
  const recommendations = Object.values(bySource);
  return {
    ...(existing ?? { preset }),
    preset,
    recommendations,
    by_source: bySource,
    summary: analysisSummary(recommendations),
  };
}

export function markAnalysisNotWorth(
  existing,
  sourcePath,
  { reason = "Manually marked not worth", encoder = ANALYSIS_ENCODER } = {},
) {
  const path = normalizeSourcePath(sourcePath);
  const bySource = normalizedRecommendations(existing);
  const current = bySource[path];
  if (!current) {
    return existing;
  }
  bySource[path] = {
    ...current,
    source_path: path,
    status: "not_worth",
    reason,
    recommended_cq: null,
    recommended_encoder: current.recommended_encoder || encoder,
    manual_selected: false,
    manual_not_worth: true,
  };
  const recommendations = Object.values(bySource);
  return {
    ...existing,
    recommendations,
    by_source: bySource,
    summary: analysisSummary(recommendations),
  };
}

export function hasAnalysisRows(result) {
  return Boolean(result && Object.keys(result.by_source ?? {}).length);
}

/** True when every plan job still matches the live analysis CQ/encoder. */
export function planJobsMatchAnalysis(jobs, analysisResult) {
  const bySource = analysisResult?.by_source ?? {};
  if (!jobs?.length) {
    return false;
  }
  for (const job of jobs) {
    const path = normalizeSourcePath(job?.source_path);
    if (!path) {
      return false;
    }
    const recommendation = bySource[path];
    if (!recommendation || recommendation.status !== "recommended") {
      return false;
    }
    if (Number(job?.quality_value) !== Number(recommendation.recommended_cq)) {
      return false;
    }
    const jobEncoder = String(job?.encoder || ANALYSIS_ENCODER);
    const analysisEncoder = String(
      recommendation.recommended_encoder || ANALYSIS_ENCODER,
    );
    if (jobEncoder !== analysisEncoder) {
      return false;
    }
  }
  return true;
}

export function analysisRecommendationCount(result) {
  return result?.by_source && typeof result.by_source === "object"
    ? Object.keys(result.by_source).length
    : 0;
}

export function removeAnalysisForPath(analysisResult, path) {
  if (!analysisResult?.by_source || !Object.hasOwn(analysisResult.by_source, path)) {
    return analysisResult;
  }
  const bySource = { ...analysisResult.by_source };
  delete bySource[path];
  const recommendations = (analysisResult.recommendations ?? []).filter(
    (recommendation) => recommendation.source_path !== path,
  );
  return {
    ...analysisResult,
    by_source: bySource,
    recommendations,
    summary: analysisSummary(recommendations),
  };
}

export function removeAlreadyTriedAnalysis(analysisResult, sourcePath = null) {
  if (!analysisResult?.by_source) {
    return analysisResult;
  }
  const bySource = { ...analysisResult.by_source };
  const paths = sourcePath ? [sourcePath] : Object.keys(bySource);
  let changed = false;
  for (const path of paths) {
    if (bySource[path]?.status === "already_tried") {
      delete bySource[path];
      changed = true;
    }
  }
  if (!changed) {
    return analysisResult;
  }
  const recommendations = (analysisResult.recommendations ?? []).filter(
    (recommendation) => bySource[recommendation.source_path],
  );
  return {
    ...analysisResult,
    by_source: bySource,
    recommendations,
    summary: analysisSummary(recommendations),
  };
}

function mergeRecommendationCandidates(existing, incoming) {
  const byKey = new Map();
  for (const candidate of existing?.candidates ?? []) {
    const key = candidateKey(candidate);
    if (key) {
      byKey.set(key, candidate);
    }
  }
  for (const candidate of incoming?.candidates ?? []) {
    const key = candidateKey(candidate);
    if (key) {
      byKey.set(key, candidate);
    }
  }
  return {
    ...(existing ?? {}),
    ...incoming,
    candidates: [...byKey.values()].sort((left, right) => {
      const encoderOrder = encoderRank(left.encoder) - encoderRank(right.encoder);
      if (encoderOrder !== 0) {
        return encoderOrder;
      }
      return Number(right.quality_value) - Number(left.quality_value);
    }),
    manual_selected: true,
  };
}

function candidateKey(candidate) {
  const qualityValue = Number(candidate?.quality_value);
  if (Number.isNaN(qualityValue)) {
    return "";
  }
  return `${candidate?.encoder || ANALYSIS_ENCODER}:${qualityValue}`;
}

  /** Drop bulky sample matrices before session autosave; retain A/B window timestamps. */
export function compactAnalysisForSession(result) {
  if (!result) {
    return null;
  }
  const compactOne = (recommendation) => {
    if (!recommendation || typeof recommendation !== "object") {
      return null;
    }
    const {
      size_windows: _sizeWindows,
      phase_timings: _phaseTimings,
      matched_history: _matchedHistory,
      candidates,
      ...rest
    } = recommendation;
    const slimCandidates = Array.isArray(candidates)
      ? candidates.map((candidate) => ({
        quality_value: candidate?.quality_value,
        encoder: candidate?.encoder,
        estimated_output_size_bytes: candidate?.estimated_output_size_bytes,
        estimated_savings_bytes: candidate?.estimated_savings_bytes,
        estimated_savings_ratio: candidate?.estimated_savings_ratio,
        vmaf_score: candidate?.vmaf_score,
        vmaf_min_score: candidate?.vmaf_min_score,
      }))
      : undefined;
    return slimCandidates ? { ...rest, candidates: slimCandidates } : { ...rest };
  };
  const recommendations = (result.recommendations ?? [])
    .map(compactOne)
    .filter(Boolean);
  const bySource = {};
  for (const recommendation of recommendations) {
    if (recommendation.source_path) {
      bySource[recommendation.source_path] = recommendation;
    }
  }
  for (const [path, recommendation] of Object.entries(result.by_source ?? {})) {
    if (!bySource[path]) {
      const compact = compactOne(recommendation);
      if (compact) {
        bySource[path] = { ...compact, source_path: compact.source_path || path };
      }
    }
  }
  return {
    ...result,
    recommendations: Object.values(bySource),
    by_source: bySource,
  };
}

export function normalizeAnalysisResult(result) {
  if (!result) {
    return result;
  }
  const bySource = normalizedRecommendations(result);
  const recommendations = Object.values(bySource);
  return {
    ...result,
    recommendations,
    by_source: bySource,
    summary: analysisSummary(recommendations),
  };
}

export function analysisSummary(recommendations) {
  return {
    total: recommendations.length,
    recommended: recommendations.filter((item) => item.status === "recommended").length,
    not_worth: recommendations.filter((item) => item.status === "not_worth").length,
    already_tried: recommendations.filter((item) => item.status === "already_tried").length,
    error: recommendations.filter((item) => item.status === "error").length,
  };
}
