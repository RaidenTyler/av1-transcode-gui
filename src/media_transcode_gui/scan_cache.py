from __future__ import annotations

import json
import threading
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from uuid import uuid4

from .constants import AV1_CODECS, HEVC_CODECS, default_state_dir
from .models import JsonObject, ScanItem, ScanResult
from .inventory import normalize_path_identity
from .scan import CancelCheck, ProbeFn, ProgressCallback, ScanCanceled, iter_input_files, scan_paths
from .scan_filters import ScanFilters


@dataclass(frozen=True)
class CachedFileIdentity:
    path: str
    size_bytes: int
    mtime_ns: int

    def to_dict(self) -> JsonObject:
        return asdict(self)


class ScanCacheStore:
    def __init__(self, path: str | Path | None = None) -> None:
        if path is None:
            path = default_state_dir() / "scan-cache.json"
        self.path = Path(path).expanduser()
        self._lock = threading.RLock()

    def scan(
        self,
        input_paths: list[str | Path],
        *,
        include_subfolders: bool,
        skip_hevc: bool,
        filters: ScanFilters | None,
        probe: ProbeFn,
        skip_av1: bool = True,
        progress_callback: ProgressCallback | None = None,
        should_cancel: CancelCheck | None = None,
    ) -> ScanResult:
        cache_root = cacheable_root(input_paths)
        if cache_root is None:
            return scan_paths(
                input_paths,
                include_subfolders=include_subfolders,
                skip_hevc=skip_hevc,
                skip_av1=skip_av1,
                filters=filters,
                probe=probe,
                progress_callback=progress_callback,
                should_cancel=should_cancel,
            )

        key = cache_key(cache_root, include_subfolders)
        identities = folder_identities(
            cache_root,
            include_subfolders,
            progress_callback=progress_callback,
            should_cancel=should_cancel,
        )
        identity_payload = [item.to_dict() for item in identities]
        cached = self._load_entry(key)
        if (
            cached
            and cached.get("identities") == identity_payload
            and not cache_entry_needs_reprobe(cached)
        ):
            _emit_progress(progress_callback, "probing", len(identities), len(identities))
            return result_from_cached_entry(
                cached,
                skip_hevc=skip_hevc,
                skip_av1=skip_av1,
                filters=filters,
            )

        raw_result = scan_with_cached_items(
            cache_root,
            include_subfolders=include_subfolders,
            identities=identities,
            cached=cached,
            probe=probe,
            progress_callback=progress_callback,
            should_cancel=should_cancel,
        )
        self._write_entry(
            key,
            {
                "root": str(cache_root),
                "include_subfolders": include_subfolders,
                "identities": identity_payload,
                "scan_result": raw_result.to_dict(),
            },
        )
        return result_from_cached_entry(
            self._load_entry(key) or {},
            skip_hevc=skip_hevc,
            skip_av1=skip_av1,
            filters=filters,
        )

    def _load_payload(self) -> JsonObject:
        with self._lock:
            if not self.path.exists():
                return {"entries": {}}
            try:
                payload = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                return {"entries": {}}
            return payload if isinstance(payload, dict) else {"entries": {}}

    def _load_entry(self, key: str) -> JsonObject | None:
        entries = self._load_payload().get("entries")
        if not isinstance(entries, dict):
            return None
        entry = entries.get(key)
        return dict(entry) if isinstance(entry, dict) else None

    def _write_entry(self, key: str, entry: JsonObject) -> None:
        with self._lock:
            payload = self._load_payload()
            entries = payload.get("entries")
            if not isinstance(entries, dict):
                entries = {}
            entries[key] = entry
            payload["entries"] = entries
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temp_path = self.path.with_name(f"{self.path.name}.{uuid4().hex}.tmp")
            temp_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            temp_path.replace(self.path)


def cacheable_root(input_paths: list[str | Path]) -> Path | None:
    if len(input_paths) != 1:
        return None
    root = Path(normalize_path_identity(input_paths[0]))
    if not root.exists() or not root.is_dir():
        return None
    return root


def cache_key(root: Path, include_subfolders: bool) -> str:
    return f"{root}|recursive={int(include_subfolders)}"


def folder_identities(
    root: Path,
    include_subfolders: bool,
    *,
    progress_callback: ProgressCallback | None = None,
    should_cancel: CancelCheck | None = None,
) -> list[CachedFileIdentity]:
    identities = []
    for source, _, _ in iter_input_files([root], include_subfolders):
        _raise_if_canceled(should_cancel)
        try:
            stat = source.stat()
        except OSError:
            continue
        identities.append(
            CachedFileIdentity(
                path=str(source),
                size_bytes=stat.st_size,
                mtime_ns=stat.st_mtime_ns,
            )
        )
        _emit_progress(progress_callback, "discovering", len(identities), 0)
    identities.sort(key=lambda item: item.path)
    return identities


