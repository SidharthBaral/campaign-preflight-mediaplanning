from pathlib import Path
from typing import Any, Dict, Optional, Union
import pypdf
from .base import BaseSourceExtractor, ExtractedDocument, infer_provenance


class PdfExtractor(BaseSourceExtractor):
    """Extracts text and page structure from PDFs (Signed IOs, Creative Briefs) into Markdown."""

    def can_handle(self, source: Union[Path, str, Dict[str, Any]], metadata: Optional[Dict[str, Any]] = None) -> bool:
        if isinstance(source, (Path, str)) and not isinstance(source, dict):
            p = Path(source)
            return p.suffix.lower() == ".pdf" and p.exists()
        return False

    def extract(self, source: Union[Path, str, Dict[str, Any]], metadata: Optional[Dict[str, Any]] = None) -> ExtractedDocument:
        path = Path(source)
        # Never use filesystem mtime as a document date; extract true dates from document text
        stype, rank, ts = infer_provenance(path.name, metadata)

        reader = pypdf.PdfReader(str(path))
        pages_md = []
        for idx, page in enumerate(reader.pages, start=1):
            text = (page.extract_text() or "").strip()
            pages_md.append(f"### Page {idx}\n{text}")

        return ExtractedDocument(
            source_id=path.name,
            source_type=stype,
            authority_rank=rank,
            timestamp=ts,
            markdown_content="\n\n".join(pages_md),
            metadata={"page_count": len(reader.pages), "file_path": str(path)},
        )