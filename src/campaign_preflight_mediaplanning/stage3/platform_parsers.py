import csv
import json
import re
import sys
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

SRC_DIR = Path(__file__).resolve().parents[2]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from utils.schema import FieldStatus, FrequencyCap, LineItem, PlatformSnapshot, TrackingTag


@dataclass
class AdaptedEntity:
    line_id: Optional[str]
    entity_path: str
    entity_status: str  # "ACTIVE" | "PAUSED" | "DRAFT" | "UNKNOWN"
    normalized_line: LineItem
    raw_fields: Dict[str, Any] = field(default_factory=dict)


def extract_line_id_from_name(name: str, known_line_ids: List[str]) -> Optional[str]:
    lower = name.lower()
    for lid in sorted(known_line_ids, key=len, reverse=True):
        if re.search(rf"(?<![a-z0-9]){re.escape(lid.lower())}(?![a-z0-9])", lower):
            return lid
    return None


class BasePlatformParser(ABC):
    @abstractmethod
    def can_handle(self, source: Union[Path, str, Dict[str, Any], PlatformSnapshot]) -> bool:
        raise NotImplementedError

    @abstractmethod
    def parse(self, source: Union[Path, str, Dict[str, Any], PlatformSnapshot]) -> PlatformSnapshot:
        raise NotImplementedError


class JsonSnapshotParser(BasePlatformParser):
    """Parses standardized JSON PlatformSnapshot files or dicts."""

    def can_handle(self, source: Union[Path, str, Dict[str, Any], PlatformSnapshot]) -> bool:
        if isinstance(source, (PlatformSnapshot, dict)):
            return True
        if isinstance(source, (Path, str)):
            p = Path(source)
            return p.suffix.lower() == ".json" and p.exists()
        return False

    def parse(self, source: Union[Path, str, Dict[str, Any], PlatformSnapshot]) -> PlatformSnapshot:
        if isinstance(source, PlatformSnapshot):
            return source
        if isinstance(source, dict):
            return PlatformSnapshot.model_validate(source)
        return PlatformSnapshot.model_validate_json(Path(source).read_text(encoding="utf-8"))


class BulkCsvPlatformParser(BasePlatformParser):
    """
    Parses real bulk-setup CSV exports from Google Ads Editor, Meta Ads Manager, or DV360 SDF
    into a unified PlatformSnapshot.
    """

    def can_handle(self, source: Union[Path, str, Dict[str, Any], PlatformSnapshot]) -> bool:
        if isinstance(source, (Path, str)) and not isinstance(source, dict):
            p = Path(source)
            return p.suffix.lower() == ".csv" and p.exists()
        return False

    def parse(self, source: Union[Path, str, Dict[str, Any], PlatformSnapshot]) -> PlatformSnapshot:
        path = Path(source)
        with path.open("r", encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))

        headers_lower = {h.lower().strip() for h in (rows[0].keys() if rows else [])}
        if "io budget" in headers_lower or "line item id" in headers_lower:
            platform = "DV360"
        elif "ad set name" in headers_lower or "ad set lifetime budget" in headers_lower:
            platform = "META"
        else:
            platform = "GOOGLE"

        entities: List[Dict[str, Any]] = []
        for r in rows:
            norm = {k.lower().strip(): (v.strip() if v else "") for k, v in r.items()}
            name = (
                norm.get("line item")
                or norm.get("ad set name")
                or norm.get("campaign")
                or norm.get("entity_name")
                or ""
            )
            if not name:
                continue

            raw_budget = (
                norm.get("line item budget")
                or norm.get("ad set lifetime budget")
                or norm.get("campaign budget")
                or norm.get("budget")
            )
            budget_val = float(re.sub(r"[^0-9.]", "", raw_budget)) if raw_budget else None

            excl_raw = norm.get("excluded locations") or norm.get("geo exclusions") or ""
            exclusions = [x.strip().upper() for x in re.split(r"[;,|]", excl_raw) if x.strip()]

            incl_raw = norm.get("targeted locations") or norm.get("geo inclusions") or "US"
            inclusions = [x.strip().upper() for x in re.split(r"[;,|]", incl_raw) if x.strip()]

            tag_id = norm.get("floodlight id") or norm.get("pixel id") or norm.get("conversion tag") or None
            tag_type = "floodlight" if platform == "DV360" else ("meta_pixel" if platform == "META" else "ga4")

            entities.append(
                {
                    "entity_name": name,
                    "entity_path": f"{platform}:{path.stem}/{name}",
                    "status": (norm.get("status") or "ACTIVE").upper(),
                    "channel": (norm.get("channel") or norm.get("campaign type") or "other").lower(),
                    "allocated_budget_usd": budget_val,
                    "start_date": norm.get("start date") or None,
                    "end_date": norm.get("end date") or None,
                    "geo_inclusions": inclusions,
                    "geo_exclusions": exclusions,
                    "landing_page_url": norm.get("final url") or norm.get("website url") or None,
                    "tracking": [{"type": tag_type, "tag_id": tag_id}] if tag_id else [],
                }
            )

        return PlatformSnapshot(
            platform=platform,  # type: ignore[arg-type]
            account_id=path.stem,
            snapshot_timestamp=json.dumps(path.stat().st_mtime),
            raw_entities=entities,
        )


