"""
engine/error_log.py — Append-only Excel log of incorrectly-answered questions
across all sections, for post-session review/study.

Shared across sections (one workbook, "section" column distinguishes them) so
a single file accumulates every miss over time. Practice sessions log to their
own worksheet in the same workbook.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from openpyxl import Workbook, load_workbook
from openpyxl.utils import get_column_letter

# "title" stays last so rows written before it existed keep their column alignment.
ERROR_LOG_COLUMNS: List[str] = [
    "timestamp", "session_id", "section", "category", "subtopic",
    "difficulty_band", "difficulty_index", "url", "elapsed_seconds", "title",
]

BAND_LABELS: Dict[int, str] = {
    1: "Very Easy", 2: "Easy", 3: "Easy-Medium", 4: "Medium",
    5: "Hard", 6: "Very Hard", 7: "Extreme", 8: "Abnormally Hard",
}


def _write_header(ws) -> None:
    ws.append(ERROR_LOG_COLUMNS)
    for col_idx, header in enumerate(ERROR_LOG_COLUMNS, start=1):
        ws.column_dimensions[get_column_letter(col_idx)].width = max(14, len(header) + 2)


def _load_or_create_sheet(xlsx_path: Path, sheet_name: Optional[str] = None):
    """Return (workbook, worksheet); sheet_name=None means the workbook's first (official) sheet."""
    if xlsx_path.exists():
        wb = load_workbook(xlsx_path)
    else:
        wb = Workbook()
        wb.active.title = "Wrong Questions"
        _write_header(wb.active)

    if sheet_name is None:
        ws = wb.worksheets[0]
    elif sheet_name in wb.sheetnames:
        ws = wb[sheet_name]
    else:
        ws = wb.create_sheet(sheet_name)
        _write_header(ws)

    # Sheets created before the title column existed get its header added.
    if ws.cell(row=1, column=len(ERROR_LOG_COLUMNS)).value is None:
        ws.cell(row=1, column=len(ERROR_LOG_COLUMNS), value=ERROR_LOG_COLUMNS[-1])
        ws.column_dimensions[get_column_letter(len(ERROR_LOG_COLUMNS))].width = 40
    return wb, ws


def append_wrong_questions(
    xlsx_path: Path,
    session_id: str,
    section_name: str,
    diagnostics_log: List[Dict[str, Any]],
    timestamp: Optional[str] = None,
    sheet_name: Optional[str] = None,
) -> int:
    """Append one row per incorrectly-answered question in diagnostics_log. Returns rows appended."""
    xlsx_path = Path(xlsx_path)
    xlsx_path.parent.mkdir(parents=True, exist_ok=True)
    ts = timestamp or datetime.now(timezone.utc).isoformat()

    wb, ws = _load_or_create_sheet(xlsx_path, sheet_name)

    appended = 0
    for entry in diagnostics_log:
        if entry.get("was_correct"):
            continue
        band_index = entry.get("difficulty_index")
        ws.append([
            ts,
            session_id,
            section_name,
            entry.get("category"),
            entry.get("subtopic") or "",
            BAND_LABELS.get(band_index, ""),
            band_index,
            entry.get("url"),
            entry.get("elapsed_seconds"),
            entry.get("title") or "",
        ])
        appended += 1

    if appended:
        wb.save(xlsx_path)
    return appended
