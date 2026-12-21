"""精确工作表读取。公式用保存的缓存值，原始公式只用于识别缺缓存和实际范围。"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, time
from io import BytesIO
import re
from xml.etree.ElementTree import ParseError, iterparse
from zipfile import BadZipFile

import pandas as pd

from data_kratos.contracts.errors import Invalid, Unavailable
from data_kratos.sources import _layout
from data_kratos.sources._columns import column_ids


# A numeric display format, not a business label. Do not treat an escaped,
# quoted or conditional percent sign as proof of a common scale.
_PERCENT_FORMAT = re.compile(r"[#0]+(?:,[#0]{3})*(?:\.[#0]+)?\s*%")


@contextmanager
def _workbook(data: bytes, cached: bool):
    try:
        from openpyxl import load_workbook
        from openpyxl.utils.exceptions import InvalidFileException
    except ImportError:
        raise Unavailable("缺少 Excel 读取引擎 openpyxl", reason="import_excel_engine") from None
    book = None
    try:
        book = load_workbook(BytesIO(data), read_only=True, data_only=cached, keep_links=False)
        yield book
    except (BadZipFile, InvalidFileException, ParseError, KeyError, ValueError, TypeError, IndexError, OSError) as error:
        diagnostic = type(error).__name__
        raise Invalid(f"无法读取 Excel 工作簿（{diagnostic}）", ["filename"], reason="import_excel_parse",
                      message_args={"diagnostic": diagnostic}) from error
    finally:
        if book is not None:
            book.close()


def _header(sheet) -> tuple:
    sheet.reset_dimensions()
    return next(sheet.iter_rows(min_row=1, max_row=1, values_only=True), ())


def _has_header(row: tuple) -> bool:
    return any(value is not None and str(value).strip() for value in row)


def worksheets(data: bytes) -> list[str]:
    with _workbook(data, cached=True) as book:
        names = [sheet.title for sheet in book.worksheets if _has_header(_header(sheet))]
    if not names:
        raise Invalid("工作簿没有首行含表头的可用工作表", ["worksheet"], reason="import_excel_no_sheets")
    return names


def _width(row: tuple) -> int:
    return max((index for index, value in enumerate(row, 1) if value is not None), default=0)


def _merged_headers(book, sheet):
    # Read-only sheets do not expose merge ranges. Bound this optional pass to small sheets.
    archive, path = book._archive, sheet._worksheet_path
    if archive.getinfo(path).file_size > 512 * 1024:
        return None
    ranges = []
    with archive.open(path) as stream:
        for _, elem in iterparse(stream):
            if elem.tag.endswith("}mergeCell") and elem.get("ref"):
                ranges.append(elem.get("ref"))
                if len(ranges) >= 12:
                    break
            elem.clear()
    return ranges


def read(data: bytes, worksheet: str) -> tuple[pd.DataFrame, dict]:
    with _workbook(data, cached=True) as values_book, _workbook(data, cached=False) as formulas_book:
        if worksheet not in values_book.sheetnames:
            raise Invalid(f"工作表不存在：{worksheet}", ["worksheet"], reason="import_excel_sheet_missing",
                          message_args={"sheet": worksheet})
        values, formulas = values_book[worksheet], formulas_book[worksheet]
        header = _header(values)
        if not _has_header(header):
            raise Invalid(f"工作表首行没有可识别表头：{worksheet}", ["worksheet"], reason="import_excel_sheet_header",
                          message_args={"sheet": worksheet})
        formulas.reset_dimensions()
        width, last, missing_cache = _width(header), 0, 0
        missing_cells, filled_cells = [], []
        merges = _merged_headers(formulas_book, formulas)
        rows: list[tuple] = []
        from openpyxl.styles.numbers import is_datetime
        percent_cells, nonempty, date_only = {}, {}, {}
        for raw, cached in zip(formulas.iter_rows(min_row=2), values.iter_rows(min_row=2, values_only=True),
                               strict=True):
            raw_width = _width(tuple(cell.value for cell in raw))
            rows.append(cached)
            if raw_width:
                width = max(width, raw_width)
                last = len(rows)
            for index, cell in enumerate(raw):
                value = cached[index]
                if value is not None:
                    nonempty[index] = nonempty.get(index, 0) + 1
                    # Excel serial dates and explicit midnight have the same decoded value.
                    if (isinstance(value, datetime) and value.time() == time.min
                            and is_datetime(cell.number_format) == "date"):
                        date_only.setdefault(index, []).append(len(rows))
                    if (type(value) in (int, float) and cell.has_style
                            and _PERCENT_FORMAT.fullmatch(cell.number_format or "")):
                        percent_cells.setdefault(index, []).append(len(rows))
                if cell.data_type == "f" and value is None:
                    missing_cache += 1
                    if len(missing_cells) < 12:
                        missing_cells.append(cell.coordinate)
                if len(filled_cells) < 12 and getattr(cell, "has_style", False) and cell.fill.patternType:
                    filled_cells.append(cell.coordinate)
    header = (header + (None,) * width)[:width]
    labels = [str(value) if value is not None and str(value).strip() else "" for value in header]
    ids = column_ids(labels)
    frame = pd.DataFrame([(row + (None,) * width)[:width] for row in rows[:last]], columns=ids)
    clues = _layout.hints(frame, header=labels, sheet=worksheet)
    if date_only:
        frame.attrs["date_only_rows"] = {ids[i]: positions for i, positions in date_only.items()}
    if percent_cells:
        # Keep only exceptions in the analysis frame. Never round to the
        # displayed precision or scale a stored fraction a second time.
        frame.attrs["rate_scales"] = {ids[i]: 1 for i in percent_cells}
        info, exclusions = {}, {}
        for i, positions in percent_cells.items():
            name = ids[i]
            info[name] = {"formatted_cells_stored_as": "比例小数", "formatted": len(positions),
                          "other_unconfirmed": nonempty[i] - len(positions)}
            if nonempty[i] != len(positions):
                known = set(positions)
                exclusions[name] = [n for n, row in enumerate(rows[:last], 1)
                                    if n not in known and i < len(row) and row[i] is not None]
        clues["percentage_columns"] = info
        if exclusions:
            frame.attrs["rate_exclusions"] = exclusions
    if merges or merges is None or filled_cells or missing_cells:
        layout = clues.setdefault("layout", {})
        layout["coordinate_scope"] = "原表坐标各至多12处。填色含义未知。缺缓存的公式值不可用。"
        if merges is None:
            layout["merges_unchecked"] = True
        elif merges:
            layout["merged_ranges"] = merges
        if missing_cells:
            layout["missing_formula_cells"] = missing_cells
        if filled_cells:
            layout["filled_cells"] = filled_cells
    return frame, {**clues, "worksheet": worksheet, "header": [str(value) if value is not None else None for value in header],
                   "range": {"first_row": 1, "last_row": last + 1, "first_column": 1, "last_column": width},
                   "missing_formula_caches": missing_cache}