class PlatformAdapterRegistry:
    def __init__(self) -> None:
        self._parsers: List[BasePlatformParser] = []

    def register(self, parser: BasePlatformParser) -> "PlatformAdapterRegistry":
        self._parsers.append(parser)
        return self

    def parse_snapshot(self, source: Union[Path, str, Dict[str, Any], PlatformSnapshot]) -> PlatformSnapshot:
        for parser in self._parsers:
            if parser.can_handle(source):
                return parser.parse(source)
        raise ValueError(f"No registered platform parser can handle source: {source}")


def build_default_platform_registry() -> PlatformAdapterRegistry:
    return (
        PlatformAdapterRegistry()
        .register(JsonSnapshotParser())
        .register(BulkCsvPlatformParser())
    )


def adapt_platform_snapshot(
    snapshot: PlatformSnapshot,
    known_line_ids: List[str],
    commission_pct: float = 0.0,
) -> Tuple[List[AdaptedEntity], List[str]]:
    export_warnings: List[str] = []
    if not snapshot.export_includes_paused:
        export_warnings.append(
            f"[{snapshot.platform}] Export filtered out PAUSED/REMOVED entities; missing lines may be hidden."
        )
    if not snapshot.export_date_range_complete:
        export_warnings.append(
            f"[{snapshot.platform}] Export used a truncated date range; lifetime spend/caps may be incomplete."
        )

    gross_multiplier = (
        1.0 / (1.0 - (commission_pct / 100.0))
        if snapshot.budget_basis == "net" and commission_pct > 0
        else 1.0
    )

    adapted: List[AdaptedEntity] = []
    for raw in snapshot.raw_entities:
        entity_name = raw.get("entity_name", "")
        explicit_lid = raw.get("line_id") or extract_line_id_from_name(entity_name, known_line_ids)
        entity_path = raw.get("entity_path") or f"{snapshot.platform}:{entity_name}"
        entity_status = raw.get("status", "ACTIVE").upper()

        raw_budget = raw.get("allocated_budget_usd")
        norm_budget = round(float(raw_budget) * gross_multiplier, 2) if raw_budget is not None else None

        raw_fcap = raw.get("frequency_cap")
        fcap_obj = (
            FrequencyCap(
                count=int(raw_fcap["count"]),
                period=raw_fcap["period"],
                unit=raw_fcap.get("unit", "user"),
            )
            if isinstance(raw_fcap, dict) and raw_fcap.get("count")
            else None
        )

        tags: List[TrackingTag] = [
            TrackingTag(
                type=t.get("type", "other"),
                tag_id=t.get("tag_id"),
                status=FieldStatus.CONFIRMED if t.get("tag_id") else FieldStatus.PENDING,
            )
            for t in raw.get("tracking", [])
        ]

        li = LineItem(
            line_id=explicit_lid or f"UNPLANNED::{entity_name}",
            platform=snapshot.platform,  # type: ignore[arg-type]
            channel=raw.get("channel", "other"),
            buy_type=raw.get("buy_type"),
            bid_value_usd=raw.get("bid_value_usd"),
            allocated_budget_usd=norm_budget,
            daily_budget_cap_usd=raw.get("daily_budget_cap_usd"),
            pacing_type=raw.get("pacing_type"),
            start_date=raw.get("start_date"),
            end_date=raw.get("end_date"),
            age_min=raw.get("age_min"),
            age_max=raw.get("age_max"),
            target_audience_raw=raw.get("audience_name"),
            geo_inclusions=list(raw.get("geo_inclusions", [])),
            geo_exclusions=list(raw.get("geo_exclusions", [])),
            frequency_cap=fcap_obj,
            frequency_cap_status=FieldStatus.CONFIRMED if fcap_obj else FieldStatus.MISSING,
            landing_page_url=raw.get("landing_page_url"),
            utm_campaign=raw.get("utm_campaign"),
            utm_template=raw.get("utm_template"),
            tracking=tags,
            creatives=[],
        )

        adapted.append(
            AdaptedEntity(
                line_id=explicit_lid,
                entity_path=entity_path,
                entity_status=entity_status,
                normalized_line=li,
                raw_fields=raw,
            )
        )

    return adapted, export_warnings