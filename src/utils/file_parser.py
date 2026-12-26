from pathlib import Path
import openpyxl
from openpyxl.utils import column_index_from_string
import pandas as pd
from docling.document_converter import DocumentConverter


def _split_dataframe_into_tables(df: pd.DataFrame) -> list[pd.DataFrame]:
    """Splits a raw sheet grid into separate DataFrames wherever completely blank rows appear."""
    if df.empty:
        return []

    is_blank_row = df.isna().all(axis=1)
    group_ids = is_blank_row.cumsum()
    non_blank_df = df[~is_blank_row]

    tables = []
    for _, block in non_blank_df.groupby(group_ids):
        block = block.dropna(axis=1, how="all").reset_index(drop=True)
        if block.empty:
            continue

        if len(block) >= 2:
            headers = [
                str(col).strip() if pd.notna(col) else f"Col_{i}"
                for i, col in enumerate(block.iloc[0])
            ]
            sub_table = block.iloc[1:].copy()
            sub_table.columns = headers
        else:
            sub_table = block

        tables.append(sub_table.fillna(""))

    return tables


def _read_excel_with_unmerge(file_path: Path) -> dict[str, pd.DataFrame]:
    """Reads all visible sheets and visible columns while propagating values from merged cells."""
    wb = openpyxl.load_workbook(file_path, data_only=True)
    sheets = {}
    for sheet_name in wb.sheetnames:
        ws = wb[sheet_name]
        # Skip hidden or superseded Excel tabs (e.g., 'Old v1')
        if ws.sheet_state != "visible":
            continue

        # Identify hidden columns (e.g., internal agency fee %) to exclude before reading
        hidden_col_indices = {
            column_index_from_string(col_letter) - 1
            for col_letter, dim in ws.column_dimensions.items()
            if dim.hidden
        }

        # Propagate top-left value across merged cell ranges before unmerging
        for merged_range in list(ws.merged_cells.ranges):
            min_col, min_row, max_col, max_row = merged_range.bounds
            top_left_val = ws.cell(row=min_row, column=min_col).value
            ws.unmerge_cells(str(merged_range))
            for r in range(min_row, max_row + 1):
                for c in range(min_col, max_col + 1):
                    ws.cell(row=r, column=c).value = top_left_val

        data = [
            tuple(val for idx, val in enumerate(row) if idx not in hidden_col_indices)
            for row in ws.values
        ]
        sheets[sheet_name] = pd.DataFrame(data) if data else pd.DataFrame()
    return sheets


def parse_any_file(file_path: Path) -> str:
    """Converts Excel, CSV, PDF, DOCX, or TXT/EML into clean Markdown."""
    ext = file_path.suffix.lower()

    if ext in {".xlsx", ".xls"}:
        raw_sheets = _read_excel_with_unmerge(file_path)
        sections = []
        for sheet_name, raw_df in raw_sheets.items():
            sub_tables = _split_dataframe_into_tables(raw_df)
            for idx, tbl in enumerate(sub_tables, start=1):
                sections.append(
                    f"### Excel Sheet: {sheet_name} (Table {idx})\n{tbl.to_markdown(index=False)}"
                )
        return "\n\n".join(sections)

    elif ext == ".csv":
        raw_df = pd.read_csv(file_path, header=None)
        sub_tables = _split_dataframe_into_tables(raw_df)
        sections = [
            f"### CSV Table {idx}\n{tbl.to_markdown(index=False)}"
            for idx, tbl in enumerate(sub_tables, start=1)
        ]
        return "\n\n".join(sections)

    elif ext in {".pdf", ".docx"}:
        converter = DocumentConverter()
        result = converter.convert(str(file_path))
        return result.document.export_to_markdown()

    elif ext in {".txt", ".md", ".eml"}:
        return file_path.read_text(encoding="utf-8")

    else:
        raise ValueError(f"Unsupported file type: {ext}")