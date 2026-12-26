import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional, Union
import openpyxl
from openpyxl.utils import get_column_letter
from .base import BaseSourceExtractor, ExtractedDocument, infer_provenance

_DOC_DATE_RE = re.compile(
    r"\b(\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{4}|\d{4}-\d{2}-\d{2})\b",
    re.IGNORECASE,
)


def _extract_doc_date(text: str) -> Optional[str]:
    m = _DOC_DATE_RE.search(text)
    if not m:
        return None
    raw = m.group(1).strip()
    if len(raw) == 10 and raw[4] == "-":
        return raw
    for fmt in ("%d %b %Y", "%d %B %Y"):
        try:
            return datetime.strptime(raw, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


class ExcelExtractor(BaseSourceExtractor):
    """Extracts visible Excel sheets into Markdown tables, dropping hidden rows/columns and parsing internal doc dates."""

    SUPPORTED_EXTS = {".xlsx", ".xlsm"}

    def can_handle(self, source: Union[Path, str, Dict[str, Any]], metadata: Optional[Dict[str, Any]] = None) -> bool:
        if isinstance(source, (Path, str)) and not isinstance(source, dict):
            p = Path(source)
            return p.suffix.lower() in self.SUPPORTED_EXTS and p.exists()
        return False

    def extract(self, source: Union[Path, str, Dict[str, Any]], metadata: Optional[Dict[str, Any]] = None) -> ExtractedDocument:
        path = Path(source)
        stype, rank, ts = infer_provenance(path.name, metadata)

        wb = openpyxl.load_workbook(str(path), data_only=True)
        sheets_md = []
        detected_doc_date: Optional[str] = None

        for sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            if ws.sheet_state != "visible":
                continue

            visible_cols = [
                col_idx
                for col_idx in range(1, ws.max_column + 1)
                if not ws.column_dimensions[get_column_letter(col_idx)].hidden
            ]

            rows = []
            for row_idx in range(1, ws.max_row + 1):
                if ws.row_dimensions[row_idx].hidden:
                    continue
                row_vals = [
                    "" if ws.cell(row=row_idx, column=col_idx).value is None
                    else str(ws.cell(row=row_idx, column=col_idx).value).strip().replace("\n", " ")
                    for col_idx in visible_cols
                ]
                if any(c != "" for c in row_vals):
                    if not detected_doc_date and row_idx <= 6:
                        detected_doc_date = _extract_doc_date(" ".join(row_vals))
                    rows.append(row_vals)

            if not rows:
                continue

            col_count = max(len(r) for r in rows)
            padded = [r + [""] * (col_count - len(r)) for r in rows]
            header = "| " + " | ".join(padded[0]) + " |"
            sep = "| " + " | ".join(["---"] * col_count) + " |"
            body = ["| " + " | ".join(r) + " |" for r in padded[1:]]
            sheets_md.append(f"### Sheet: {sheet_name}\n" + "\n".join([header, sep, *body]))

        return ExtractedDocument(
            source_id=path.name,
            source_type=stype,
            authority_rank=rank,
            timestamp=detected_doc_date or ts,
            markdown_content="\n\n".join(sheets_md),
            metadata={"sheets": wb.sheetnames, "file_path": str(path)},
        )