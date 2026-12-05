"""Shrink API/session/history payloads without changing behavior.

History runs were embedding full analysis recommendations (candidates × windows ×
every scanned path) into each run's settings. That made history.json
and GET /history very large, which slowed the UI down.

Compact forms keep fields the UI and cleanup/plan paths need; sample matrices and
paths not in the run are dropped.
"""

from __future__ import annotations

from typing import Any

JsonObject = dict[str, Any]

_RECOMMENDATION_KEYS = (
    "source_path",
    "status",
    "preset",
    "analyzed_at",
    "target_savings_min",
    "target_savings_max",
    "recommended_cq",
    "recommended_encoder",
    "estimated_output_size_bytes",
    "estimated_savings_bytes",
    "estimated_savings_ratio",
    "reason",
    "manual_selected",
    "manual_not_worth",
)

_CANDIDATE_KEYS = (
    "quality_value",
    "encoder",
    "estimated_output_size_bytes",
    "estimated_savings_bytes",
    "estimated_savings_ratio",
    "vmaf_score",
    "vmaf_min_score",
)


def compact_recommendation(
    recommendation: Any,
    *,
    preserve_candidates: bool = False,
    preserve_windows: bool = False,
) -> JsonObject | None:
    if not isinstance(recommendation, dict):
        return None
    out: JsonObject = {
        key: recommendation[key]
        for key in _RECOMMENDATION_KEYS
        if key in recommendation
    }
    if "source_path" in recommendation and "source_path" not in out:
        out["source_path"] = recommendation["source_path"]
    if preserve_windows and isinstance(recommendation.get("windows"), list):
        out["windows"] = recommendation["windows"]

    candidates_in = recommendation.get("candidates")
    if not isinstance(candidates_in, list):
        return out

    slim_candidates: list[JsonObject] = []
    for candidate in candidates_in:
        if not isinstance(candidate, dict):
            continue
        slim = {key: candidate[key] for key in _CANDIDATE_KEYS if key in candidate}
        if slim:
            slim_candidates.append(slim)

    recommended_cq = recommendation.get("recommended_cq")
    recommended_encoder = str(
        recommendation.get("recommended_encoder") or "av1_nvenc"
    )
    if not slim_candidates:
        return out
    if preserve_candidates:
        out["candidates"] = slim_candidates
        return out
    # Run history only needs the selected candidate; the live session does not.
    if recommended_cq is not None:
        matched = [
            candidate
            for candidate in slim_candidates
            if candidate.get("quality_value") == recommended_cq
            and str(candidate.get("encoder") or "av1_nvenc") == recommended_encoder
        ]
        out["candidates"] = matched or slim_candidates[:1]
    else:
        out["candidates"] = slim_candidates[:1]
    return out


def compact_analysis_result(result: Any) -> JsonObject | None:
    if result is None:
        return None
    if not isinstance(result, dict):
        return None

    recommendations: list[JsonObject] = []
    for item in result.get("recommendations") or []:
        compact = compact_recommendation(
            item,
            preserve_candidates=True,
            preserve_windows=True,
        )
        if compact is not None:
            recommendations.append(compact)

    by_source: JsonObject = {}
    raw_by_source = result.get("by_source")
    if isinstance(raw_by_source, dict) and raw_by_source:
        for path, item in raw_by_source.items():
            compact = compact_recommendation(
                item,
                preserve_candidates=True,
                preserve_windows=True,
            )
            if compact is not None:
                compact.setdefault("source_path", str(path))
                by_source[str(path)] = compact
    if not by_source:
        for item in recommendations:
            path = item.get("source_path")
            if path:
                by_source[str(path)] = item

    out = dict(result)
    out["recommendations"] = recommendations
    out["by_source"] = by_source
    return out


def compact_run_settings(
    settings: Any,
    *,
    job_source_paths: set[str] | None = None,
) -> JsonObject:
    if not isinstance(settings, dict):
        return {}
    out = dict(settings)
    recommendations = out.get("analysis_recommendations")
    if not isinstance(recommendations, dict) or not recommendations:
        return out

    paths = job_source_paths
    slim: JsonObject = {}
    for path, recommendation in recommendations.items():
        path_key = str(path)
        if paths is not None and path_key not in paths:
            continue
        compact = compact_recommendation(recommendation)
        if compact is not None:
            compact.setdefault("source_path", path_key)
            slim[path_key] = compact
    out["analysis_recommendations"] = slim
    return out


def compact_run_dict(run: Any) -> JsonObject:
    if not isinstance(run, dict):
        return {}
    out = dict(run)
    jobs = out.get("jobs") if isinstance(out.get("jobs"), list) else []
    paths = {
        str(job.get("source_path"))
        for job in jobs
        if isinstance(job, dict) and job.get("source_path")
    }
    if isinstance(out.get("settings"), dict):
        out["settings"] = compact_run_settings(out["settings"], job_source_paths=paths)
    return out
