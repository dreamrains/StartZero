"""表文件解析与结构化预览。"""

from __future__ import annotations

from collections import OrderedDict
from copy import deepcopy
from hashlib import sha256
from threading import Lock

import csv
import io
import re
from pathlib import Path

import pandas as pd

from data_kratos.contracts.errors import Invalid
from data_kratos.contracts.numbers import INVALID, MAX_SAFE_INTEGER, ambiguous_number, number
from data_kratos.sources import _json, _layout, _sqlite, _xlsx

PREVIEW_MIN, PREVIEW_MAX, PREVIEW_DEFAULT = 1, 50, 10
PARSERS = {"csv": "delimited@5", "tsv": "delimited@5", "xlsx": "xlsx@1", "json": "json@1", "jsonl": "jsonl@1",
           "sqlite": _sqlite.DATABASE_PARSER}
ENCODINGS = {"utf-8": "utf-8-sig", "gb18030": "gb18030"}
DELIMITERS = {"comma": ",", "tab": "\t", "semicolon": ";"}
DEFAULT_DELIMITER = {"csv": "comma", "tsv": "tab"}
INTEGER = re.compile(r"[+-]?[0-9]+")


def import_parser(fmt: str, encoding: str | None = None, delimiter: str | None = None) -> str:
    if fmt not in DEFAULT_DELIMITER:
        if encoding is not None or delimiter is not None:
            raise Invalid("编码和分隔符设置适用于 CSV、TSV 和 TXT", ["filename"], reason="import_text_settings")
        return PARSERS[fmt]
    if encoding is not None and encoding not in ENCODINGS:
        raise Invalid("编码须为 UTF-8 或 GB18030", ["encoding"], reason="import_encoding")
    if delimiter is not None and delimiter not in DELIMITERS:
        raise Invalid("分隔符须为逗号、制表符或分号", ["delimiter"], reason="import_delimiter")
    return f"{PARSERS[fmt]}:{encoding or 'utf-8'}:{delimiter or 'extension'}"


def declared_encoding(parser: str | None) -> str | None:
    return parser.split(":")[1] if parser and parser.startswith(("delimited@3:", "delimited@4:", "delimited@5:")) else None


def file_format(filename: str) -> str:
    suffix = Path(filename).suffix.lower()
    fmt = "csv" if suffix == ".txt" else suffix[1:]
    if fmt in {"sqlite3", "db"}:
        return "sqlite"
    if fmt not in PARSERS:
        raise Invalid(f"只支持 CSV、TSV、TXT、Excel .xlsx、JSON、JSONL 和 SQLite，收到 {suffix or '无扩展名'}",
                      ["filename"], reason="import_format", message_args={"suffix": suffix})
    return fmt


def worksheets(data: bytes, filename: str) -> list[str]:
    return _xlsx.worksheets(data) if file_format(filename) == "xlsx" else []


def parse_table(data: bytes, filename: str, worksheet: str | None = None,
                parser: str | None = None) -> tuple[pd.DataFrame, dict]:
    """导入、分页和计算共用解析结果。原件读取、核权和摘要校验仍由调用方逐次完成。"""
    key = (sha256(data).digest(), Path(filename).suffix.lower(), worksheet, parser)
    with _parse_locks[hash(key) % len(_parse_locks)]:
        with _cache_lock:
            hit = _cache.get(key)
            if hit is not None:
                _cache.move_to_end(key)
        if hit is None:
            frame, info = _parse(data, filename, worksheet, parser)
            # Nested JSON containers do not have a reliable deep footprint, nor does
            # DataFrame.copy isolate their mutation. Never retain those frames.
            if frame.memory_usage(deep=True).sum() + frame.columns.memory_usage(deep=True) > 8 * 1024 * 1024:
                return frame, info
            if any(isinstance(v, (dict, list)) for _, column in frame.items() if column.dtype == object
                   for v in column):
                return frame, info
            with _cache_lock:
                _cache[key] = frame, info
                if len(_cache) > 4:
                    _cache.popitem(last=False)
        else:
            frame, info = hit
        return frame.copy(), deepcopy(info)


