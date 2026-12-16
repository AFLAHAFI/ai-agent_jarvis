"""
plugins/excel_writer.py — build a spreadsheet from what was just said.

"Make me a spreadsheet of this month's expenses with date, item and amount" ends
with an .xlsx on the Desktop, formatted, with a total row and the columns sized
to their contents.

WHAT IT DOES NOT DO
    It does not read spreadsheets. actions/file_processor.py already reads
    .xlsx and .csv; this writes them, and the two should not be confused — the
    tool description below says so explicitly, because a model given two
    overlapping tools picks the wrong one about half the time.
"""
from __future__ import annotations

import datetime as _dt
import re
from pathlib import Path

PLUGIN = {
    "name": "excel_writer",
    "description": (
        "Create a NEW Excel spreadsheet (.xlsx) from data in the conversation: a "
        "table, a list, a budget, a tracker. Use for 'make a spreadsheet of...', "
        "'put that in Excel', 'export this list to a sheet'. Do NOT use this to "
        "READ or summarise an existing spreadsheet — 'file_processor' does that. "
        "Pass the table as rows; the first row is treated as the header."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "filename": {"type": "STRING",
                         "description": "File name without the extension, e.g. "
                                        "'October expenses'."},
            "sheet_name": {"type": "STRING",
                           "description": "Worksheet tab name. Default 'Sheet1'."},
            "headers": {"type": "ARRAY", "items": {"type": "STRING"},
                        "description": "Column headings, in order."},
            "rows": {"type": "ARRAY",
                     "items": {"type": "ARRAY", "items": {"type": "STRING"}},
                     "description": "The data rows, each a list of cell values in "
                                    "the same order as headers."},
            "total_column": {"type": "STRING",
                             "description": "A heading to sum in a total row at the "
                                            "bottom, e.g. 'Amount'. Optional."},
            "folder": {"type": "STRING",
                       "description": "desktop | documents | downloads. Default desktop."},
        },
        "required": ["rows"],
    },
}

PLUGIN_SETTINGS = {
    "namespace": "excel_writer",
    "title": "Spreadsheet output",
    "fields": [
        {"key": "folder", "type": "choice", "label": "Default folder",
         "options": ["desktop", "documents", "downloads"], "default": "desktop"},
        {"key": "open_after", "type": "toggle", "label": "Open the file when it is written",
         "default": True},
    ],
}

_FOLDERS = {
    "desktop": "Desktop",
    "documents": "Documents",
    "downloads": "Downloads",
}
_NUMBER_RE = re.compile(r"^-?[\d,]*\.?\d+$")


def _setting(key: str, default):
    try:
        from memory.config_manager import get_plugin_setting
        value = get_plugin_setting("excel_writer", key, default)
        return value if value not in ("", None) else default
    except Exception:
        return default


