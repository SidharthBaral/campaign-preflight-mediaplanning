from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Union
from .base import BaseSourceExtractor, ExtractedDocument, infer_provenance


class TextAndEmailExtractor(BaseSourceExtractor):
    """Extracts plain-text email threads (.txt, .md, .eml) and in-memory webhook reply payloads."""

    SUPPORTED_EXTS = {".txt", ".md", ".eml"}

    def can_handle(self, source: Union[Path, str, Dict[str, Any]], metadata: Optional[Dict[str, Any]] = None) -> bool:
        if isinstance(source, dict) and "body" in source:
            return True
        if isinstance(source, (Path, str)) and not isinstance(source, dict):
            p = Path(source)
            return p.suffix.lower() in self.SUPPORTED_EXTS and p.exists()
        return False

    def extract(self, source: Union[Path, str, Dict[str, Any]], metadata: Optional[Dict[str, Any]] = None) -> ExtractedDocument:
        if isinstance(source, dict):
            source_id = source.get("source_id", f"webhook_reply_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}")
            meta = {"source_type": "client_reply", "timestamp": source.get("timestamp"), **(metadata or {})}
            stype, rank, ts = infer_provenance(source_id, meta)
            header = f"**From:** {source.get('sender', 'Unknown')} | **Timestamp:** {ts or 'N/A'}\n\n"
            return ExtractedDocument(
                source_id=source_id,
                source_type=stype,
                authority_rank=rank,
                timestamp=ts,
                markdown_content=header + str(source["body"]).strip(),
                metadata={k: v for k, v in source.items() if k != "body"},
            )

        path = Path(source)
        # Never use filesystem mtime as a document date; extract true timestamps per message
        stype, rank, ts = infer_provenance(path.name, metadata)
        content = path.read_text(encoding="utf-8").strip()

        return ExtractedDocument(
            source_id=path.name,
            source_type=stype,
            authority_rank=rank,
            timestamp=ts,
            markdown_content=content,
            metadata={"file_path": str(path)},
        )