_cache: OrderedDict[tuple, tuple[pd.DataFrame, dict]] = OrderedDict()
_cache_lock = Lock()
_parse_locks = [Lock() for _ in range(16)]


def _parse(data: bytes, filename: str, worksheet: str | None, parser: str | None):
    if parser == _sqlite.SNAPSHOT_PARSER:
        return _sqlite.parse_snapshot(data)
    fmt = file_format(filename)
    if fmt == "sqlite":
        raise Invalid("SQLite 数据库须先执行只读查询，使用保存的快照作为表", ["ref"])
    if fmt == "xlsx":
        if worksheet is None:
            names = _xlsx.worksheets(data)
            if len(names) != 1:
                raise Invalid("请选择工作表", ["worksheet"], reason="import_choose_sheet")
            worksheet = names[0]
        return _xlsx.read(data, worksheet)
    if fmt in ("json", "jsonl"):
        return _json.read(data, fmt)
    parser = parser or import_parser(fmt)
    if parser in ("delimited@1", "delimited@2"):
        return _load_text(_legacy_text(data), DEFAULT_DELIMITER[fmt], preserve_codes=parser == "delimited@2"), {}
    version, encoding, setting = parser.split(":")
    delimiter = DEFAULT_DELIMITER[fmt] if setting == "extension" else setting
    if data.startswith(b"\xef\xbb\xbf") and encoding != "utf-8":
        raise Invalid("文件的 UTF-8 BOM 与所选编码不一致", ["encoding"], reason="import_bom")
    try:
        text = data.decode(ENCODINGS[encoding])
    except UnicodeDecodeError as error:
        raise Invalid(f"文件无法按所选 {encoding.upper()} 解码，请核对原件编码后重试", ["encoding"],
                      reason="import_decode", message_args={"encoding": encoding.upper()}) from error
    frame = _load_text(text, delimiter, preserve_codes=True, preserve_literals=version in ("delimited@4", "delimited@5"),
                       exact_integers=version == "delimited@5")
    if setting == "extension":
        if version == "delimited@5":
            _check_alternate_layouts(text, delimiter, frame.shape[1])
        elif frame.shape[1] == 1:
            _check_single_column(text, delimiter)
    return frame, {"encoding": encoding, "delimiter": delimiter, **_layout.hints(frame)}


def _legacy_text(data: bytes) -> str:
    """原登记继续沿原解码顺序读回。"""
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            return data.decode("gb18030")
        except UnicodeDecodeError as error:
            raise Invalid("文件不是 UTF-8 或 GB18030 文本", reason="import_legacy_encoding") from error


