"""按原始顺序读取 JSON 表和逐行 JSON 记录。"""

from __future__ import annotations

import json
from math import isfinite

import pandas as pd

from data_kratos.contracts.codec import TABLE_JSON_FORMAT
from data_kratos.contracts.errors import Invalid
from data_kratos.sources._columns import column_ids


def _object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise Invalid(f"重复键 {key!r}", reason="import_json_duplicate_key", message_args={"key": repr(key)})
        result[key] = value
    return result


def _number(text: str) -> float:
    number = float(text)
    if not isfinite(number):
        raise Invalid(f"数值 {text!r} 超出可表示范围或为非有限值", reason="import_json_number",
                      message_args={"value": repr(text)})
    return number


def _decode(text: str, line: int | None = None):
    fmt = "JSON" if line is None else "JSONL"
    where = fmt if line is None else f"{fmt} 第 {line} 行"
    location = {"format": fmt, "line": line or 0}
    try:
        value = json.loads(text, object_pairs_hook=_object, parse_float=_number, parse_constant=_number)
        # 转义后的字符串同样须能进入现有 UTF-8 预览和留证链。
        json.dumps(value, ensure_ascii=False).encode("utf-8")
        return value
    except json.JSONDecodeError as error:
        position = f"第 {error.lineno} 行、第 {error.colno} 列" if line is None else f"第 {error.colno} 列"
        raise Invalid(f"{where} {position}语法错误（{error.msg}）", ["filename"], reason="import_json_syntax",
                      message_args={**location, "line": line or error.lineno, "column": error.colno,
                                    "diagnostic": error.msg}) from error
    except UnicodeEncodeError as error:
        raise Invalid(f"{where} 含无效 Unicode 字符", ["filename"], reason="import_json_unicode",
                      message_args=location) from error
    except RecursionError as error:
        raise Invalid(f"{where} 嵌套过深，无法读取", ["filename"], reason="import_json_depth",
                      message_args=location) from error
    except Invalid as error:
        raise Invalid(f"{where}：{error}", ["filename"], reason=error.reason,
                      message_args={**location, **error.message_args}) from error
    except ValueError as error:
        raise Invalid(f"{where}：{error}", ["filename"], reason="import_json_value",
                      message_args={**location, "diagnostic": str(error)}) from error


def _records(records: list[dict]) -> tuple[list[str], list[list]]:
    labels = list(dict.fromkeys(key for record in records for key in record))
    return labels, [[record.get(key) for key in labels] for record in records]


def _json_table(value) -> tuple[list[str], list]:
    if isinstance(value, list):
        for index, record in enumerate(value, 1):
            if not isinstance(record, dict):
                raise Invalid(f"JSON 第 {index} 条记录须为对象", ["filename"], reason="import_json_record",
                              message_args={"index": index})
        return _records(value)
    if isinstance(value, dict):
        if value.get("format") == TABLE_JSON_FORMAT:
            columns, rows = value.get("columns"), value.get("rows")
            if (not isinstance(columns, list) or not all(isinstance(col, str) for col in columns)
                    or not isinstance(rows, list) or not all(isinstance(row, list) and len(row) == len(columns) for row in rows)):
                raise Invalid("导出 JSON 的 columns 与 rows 不匹配", ["filename"], reason="import_json_exported_table")
            return columns, rows
        length = None
        for key, column in value.items():
            if not isinstance(column, list):
                raise Invalid(f"JSON 列 {key!r} 须为数组", ["filename"], reason="import_json_column",
                              message_args={"column": repr(key)})
            if length is None:
                length = len(column)
            elif len(column) != length:
                raise Invalid(f"JSON 列 {key!r} 有 {len(column)} 行，预期 {length} 行，无法确定共同索引", ["filename"],
                              reason="import_json_column_length", message_args={"column": repr(key),
                                                                                 "rows": len(column), "expected": length})
        return list(value), list(zip(*value.values(), strict=True))
    raise Invalid("JSON 须为对象记录数组或以等长数组为列的对象", ["filename"], reason="import_json_shape")


def read(data: bytes, fmt: str) -> tuple[pd.DataFrame, dict]:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        # utf-8-sig 解码掉 BOM 后，异常位置以传给 UTF-8 解码器的原片段为准。
        line = error.object.count(b"\n", 0, error.start) + 1
        raise Invalid(f"{fmt.upper()} 第 {line} 行不是有效的 UTF-8", ["filename"], reason="import_json_utf8",
                      message_args={"format": fmt.upper(), "line": line}) from error
    line_numbers = []
    if fmt == "jsonl":
        records = []
        for number, line in enumerate(text.split("\n"), 1):
            if not line.strip(" \t\r"):
                continue
            record = _decode(line, number)
            if not isinstance(record, dict):
                raise Invalid(f"JSONL 第 {number} 行须为对象", ["filename"], reason="import_jsonl_record",
                              message_args={"line": number})
            records.append(record)
            line_numbers.append(number)
        labels, rows = _records(records)
    else:
        labels, rows = _json_table(_decode(text))
    if not labels:
        raise Invalid(f"{fmt.upper()} 文件没有可识别的列", ["filename"], reason="import_no_columns")
    frame = pd.DataFrame(rows, columns=column_ids(labels), dtype=object)
    if fmt == "jsonl":
        frame.attrs["line_numbers"] = line_numbers
    return frame, {"header": labels}
