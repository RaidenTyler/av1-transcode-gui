"""Plain-English operator messages for common backend reasons.

UI should prefer these labels/actions over raw technical strings when present.
"""

from __future__ import annotations

from typing import Any

JsonObject = dict[str, Any]


def operator_message_for_reason(reason: str | None) -> JsonObject:
    text = (reason or "").strip()
    lower = text.lower()
    if not text:
        return {"label": "", "action": None, "kind": "info"}

    if "changed since plan" in lower or "re-scan and re-analyze" in lower:
        return {
            "label": "Source file changed since this plan was built",
            "detail": text,
            "action": "rescan",
            "action_label": "Re-scan this file",
            "kind": "stale_source",
        }
    if "source file is missing" in lower:
        return {
            "label": "Source file is missing",
            "detail": text,
            "action": "rescan",
            "action_label": "Re-scan folder",
            "kind": "stale_source",
        }
    if "not enough savings" in lower or "savings is below" in lower:
        return {
            "label": "Not enough savings to replace the original",
            "detail": text,
            "action": None,
            "action_label": None,
            "kind": "not_enough_savings",
        }
    if "already tried" in lower or "previously analyzed" in lower:
        return {
            "label": "Already analyzed — skipped",
            "detail": text,
            "action": None,
            "action_label": None,
            "kind": "already_tried",
        }
    if "already replaced" in lower:
        return {
            "label": "Original already replaced",
            "detail": text,
            "action": None,
            "action_label": None,
            "kind": "already_replaced",
        }
    if "output is not hevc or av1" in lower or "validation failed" in lower:
        return {
            "label": "Output failed validation",
            "detail": text,
            "action": None,
            "action_label": None,
            "kind": "validation_failed",
        }
    return {"label": text, "detail": text, "action": None, "action_label": None, "kind": "info"}


def annotate_job_payload(job: dict[str, Any]) -> dict[str, Any]:
    """Attach operator_* fields without changing core job status fields."""
    if not isinstance(job, dict):
        return {}
    out = dict(job)
    reason = out.get("reason") or out.get("cleanup_result") or out.get("analysis_reason")
    message = operator_message_for_reason(str(reason) if reason else None)
    if message.get("label"):
        out["operator_message"] = message
    return out
