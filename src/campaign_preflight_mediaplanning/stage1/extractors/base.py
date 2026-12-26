from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Union
from pydantic import BaseModel, Field

SourceType = Literal[
    "signed_io",
    "approved_amendment",
    "client_reply",
    "email_thread",
    "draft_plan",
    "brief",
]

# Lower integer = higher legal/operational authority
AUTHORITY_MAP: Dict[SourceType, int] = {
    "signed_io": 1,
    "approved_amendment": 2,
    "client_reply": 2,
    "email_thread": 3,
    "draft_plan": 4,
    "brief": 5,
}


class ExtractedDocument(BaseModel):
    source_id: str = Field(..., description="Filename or unique message/document identifier")
    source_type: SourceType
    authority_rank: int = Field(..., description="1 = highest authority (Signed IO), 5 = lowest (Brief)")
    timestamp: Optional[str] = Field(default=None, description="ISO-8601 timestamp or file mtime for tie-breaking")
    markdown_content: str = Field(..., description="Normalized Markdown representation of the source")
    metadata: Dict[str, Any] = Field(default_factory=dict)


def infer_provenance(source_id: str, metadata: Optional[Dict[str, Any]] = None) -> tuple[SourceType, int, Optional[str]]:
    """Infers source_type, authority_rank, and timestamp from explicit metadata or filename conventions."""
    meta = metadata or {}
    if "source_type" in meta:
        stype: SourceType = meta["source_type"]
        return stype, meta.get("authority_rank", AUTHORITY_MAP[stype]), meta.get("timestamp")

    name_lower = source_id.lower()
    if "signed" in name_lower or "insertion_order" in name_lower or name_lower.startswith("io-"):
        stype = "signed_io"
    elif "amendment" in name_lower:
        stype = "approved_amendment"
    elif "reply" in name_lower:
        stype = "client_reply"
    elif "email" in name_lower or "thread" in name_lower or name_lower.endswith(".eml"):
        stype = "email_thread"
    elif "plan" in name_lower or name_lower.endswith((".xlsx", ".xls", ".csv")):
        stype = "draft_plan"
    else:
        stype = "brief"

    return stype, AUTHORITY_MAP[stype], meta.get("timestamp")


class BaseSourceExtractor(ABC):
    """Contract that every Stage 1 data source extractor must implement."""

    @abstractmethod
    def can_handle(self, source: Union[Path, str, Dict[str, Any]], metadata: Optional[Dict[str, Any]] = None) -> bool:
        """Returns True if this extractor supports the given file path or payload."""
        ...

    @abstractmethod
    def extract(self, source: Union[Path, str, Dict[str, Any]], metadata: Optional[Dict[str, Any]] = None) -> ExtractedDocument:
        """Parses the raw source into an ExtractedDocument with normalized Markdown and provenance."""
        ...


class ExtractorRegistry:
    """Plugin registry that routes heterogeneous inputs to the matching BaseSourceExtractor."""

    def __init__(self) -> None:
        self._extractors: List[BaseSourceExtractor] = []

    def register(self, extractor: BaseSourceExtractor) -> "ExtractorRegistry":
        self._extractors.append(extractor)
        return self

    def can_handle(self, source: Union[Path, str, Dict[str, Any]], metadata: Optional[Dict[str, Any]] = None) -> bool:
        return any(ext.can_handle(source, metadata) for ext in self._extractors)

    def extract_one(
        self, source: Union[Path, str, Dict[str, Any]], metadata: Optional[Dict[str, Any]] = None
    ) -> ExtractedDocument:
        for extractor in self._extractors:
            if extractor.can_handle(source, metadata):
                return extractor.extract(source, metadata)
        raise ValueError(f"No registered extractor can handle source: {source!r}")

    def extract_all(
        self,
        sources: List[Union[Path, str, Dict[str, Any]]],
        metadata_list: Optional[List[Optional[Dict[str, Any]]]] = None,
    ) -> List[ExtractedDocument]:
        """Extracts all sources and sorts them deterministically by authority_rank, then timestamp."""
        if metadata_list is not None and len(metadata_list) != len(sources):
            raise ValueError(
                f"metadata_list length ({len(metadata_list)}) must match sources length ({len(sources)})"
            )
        metas = metadata_list or [None] * len(sources)
        docs = [self.extract_one(src, meta) for src, meta in zip(sources, metas)]
        docs.sort(key=lambda d: (d.authority_rank, d.timestamp or "", d.source_id))
        return docs