def _safe_name(raw: str) -> str:
    """A file name Windows will accept, with the forbidden characters gone."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", str(raw or "")).strip(" .")
    name = re.sub(r"\s+", " ", name)
    return name[:80] or f"jarvis-sheet-{_dt.datetime.now():%Y%m%d-%H%M}"


def _target_folder(spoken: str) -> Path:
    key = str(spoken or _setting("folder", "desktop")).strip().lower()
    folder = Path.home() / _FOLDERS.get(key, "Desktop")
    if not folder.exists():
        folder = Path.home()
    return folder


def _as_cell(value):
    """A string that looks like a number becomes one, so SUM works and the cell
    right-aligns. '1,200.50' is a number; 'A-12' and '2026-01-02' are not."""
    if value is None:
        return ""
    if isinstance(value, (int, float)):
        return value
    text = str(value).strip()
    if _NUMBER_RE.match(text):
        cleaned = text.replace(",", "")
        try:
            number = float(cleaned)
            return int(number) if number.is_integer() and "." not in cleaned else number
        except Exception:
            return text
    return text


def _unique(path: Path) -> Path:
    """Never overwrite: 'Budget.xlsx' becomes 'Budget (2).xlsx'."""
    if not path.exists():
        return path
    stem, suffix, n = path.stem, path.suffix, 2
    while True:
        candidate = path.with_name(f"{stem} ({n}){suffix}")
        if not candidate.exists():
            return candidate
        n += 1


def _normalise(headers, rows) -> tuple[list[str], list[list]]:
    """Headers and rows as the writer wants them.

    A model that is asked for a table sometimes sends the header as the first
    row and leaves `headers` empty, and sometimes sends rows as dicts. Both are
    accepted here rather than refused: refusing means the user hears an error
    about a shape they never chose.
    """
    rows = [r for r in (rows or []) if r not in (None, "", [])]
    if not rows:
        return list(headers or []), []

    if isinstance(rows[0], dict):
        keys = list(headers) if headers else list(rows[0].keys())
        return keys, [[r.get(k, "") for k in keys] for r in rows if isinstance(r, dict)]

    table = [list(r) if isinstance(r, (list, tuple)) else [r] for r in rows]
    if headers:
        return list(headers), table
    return [str(c) for c in table[0]], table[1:]


def run(parameters: dict, player=None, session_memory=None) -> str:
    def log(text: str) -> None:
        if player:
            try:
                player.write_log(f"JARVIS: {text}")
            except Exception:
                pass

    try:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
        from openpyxl.utils import get_column_letter
    except Exception as e:
        msg = f"Sir, the spreadsheet library is not installed ({e}). Install openpyxl."
        log(msg)
        return msg

    headers, rows = _normalise(parameters.get("headers"), parameters.get("rows"))
    if not rows:
        return "Sir, there is no data to put in the sheet."

    width = max([len(headers)] + [len(r) for r in rows])
    if len(headers) < width:
        headers = list(headers) + [f"Column {i + 1}" for i in range(len(headers), width)]

    try:
        wb = Workbook()
        ws = wb.active
        ws.title = _safe_name(parameters.get("sheet_name") or "Sheet1")[:31] or "Sheet1"

        head_font = Font(bold=True, color="FFFFFFFF")
        head_fill = PatternFill("solid", fgColor="FF14506E")
        thin = Side(style="thin", color="FFD0D7DE")
        border = Border(bottom=thin)

        ws.append([str(h) for h in headers])
        for cell in ws[1]:
            cell.font = head_font
            cell.fill = head_fill
            cell.alignment = Alignment(vertical="center")

        for row in rows:
            padded = list(row) + [""] * (width - len(row))
            ws.append([_as_cell(c) for c in padded])

        for row in ws.iter_rows(min_row=2):
            for cell in row:
                cell.border = border

        # A total row, when a column was named and really holds numbers.
        total_name = str(parameters.get("total_column") or "").strip().lower()
        total_note = ""
        if total_name:
            index = next((i for i, h in enumerate(headers)
                          if str(h).strip().lower() == total_name), None)
            if index is not None:
                letter = get_column_letter(index + 1)
                last = ws.max_row
                numeric = any(isinstance(ws.cell(r, index + 1).value, (int, float))
                              for r in range(2, last + 1))
                if numeric:
                    target = last + 1
                    label_at = 1 if index != 0 else min(2, width)
                    ws.cell(target, label_at, "Total").font = Font(bold=True)
                    cell = ws.cell(target, index + 1, f"=SUM({letter}2:{letter}{last})")
                    cell.font = Font(bold=True)
                    total_note = f" A total row sums {headers[index]}."
                else:
                    total_note = f" {headers[index]} holds no numbers, so I left the total off."
            else:
                total_note = f" I found no column called '{total_name}', so there is no total."

        # Column widths from the real contents, capped so one long note does not
        # push the sheet off the screen.
        for i in range(1, width + 1):
            longest = max((len(str(ws.cell(r, i).value or ""))
                           for r in range(1, ws.max_row + 1)), default=10)
            ws.column_dimensions[get_column_letter(i)].width = min(46, max(10, longest + 3))

        ws.freeze_panes = "A2"
        ws.auto_filter.ref = f"A1:{get_column_letter(width)}{ws.max_row}"

        folder = _target_folder(parameters.get("folder"))
        path = _unique(folder / f"{_safe_name(parameters.get('filename'))}.xlsx")
        wb.save(str(path))
    except Exception as e:
        msg = f"Sir, I could not write the spreadsheet: {e}"
        log(msg)
        return msg

    if _setting("open_after", True):
        try:
            import subprocess
            import sys
            if sys.platform == "win32":
                import os
                os.startfile(str(path))      # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(path)])
            else:
                subprocess.Popen(["xdg-open", str(path)])
        except Exception:
            pass        # the file is written; failing to open it is not a failure

    result = (f"Sir, '{path.name}' is on your {folder.name.lower()} — "
              f"{len(rows)} rows across {width} columns.{total_note}")
    log(result)
    return result
