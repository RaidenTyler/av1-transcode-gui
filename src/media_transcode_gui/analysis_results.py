from __future__ import annotations

from typing import Any

from .inventory import merge_json_fields, normalize_path_identity, normalized_path_set


def analysis_result_from_recommendations(
    recommendations_by_source: dict[str, dict[str, Any]],
    *,
    preset: str,
) -> dict[str, Any]:
    recommendations = [
        dict(recommendation)
        for recommendation in recommendations_by_source.values()
        if isinstance(recommendation, dict)
    ]
    return {
        "preset": preset,
        "summary": {
            "total": len(recommendations),
            "recommended": sum(1 for item in recommendations if item.get("status") == "recommended"),
            "not_worth": sum(1 for item in recommendations if item.get("status") == "not_worth"),
            "already_tried": sum(1 for item in recommendations if item.get("status") == "already_tried"),
            "error": sum(1 for item in recommendations if item.get("status") == "error"),
        },
        "recommendations": recommendations,
        "by_source": recommendations_by_source,
    }


def merge_analysis_recommendation(
    result: dict[str, Any] | None,
    recommendation: dict[str, Any],
    *,
    preset: str,
) -> dict[str, Any]:
    by_source = dict(result.get("by_source") or {}) if isinstance(result, dict) else {}
    by_source[str(recommendation["source_path"])] = recommendation
    return analysis_result_from_recommendations(by_source, preset=preset)


def merge_analysis_results(
    existing: dict[str, Any] | None,
    incoming: dict[str, Any] | None,
    *,
    allowed_paths: list[str] | set[str] | tuple[str, ...] | None = None,
    preserve_manual: bool = True,
) -> dict[str, Any] | None:
    """Merge job results into saved rows without letting job scope define membership.

    ``preserve_manual`` keeps a manual CQ pick or manual not-worth decision only
    when the incoming row is the same analysis generation (matching
    ``analyzed_at``) — e.g. status polls that re-apply a result after the
    the user overrode it. A *new* analysis stamp always replaces a stale manual
    decision from an older run.
    """
    if not isinstance(incoming, dict):
        return existing
    same_preset = (
        isinstance(existing, dict)
        and existing.get("preset") == incoming.get("preset")
    )
    base = existing if same_preset else None
    by_source: dict[str, dict[str, Any]] = {}
    had_rows = False
    for result in (base, incoming):
        raw_by_source = result.get("by_source") if isinstance(result, dict) else None
        if not isinstance(raw_by_source, dict):
            continue
        had_rows = had_rows or bool(raw_by_source)
        for raw_path, raw_recommendation in raw_by_source.items():
            if not isinstance(raw_recommendation, dict):
                continue
            path = normalize_path_identity(
                raw_recommendation.get("source_path") or raw_path
            )
            if not path:
                continue
            recommendation = dict(raw_recommendation)
            recommendation["source_path"] = path
            previous = by_source.get(path)
            if (
                result is incoming
                and should_preserve_manual_recommendation(
                    previous, recommendation, preserve_manual=preserve_manual
                )
            ):
                continue
            by_source[path] = _merge_recommendation_row(
                previous,
                recommendation,
                replace=not preserve_manual and result is incoming,
            )

    if allowed_paths is not None:
        allowed = normalized_path_set(allowed_paths)
        by_source = {
            path: recommendation
            for path, recommendation in by_source.items()
            if path in allowed
        }

    merged = merge_json_fields(base or {}, incoming)
    if not by_source and not had_rows:
        merged["recommendations"] = []
        merged["by_source"] = {}
        return merged
    rebuilt = analysis_result_from_recommendations(
        by_source,
        preset=str(incoming.get("preset") or (base or {}).get("preset") or "efficient"),
    )
    merged.update(rebuilt)
    return merged


def has_analysis_rows(result: dict[str, Any] | None) -> bool:
    if not isinstance(result, dict):
        return False
    by_source = result.get("by_source")
    return isinstance(by_source, dict) and bool(by_source)


def should_preserve_manual_recommendation(
    previous: dict[str, Any] | None,
    incoming: dict[str, Any],
    *,
    preserve_manual: bool = True,
) -> bool:
    """Keep a manual user decision for re-applies of the same analysis stamp."""
    if not preserve_manual or not isinstance(previous, dict):
        return False
    if not (previous.get("manual_selected") or previous.get("manual_not_worth")):
        return False
    if incoming.get("manual_selected"):
        return False
    existing_analyzed = str(previous.get("analyzed_at") or "")
    incoming_analyzed = str(incoming.get("analyzed_at") or "")
    if incoming_analyzed and existing_analyzed and incoming_analyzed == existing_analyzed:
        return True
    if incoming_analyzed and incoming_analyzed != existing_analyzed:
        return False
    return True


def _merge_recommendation_row(
    previous: dict[str, Any] | None,
    incoming: dict[str, Any],
    *,
    replace: bool = False,
) -> dict[str, Any]:
    if replace or not previous:
        merged = dict(incoming)
    else:
        merged = merge_json_fields(previous, incoming)
    # Field-merge keeps keys only present on the previous row. Sticky manual
    # flags must not survive a non-manual update that was allowed to apply.
    if not incoming.get("manual_selected"):
        merged.pop("manual_selected", None)
    if not incoming.get("manual_not_worth"):
        merged.pop("manual_not_worth", None)
    return merged
