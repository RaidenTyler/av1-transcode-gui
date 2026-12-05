from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Sequence

from .analysis_results import merge_analysis_results
from .inventory import (
    merge_json_fields,
    normalize_path_identity,
    normalized_path_set,
    scan_item_map,
)
from .session import SessionStore, normalize_session


class InventoryRecoveryConflict(RuntimeError):
    pass


@dataclass(frozen=True)
class InventoryRecoveryReport:
    changed: bool
    inventory_count: int
    analysis_count: int


def repair_inventory(
    store: SessionStore,
    *,
    expected_paths: Sequence[str],
    scan_sources: Sequence[dict[str, Any]],
    analysis_sources: Sequence[dict[str, Any] | None] = (),
    explicit_removals: Iterable[str] = (),
    expected_count: int | None = None,
) -> InventoryRecoveryReport:
    """Atomically install an asserted inventory assembled from read-only evidence."""
    expected_order: list[str] = []
    seen: set[str] = set()
    for raw_path in expected_paths:
        path = normalize_path_identity(raw_path)
        if path and path not in seen:
            seen.add(path)
            expected_order.append(path)
    removals = normalized_path_set(explicit_removals)
    expected_order = [path for path in expected_order if path not in removals]
    expected = set(expected_order)
    if expected_count is not None and len(expected_order) != expected_count:
        raise InventoryRecoveryConflict(
            f"Expected {expected_count} normalized paths, found {len(expected_order)}"
        )

    source_paths: set[str] = set()
    merged_rows: dict[str, dict[str, Any]] = {}
    scan_shell: dict[str, Any] = {}
    for source in scan_sources:
        if not isinstance(source, dict):
            continue
        scan_shell = merge_json_fields(scan_shell, source)
        order, rows = scan_item_map(source)
        source_paths.update(path for path in order if path not in removals)
        for path in order:
            if path in removals:
                continue
            merged_rows[path] = merge_json_fields(merged_rows.get(path, {}), rows[path])

    missing = sorted(expected - source_paths)
    unexpected = sorted(source_paths - expected)
    if missing or unexpected:
        detail = []
        if missing:
            detail.append(f"missing={len(missing)}")
        if unexpected:
            detail.append(f"unexpected={len(unexpected)}")
        raise InventoryRecoveryConflict("Recovery sources conflict with asserted membership: " + ", ".join(detail))
    if set(merged_rows) != expected:
        raise InventoryRecoveryConflict("Recovery rows do not exactly match asserted membership")

    current = store.load()
    recovered_scan = merge_json_fields(current.get("scan_result") or {}, scan_shell)
    recovered_scan["input_paths"] = list(expected_order)
    recovered_scan["items"] = [merged_rows[path] for path in expected_order]

    recovered_analysis: dict[str, Any] | None = None
    for source in analysis_sources:
        if not isinstance(source, dict):
            continue
        recovered_analysis = merge_analysis_results(
            recovered_analysis,
            source,
            allowed_paths=expected_order,
        )

    target = dict(current)
    target["scan_result"] = recovered_scan
    target["analysis_result"] = recovered_analysis
    ui = dict(current.get("ui") or {})
    ui["paths"] = list(expected_order)
    target["ui"] = ui
    target = normalize_session(target)

    current_semantic = dict(normalize_session(current))
    target_semantic = dict(target)
    current_semantic.pop("saved_at", None)
    target_semantic.pop("saved_at", None)
    changed = current_semantic != target_semantic
    saved = store.replace(target) if changed else current
    analysis = saved.get("analysis_result")
    by_source = analysis.get("by_source") if isinstance(analysis, dict) else None
    return InventoryRecoveryReport(
        changed=changed,
        inventory_count=len(expected_order),
        analysis_count=len(by_source) if isinstance(by_source, dict) else 0,
    )

