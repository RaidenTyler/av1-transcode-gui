from __future__ import annotations

import json
import threading
from dataclasses import asdict, dataclass
from json import JSONDecodeError
from pathlib import Path
from uuid import uuid4

from .analysis import ANALYSIS_STATUS_ALREADY_TRIED, ANALYSIS_STATUS_NOT_WORTH
from .constants import default_state_dir
from .models import JsonObject, ScanItem


@dataclass(frozen=True)
class FileIdentity:
    path: str
    size_bytes: int

    def to_dict(self) -> JsonObject:
        return asdict(self)

    @property
    def key(self) -> tuple[str, int]:
        return (self.path, self.size_bytes)


class AnalysisDecisionStore:
    def __init__(self, path: str | Path | None = None) -> None:
        if path is None:
            path = default_state_dir() / "analysis-decisions.json"
        self.path = Path(path).expanduser()
        self._lock = threading.RLock()
        self._decisions: list[JsonObject] | None = None

    def list_decisions(self) -> list[JsonObject]:
        with self._lock:
            return [dict(item) for item in self._loaded_decisions()]

    def record_not_worth(
        self,
        item: ScanItem,
        recommendation: JsonObject,
        *,
        preset: str,
        encoder: str,
    ) -> None:
        if recommendation.get("status") != ANALYSIS_STATUS_NOT_WORTH:
            return
        self.record_recommendation(
            item,
            recommendation,
            preset=preset,
            encoder=encoder,
        )

    def record_not_worth_for_identity(
        self,
        identity: FileIdentity,
        *,
        preset: str,
        encoder: str,
        reason: str,
        estimated_savings_ratio: float | None = None,
        source_path: str | None = None,
    ) -> None:
        """Persist a not-worth decision keyed by path + size (no full ScanItem required)."""
        recommendation: JsonObject = {
            "source_path": source_path or identity.path,
            "status": ANALYSIS_STATUS_NOT_WORTH,
            "reason": reason,
            "preset": preset,
            "recommended_encoder": encoder,
            "candidates": [],
        }
        if estimated_savings_ratio is not None:
            recommendation["estimated_savings_ratio"] = estimated_savings_ratio
        self.record_recommendation_for_identity(
            identity,
            recommendation,
            preset=preset,
            encoder=encoder,
        )

    def record_recommendation(
        self,
        item: ScanItem,
        recommendation: JsonObject,
        *,
        preset: str,
        encoder: str,
    ) -> None:
        identity = identity_for_item(item) or identity_for_path(item.path)
        if identity is None:
            return
        self.record_recommendation_for_identity(
            identity,
            recommendation,
            preset=preset,
            encoder=encoder,
        )

    def record_recommendation_for_identity(
        self,
        identity: FileIdentity,
        recommendation: JsonObject,
        *,
        preset: str,
        encoder: str,
    ) -> None:
        if recommendation.get("status") == ANALYSIS_STATUS_ALREADY_TRIED:
            return
        with self._lock:
            decision = {
                "identity": identity.to_dict(),
                "preset": preset,
                "encoder": encoder,
                "status": str(recommendation.get("status") or ""),
                "reason": str(recommendation.get("reason") or "Previously analyzed as not worth transcoding"),
                "recommendation": dict(recommendation),
            }
            decisions = [
                existing
                for existing in self._loaded_decisions()
                if not (
                    same_identity(existing.get("identity"), identity)
                    and str(existing.get("preset") or "") == preset
                    and str(existing.get("encoder") or "") == encoder
                )
            ]
            decisions.append(decision)
            self.write_decisions(decisions)

    def record_recommendations(
        self,
        items_by_path: dict[str, ScanItem],
        recommendations: dict[str, JsonObject],
        *,
        preset: str,
        encoder: str,
    ) -> None:
        for path, recommendation in recommendations.items():
            item = items_by_path.get(str(path))
            if item and isinstance(recommendation, dict):
                self.record_recommendation(
                    item,
                    recommendation,
                    preset=preset,
                    encoder=encoder,
                )

    def matching_decision(
        self,
        item: ScanItem,
        *,
        preset: str | None = None,
        encoder: str | None = None,
        status: str | None = None,
    ) -> JsonObject | None:
        identity = identity_for_item(item)
        if identity is None:
            return None
        matched: JsonObject | None = None
        with self._lock:
            for decision in self._loaded_decisions():
                if not same_identity(decision.get("identity"), identity):
                    continue
                if preset is not None and str(decision.get("preset") or "") != preset:
                    continue
                if encoder is not None and str(decision.get("encoder") or "") != encoder:
                    continue
                if status is not None and str(decision.get("status") or "") != status:
                    continue
                if isinstance(decision.get("recommendation"), dict):
                    matched = decision
        return dict(matched) if matched is not None else None

    def decisions_by_identity(
        self,
        *,
        preset: str | None = None,
        encoder: str | None = None,
        status: str | None = None,
    ) -> dict[tuple[str, int], JsonObject]:
        """Map (path, size_bytes) -> last matching decision. Loaded once from disk."""
        index: dict[tuple[str, int], JsonObject] = {}
        with self._lock:
            for decision in self._loaded_decisions():
                if preset is not None and str(decision.get("preset") or "") != preset:
                    continue
                if encoder is not None and str(decision.get("encoder") or "") != encoder:
                    continue
                if status is not None and str(decision.get("status") or "") != status:
                    continue
                if not isinstance(decision.get("recommendation"), dict):
                    continue
                identity = decision.get("identity")
                if not isinstance(identity, dict):
                    continue
                try:
                    key = (str(identity.get("path")), int(identity.get("size_bytes")))
                except (TypeError, ValueError):
                    continue
                index[key] = decision
        return {key: dict(value) for key, value in index.items()}

    def cached_recommendations(
        self,
        items: list[ScanItem],
        *,
        preset: str,
        encoder: str,
    ) -> dict[str, JsonObject]:
        index = self.decisions_by_identity(preset=preset, encoder=encoder)
        recommendations: dict[str, JsonObject] = {}
        for item in items:
            identity = identity_for_item(item)
            if identity is None:
                continue
            decision = index.get(identity.key)
            if decision is None:
                continue
            recommendation = decision.get("recommendation")
            if not isinstance(recommendation, dict):
                continue
            if recommendation.get("status") == ANALYSIS_STATUS_ALREADY_TRIED:
                continue
            recommendations[item.path] = dict(recommendation)
        return recommendations

    def forget_path(self, path: str) -> bool:
        resolved = str(Path(path).expanduser())
        with self._lock:
            decisions = self._loaded_decisions()
            next_decisions = [
                decision
                for decision in decisions
                if str((decision.get("identity") or {}).get("path") or "") != resolved
            ]
            if len(next_decisions) == len(decisions):
                return False
            self.write_decisions(next_decisions)
            return True

    def prune(
        self,
        *,
        max_entries: int = 5000,
        drop_missing_paths: bool = True,
    ) -> dict[str, int]:
        """Drop decisions for missing paths and cap total retained entries.

        Keeps the newest entries when capping (list order is append-last-write).
        """
        max_keep = max(0, int(max_entries))
        with self._lock:
            decisions = list(self._loaded_decisions())
            before = len(decisions)
            kept: list[JsonObject] = []
            dropped_missing = 0
            for decision in decisions:
                identity = decision.get("identity")
                if not isinstance(identity, dict):
                    continue
                path = str(identity.get("path") or "")
                if drop_missing_paths and path:
                    try:
                        if not Path(path).expanduser().exists():
                            dropped_missing += 1
                            continue
                    except OSError:
                        dropped_missing += 1
                        continue
                kept.append(decision)
            dropped_cap = 0
            if max_keep and len(kept) > max_keep:
                dropped_cap = len(kept) - max_keep
                kept = kept[-max_keep:]
            if len(kept) != before:
                self.write_decisions(kept)
            return {
                "before": before,
                "after": len(kept),
                "dropped_missing": dropped_missing,
                "dropped_cap": dropped_cap,
            }

    def write_decisions(self, decisions: list[JsonObject]) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            payload = {"decisions": decisions}
            temp_path = self.path.with_name(f"{self.path.name}.{uuid4().hex}.tmp")
            temp_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            temp_path.replace(self.path)
            self._decisions = [dict(item) for item in decisions if isinstance(item, dict)]

    def _loaded_decisions(self) -> list[JsonObject]:
        if self._decisions is not None:
            return self._decisions
        if not self.path.exists():
            self._decisions = []
            return self._decisions
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, JSONDecodeError):
            self._decisions = []
            return self._decisions
        if not isinstance(payload, dict):
            self._decisions = []
            return self._decisions
        decisions = payload.get("decisions", [])
        self._decisions = [dict(item) for item in decisions if isinstance(item, dict)]
        return self._decisions


def identity_for_path(path: str) -> FileIdentity | None:
    from .inventory import normalize_path_identity

    file_path = Path(normalize_path_identity(path))
    try:
        stat = file_path.stat()
    except OSError:
        return None
    return FileIdentity(path=str(file_path), size_bytes=stat.st_size)


def identity_for_item(item: ScanItem) -> FileIdentity | None:
    """Build identity from scan metadata (no disk I/O).

    Decision matching is keyed by path + size. Re-using the probe-time size avoids
    re-statting the whole library after every scan; a re-download that changes size
    produces a new scan item size and naturally misses the old decision.
    """
    from .inventory import normalize_path_identity

    path = normalize_path_identity(item.path or "")
    if not path:
        return None
    try:
        size_bytes = int(item.size_bytes)
    except (TypeError, ValueError):
        return None
    return FileIdentity(path=path, size_bytes=size_bytes)


def same_identity(payload: object, identity: FileIdentity) -> bool:
    if not isinstance(payload, dict):
        return False
    try:
        return (
            str(payload.get("path")) == identity.path
            and int(payload.get("size_bytes")) == identity.size_bytes
        )
    except (TypeError, ValueError):
        return False
