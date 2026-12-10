"""精确工作表读取。公式用保存的缓存值，原始公式只用于识别缺缓存和实际范围。"""

from __future__ import annotations

from collections import OrderedDict
from contextlib import contextmanager
from copy import deepcopy
from io import BytesIO
from threading import Lock
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

import pandas as pd

from data_kratos.contracts.errors import Invalid, Unavailable
from data_kratos.sources._columns import column_ids

_PREVIEW_CACHE_ENTRIES = 4
_PREVIEW_CACHE_MAX_FRAME_BYTES = 8 * 1024 * 1024
_preview_cache: OrderedDict[tuple[str, str | None, str], tuple[pd.DataFrame, dict]] = OrderedDict()
_preview_lock = Lock()


def read_preview(data: bytes, sha256: str, parser: str | None, worksheet: str) -> tuple[pd.DataFrame, dict]:
    """复用已经验过摘要的工作表，仅供分页读面使用，调用方只读 frame。"""
    key = sha256, parser, worksheet
    with _preview_lock:
        cached = _preview_cache.get(key)
        if cached is not None:
            _preview_cache.move_to_end(key)
            frame, info = cached
            return frame, deepcopy(info)

    frame, info = read(data, worksheet)
    frame_bytes = frame.memory_usage(deep=True).sum() + frame.columns.memory_usage(deep=True)
    if frame_bytes <= _PREVIEW_CACHE_MAX_FRAME_BYTES:
        with _preview_lock:
            _preview_cache[key] = frame, info
            _preview_cache.move_to_end(key)
            if len(_preview_cache) > _PREVIEW_CACHE_ENTRIES:
                _preview_cache.popitem(last=False)
        info = deepcopy(info)
    return frame, info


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
        rows: list[tuple] = []
        for raw, cached in zip(formulas.iter_rows(min_row=2), values.iter_rows(min_row=2, values_only=True),
                               strict=True):
            raw_width = _width(tuple(cell.value for cell in raw))
            rows.append(cached)
            if raw_width:
                width = max(width, raw_width)
                last = len(rows)
            missing_cache += sum(cell.data_type == "f" and cached[index] is None
                                 for index, cell in enumerate(raw))
    header = (header + (None,) * width)[:width]
    labels = [str(value) if value is not None and str(value).strip() else "" for value in header]
    ids = column_ids(labels)
    frame = pd.DataFrame([(row + (None,) * width)[:width] for row in rows[:last]], columns=ids)
    return frame, {"worksheet": worksheet, "header": [str(value) if value is not None else None for value in header],
                   "range": {"first_row": 1, "last_row": last + 1, "first_column": 1, "last_column": width},
                   "missing_formula_caches": missing_cache}