def _load_text(text: str, delimiter: str, *, preserve_codes: bool, preserve_literals: bool = False,
               exact_integers: bool = False) -> pd.DataFrame:
    separator = DELIMITERS[delimiter]
    missing = {"keep_default_na": False, "na_values": [""]} if preserve_literals else {}
    try:
        frame = pd.read_csv(io.StringIO(text), sep=separator, **missing)
        if preserve_codes and not isinstance(frame.index, pd.RangeIndex):
            # pandas 会把超出表头的首字段当索引，此时表头仍在，列值却已错位。
            _reject_implicit_index(text, separator)
        numeric_columns = set(frame.select_dtypes(include="number"))
        if preserve_codes and (numeric_columns or exact_integers):
            # 从原词面恢复会被推断改写的单元格。
            lexical = pd.read_csv(io.StringIO(text), sep=separator, usecols=None if exact_integers else numeric_columns,
                                  dtype="string", **missing)
            for name in lexical.columns:
                if lexical[name].str.fullmatch(r"[+-]?0[0-9]+", na=False).any():
                    frame[name] = lexical[name]
                elif exact_integers:
                    frame[name] = _exact_numeric_cells(frame[name], lexical[name], name in numeric_columns)
                elif preserve_literals and name in numeric_columns:
                    ambiguous = lexical[name].map(ambiguous_number)
                    if ambiguous.any():
                        frame[name] = frame[name].astype(object).where(~ambiguous, lexical[name])
    except Invalid:
        raise
    except pd.errors.ParserError as error:
        label = "TSV" if delimiter == "tab" else "CSV"
        diagnostic = str(error).strip()
        raise Invalid(f"无法按所选分隔符解析 {label} 表格（{diagnostic}）", ["filename"],
                      reason="import_delimited_parse", message_args={"format": label, "diagnostic": diagnostic}) from error
    except Exception as error:
        diagnostic = type(error).__name__
        raise Invalid(f"无法解析为表格：{diagnostic}", reason="import_table_parse",
                      message_args={"diagnostic": diagnostic}) from error
    if frame.shape[1] == 0:
        raise Invalid("文件没有可识别的列", reason="import_no_columns")
    # pandas disambiguates duplicate/empty headings. Keep the lexical
    # labels separately for projections, without changing execution names.
    try:
        header = next(row for row in csv.reader(io.StringIO(text), delimiter=separator)
                      if row and (len(row) > 1 or row[0].strip()))
    except (StopIteration, csv.Error):
        header = []
    if len(header) == frame.shape[1] and header != list(frame.columns):
        frame.attrs["original_header"] = header
    return frame


def _integer(value):
    try:
        return int(value)
    except ValueError:  # Overlong integer text is still available verbatim.
        return value


def _exact_numeric_cells(inferred, lexical, numeric_column):
    tokens = lexical.str.strip()
    integers = tokens.str.fullmatch(INTEGER, na=False)
    if integers.any() and (integers | tokens.isna()).all():
        if pd.api.types.is_integer_dtype(inferred):
            return inferred
        values = [_integer(token) if is_int else None for token, is_int in zip(tokens, integers, strict=True)]
        if all(value is None or (type(value) is int and abs(value) <= MAX_SAFE_INTEGER) for value in values):
            return inferred
        signed = all(value is None or (type(value) is int and -(2**63) <= value < 2**63) for value in values)
        return pd.Series(values, index=inferred.index, dtype="Int64" if signed else object)
    if numeric_column:
        ambiguous = lexical.map(ambiguous_number)
        exact = inferred.astype(object).where(~ambiguous, lexical) if ambiguous.any() else inferred
        large = integers & tokens.str.len().ge(16).fillna(False)
        if large.any():
            repairs = {index: _integer(tokens[index]) for index in tokens.index[large]}
            repairs = {index: value for index, value in repairs.items()
                       if type(value) is int and abs(value) > MAX_SAFE_INTEGER}
            if repairs:
                exact = exact.astype(object)
                exact.loc[list(repairs)] = list(repairs.values())
        return exact
    return inferred


def _check_alternate_layouts(text, delimiter, width):
    for name, separator in DELIMITERS.items():
        if name != delimiter and (alternate := _rectangular_width(text, separator)):
            raise Invalid(f"按扩展名用{delimiter}可读出 {width} 列，按 {name} 可读出 {alternate} 列，请明确选择分隔符",
                          ["delimiter"], reason="import_delimiter_ambiguous",
                          message_args={"delimiter": delimiter, "width": width, "alternate": name,
                                        "alternate_width": alternate})
    if width == 1 and _rectangular_width(text, "|"):
        raise Invalid("文件疑似使用竖线分隔，请另存为逗号、制表符或分号分隔的文件后重试", ["delimiter"],
                      reason="import_pipe_layout")


