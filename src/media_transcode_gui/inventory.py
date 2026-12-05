from __future__ import annotations

import os
from copy import deepcopy
from pathlib import Path
from typing import Any, Iterable


def normalize_path_identity(path: str | Path) -> str:
    """Return the app's one lexical identity for a source path.

    This deliberately does not resolve symlinks or touch the media filesystem.
    """
    text = os.path.expanduser(str(path).strip())
    if not text:
        return ""
    return os.path.normcase(os.path.abspath(os.path.normpath(text)))


def normalized_path_set(paths: Iterable[str | Path]) -> set[str]:
    return {
        identity
        for path in paths
        if (identity := normalize_path_identity(path))
    }


def merge_json_fields(existing: Any, incoming: Any) -> Any:
    """Merge present incoming fields without treating absence as deletion."""
    if not isinstance(existing, dict) or not isinstance(incoming, dict):
        return deepcopy(incoming)
    merged = deepcopy(existing)
    for key, value in incoming.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = merge_json_fields(merged[key], value)
        else:
            merged[key] = deepcopy(value)
    return merged


def scan_item_map(scan: dict[str, Any] | None) -> tuple[list[str], dict[str, dict[str, Any]]]:
    order: list[str] = []
    by_path: dict[str, dict[str, Any]] = {}
    items = scan.get("items") if isinstance(scan, dict) else None
    for raw in items if isinstance(items, list) else []:
        if not isinstance(raw, dict):
            continue
        identity = normalize_path_identity(raw.get("path") or "")
        if not identity:
            continue
        item = dict(raw)
        item["path"] = identity
        if item.get("root_path"):
            item["root_path"] = normalize_path_identity(item["root_path"])
        if identity not in by_path:
            order.append(identity)
            by_path[identity] = item
        else:
            by_path[identity] = merge_json_fields(by_path[identity], item)
    return order, by_path


def inventory_paths(scan: dict[str, Any] | None) -> list[str]:
    order, _by_path = scan_item_map(scan)
    return order


def merge_scan_rows(
    existing: dict[str, Any] | None,
    incoming: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Use incoming membership/order while preserving richer existing row fields."""
    if not isinstance(incoming, dict):
        return None
    old_order, old_by_path = scan_item_map(existing)
    new_order, new_by_path = scan_item_map(incoming)
    merged = merge_json_fields(existing or {}, incoming)
    merged["items"] = [
        merge_json_fields(old_by_path.get(path, {}), new_by_path[path])
        for path in new_order
    ]
    input_paths: list[str] = []
    seen: set[str] = set()
    for value in incoming.get("input_paths") or []:
        identity = normalize_path_identity(value)
        if identity and identity not in seen:
            seen.add(identity)
            input_paths.append(identity)
    merged["input_paths"] = input_paths
    if not new_order and old_order and not isinstance(incoming.get("items"), list):
        merged["items"] = [old_by_path[path] for path in old_order]
    return merged

