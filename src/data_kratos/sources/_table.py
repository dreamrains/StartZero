"""表文件解析与 JSON 投影。首条链只接 CSV/TSV。"""

from __future__ import annotations

import io
from pathlib import Path

import pandas as pd

from data_kratos.contracts.errors import Invalid

PREVIEW_MIN, PREVIEW_MAX, PREVIEW_DEFAULT = 1, 50, 10


def load_table(data: bytes, filename: str) -> pd.DataFrame:
    """按原字节解析。无法解析时抛 ``Invalid``，调用方在此之前不写任何记录。"""
    suffix = Path(filename).suffix.lower()
    if suffix not in (".csv", ".tsv", ".txt"):
        raise Invalid(f"首条链只支持 CSV/TSV 文件，收到 {suffix or '无扩展名'}", ["filename"])
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            text = data.decode("gb18030")
        except UnicodeDecodeError as error:
            raise Invalid("文件不是 UTF-8 或 GB18030 文本") from error
    try:
        frame = pd.read_csv(io.StringIO(text), sep="\t" if suffix == ".tsv" else ",")
    except Exception as error:
        raise Invalid(f"无法解析为表格：{type(error).__name__}") from error
    if frame.shape[1] == 0:
        raise Invalid("文件没有可识别的列")
    return frame


def column_summary(frame: pd.DataFrame) -> list[dict]:
    return [{"name": str(name), "dtype": str(frame[name].dtype), "non_null": int(frame[name].notna().sum())}
            for name in frame.columns]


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