def _rectangular_width(text, separator):
    """A competing layout must supply a header and complete, consistently sized records."""
    source = io.StringIO(text, newline="")
    rows = csv.reader(source, delimiter=separator, strict=True)
    # csv.reader also accepts quotes inside an unquoted field. Exclude such competing layouts.
    field = rf'(?:\"(?:[^\"]|\"\")*\"|[^{re.escape(separator)}\"\r\n]*)'
    quoted_record = re.compile(rf'{field}(?:{re.escape(separator)}{field})*')
    lines = source.readlines() if '"' in text else None
    source.seek(0)
    width = count = start = 0
    try:
        for row in rows:
            if row and (len(row) > 1 or row[0].strip()):
                width = width or len(row)
                if width < 2 or len(row) != width:
                    return 0
                if lines is not None:
                    raw = "".join(lines[start:rows.line_num]).rstrip("\r\n")
                    if '"' in raw and not quoted_record.fullmatch(raw):
                        return 0
                count += 1
            start = rows.line_num
    except csv.Error:
        return 0
    return width if count > 1 else 0


def _check_single_column(text: str, delimiter: str) -> None:
    for candidate in (*DELIMITERS.values(), "|"):
        if candidate == DELIMITERS[delimiter]:
            continue
        rows = (row for row in csv.reader(io.StringIO(text, newline=""), delimiter=candidate)
                if row and (len(row) > 1 or row[0].strip()))
        width = len(next(rows, []))
        if width > 1 and any(len(row) == width for row in rows):
            raise Invalid("按扩展名只能读出一列，原件可能使用其他分隔符，请确认分隔符后重试", ["delimiter"],
                          reason="import_delimiter_legacy")


def _reject_implicit_index(text: str, separator: str) -> None:
    rows = csv.reader(io.StringIO(text, newline=""), delimiter=separator)
    width, line = None, 1
    try:
        for row in rows:
            if row and (len(row) > 1 or row[0].strip()):
                if width is None:
                    width = len(row)
                elif len(row) > width:
                    raise Invalid(f"第 {line} 行有 {len(row)} 列，表头只有 {width} 列", ["filename"],
                                  reason="import_row_width", message_args={"line": line, "width": len(row),
                                                                           "header_width": width})
            line = rows.line_num + 1
    except csv.Error as error:
        raise Invalid(f"第 {line} 行无法按表头对齐（{error}）", ["filename"], reason="import_row_parse",
                      message_args={"line": line, "diagnostic": str(error)}) from error
    raise Invalid("数据行字段与表头无法对齐", ["filename"], reason="import_row_alignment")


def column_summary(frame: pd.DataFrame, infer_values: bool = False) -> list[dict]:
    columns = []
    for name, values in frame.items():
        dtype = pd.api.types.infer_dtype(values, skipna=True) if infer_values else str(values.dtype)
        item = {"name": str(name), "dtype": dtype, "non_null": int(values.notna().sum())}
        # Only report a choice when both conventions parse the same literal differently.
        if any(ambiguous_number(v) and number(v, "decimal_point") is not INVALID
               for v in values.iloc[:PREVIEW_DEFAULT]):
            item["number_format_choice"] = True
        columns.append(item)
    return columns


def check_preview_limit(limit: int | None) -> int:
    """预览行数为 1—50 的整数，默认 10；布尔、浮点、越界按原口径拒绝。"""
    if limit is None:
        return PREVIEW_DEFAULT
    if type(limit) is not int or not PREVIEW_MIN <= limit <= PREVIEW_MAX:
        raise Invalid(f"预览行数须为 {PREVIEW_MIN}—{PREVIEW_MAX} 的整数，收到 {limit!r}", ["limit"])
    return limit


def rows_as_json(frame: pd.DataFrame, limit: int | None = None, offset: int = 0) -> list[list]:
    """真实行；缺失为 null，日期时间为 ISO 文本。"""
    part = frame.iloc[offset:] if limit is None else frame.iloc[offset:offset + limit]
    values = part.astype(object).where(part.notna(), None)
    return [[_cell(value) for value in row] for row in values.itertuples(index=False, name=None)]


def _cell(value):
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if hasattr(value, "item"):
        return value.item()
    return value