def scan_with_cached_items(
    root: Path,
    *,
    include_subfolders: bool,
    identities: list[CachedFileIdentity],
    cached: JsonObject | None,
    probe: ProbeFn,
    progress_callback: ProgressCallback | None = None,
    should_cancel: CancelCheck | None = None,
) -> ScanResult:
    cached_items = cached_scan_items_by_path(cached)
    cached_identities = cached_identities_by_path(cached)
    items = []
    total = len(identities)
    _emit_progress(progress_callback, "probing", 0, total)
    for done, identity in enumerate(identities, start=1):
        _raise_if_canceled(should_cancel)
        cached_item = cached_items.get(identity.path)
        cached_identity = cached_identities.get(identity.path)
        if (
            cached_item
            and cached_identity == identity.to_dict()
            and not should_reprobe_cached_item(cached_item)
        ):
            items.append(cached_item)
            _emit_progress(progress_callback, "probing", done, total)
            continue
        items.append(scan_one_file(root, identity.path, probe=probe))
        _emit_progress(progress_callback, "probing", done, total)
    return ScanResult(
        input_paths=[str(root)],
        include_subfolders=include_subfolders,
        skip_hevc=False,
        items=items,
    )


def _raise_if_canceled(should_cancel: CancelCheck | None) -> None:
    if should_cancel and should_cancel():
        raise ScanCanceled("Scan canceled")


def _emit_progress(
    progress_callback: ProgressCallback | None,
    phase: str,
    done: int,
    total: int,
) -> None:
    if progress_callback:
        progress_callback({"phase": phase, "done": done, "total": total})


def cached_scan_items_by_path(cached: JsonObject | None) -> dict[str, ScanItem]:
    if not cached or "scan_result" not in cached:
        return {}
    try:
        raw_result = ScanResult.from_dict(dict(cached["scan_result"]))
    except (KeyError, TypeError, ValueError):
        return {}
    return {item.path: item for item in raw_result.items}


def cache_entry_needs_reprobe(cached: JsonObject | None) -> bool:
    return any(should_reprobe_cached_item(item) for item in cached_scan_items_by_path(cached).values())


def cached_identities_by_path(cached: JsonObject | None) -> dict[str, JsonObject]:
    identities = (cached or {}).get("identities")
    if not isinstance(identities, list):
        return {}
    return {
        str(identity.get("path")): dict(identity)
        for identity in identities
        if isinstance(identity, dict) and identity.get("path")
    }


def should_reprobe_cached_item(item: ScanItem) -> bool:
    return item.extension == "" and item.action == "skip" and item.reason == "Unsupported file type"


def scan_one_file(root: Path, path: str, *, probe: ProbeFn) -> ScanItem:
    source = Path(path)
    result = scan_paths(
        [source],
        include_subfolders=False,
        skip_hevc=False,
        skip_av1=False,
        filters=None,
        probe=probe,
    )
    item = result.items[0]
    try:
        relative_path = source.relative_to(root)
    except ValueError:
        relative_path = Path(source.name)
    return replace(
        item,
        root_path=str(root),
        relative_path=str(relative_path),
    )


def result_from_cached_entry(
    entry: JsonObject,
    *,
    skip_hevc: bool,
    filters: ScanFilters | None,
    skip_av1: bool = True,
) -> ScanResult:
    raw_result = ScanResult.from_dict(dict(entry["scan_result"]))
    items = []
    excluded_count = 0
    for item in raw_result.items:
        next_item = apply_skip_output_codecs(item, skip_hevc=skip_hevc, skip_av1=skip_av1)
        if filters and filters.active() and not filters.matches_extension(next_item.extension):
            excluded_count += 1
            continue
        if filters and filters.active() and not filters.matches_size(next_item.size_bytes):
            excluded_count += 1
            continue
        if filters and filters.active() and not filters.matches_item(next_item):
            excluded_count += 1
            continue
        items.append(next_item)

    filter_summary = None
    if filters and filters.active():
        filter_summary = {
            "excluded": excluded_count,
            "matched": len(items),
            "filters": filters.to_dict(),
            "cached": True,
        }
    return ScanResult(
        input_paths=raw_result.input_paths,
        include_subfolders=raw_result.include_subfolders,
        skip_hevc=skip_hevc,
        skip_av1=skip_av1,
        items=items,
        filters=filters.to_dict() if filters and filters.active() else None,
        filter_summary=filter_summary,
    )


def apply_skip_output_codecs(item: ScanItem, *, skip_hevc: bool, skip_av1: bool) -> ScanItem:
    if item.action in {"convert", "skip"} and item.codec_name:
        codec_name = item.codec_name.lower()
        if skip_av1 and codec_name in AV1_CODECS:
            return replace(item, action="skip", reason="Already AV1")
        if skip_hevc and codec_name in HEVC_CODECS:
            return replace(item, action="skip", reason="Already HEVC")
    if (
        item.action == "skip"
        and item.reason == "Already AV1"
        and not skip_av1
    ):
        return replace(item, action="convert", reason="Needs transcode")
    if (
        item.action == "skip"
        and item.reason == "Already HEVC"
        and not skip_hevc
    ):
        return replace(item, action="convert", reason="Needs transcode")
    return item
