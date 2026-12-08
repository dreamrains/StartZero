"""单源画像、多列分布与原记录排行。"""

from math import isfinite

import numpy as np
import pandas as pd

from data_kratos.analysis import _transform, _types, _worker
from data_kratos.analysis._table_args import column_id, column_ids, single_table
from data_kratos.contracts.errors import Invalid

PROFILE = "profile.table@1"
DISTRIBUTION = "describe.numeric@2"
TOP = "rank.top@1"


def native_numeric(series, declared):
    if declared:
        return declared in {"numeric", "percentage_to_float", "numeric_with_suffix"}
    if pd.api.types.is_bool_dtype(series):
        return False
    if pd.api.types.is_numeric_dtype(series):
        return True
    kinds = {type(value) for value in _types.normalized_values(series) if value is not None}
    return bool(kinds) and kinds <= {int, float}


def _outside_finite_range(value):
    if type(value) in (int, float):
        # Called only after the shared numerical conversion has rejected the value.
        return True
    if not isinstance(value, str):
        return False
    token = value.strip().replace("，", ",")
    if token.lower().lstrip("+-") in {"inf", "infinity", "nan"}:
        return True
    return bool(_types.NUMBER.fullmatch(token)) and not isfinite(float(token.replace(",", "")))


def numeric_sample(series, declared=None):
    """Return finite values and mutually exclusive counts, preserving numeric zeros."""
    original = _types.normalized_values(series)
    missing = original.count(None)
    finite = []
    bad, nonfinite = 0, 0
    for value in original:
        if value is None:
            continue
        parsed = _types.number(value)
        if parsed is not _types.INVALID:
            finite.append(parsed)
        elif _outside_finite_range(value):
            nonfinite += 1
        else:
            bad += 1
    counts = {"rows_total": len(original), "valid": len(finite), "missing": missing, "non_numeric": bad,
              "nonfinite_excluded": nonfinite, "zeros": sum(value == 0 for value in finite)}
    declared_nonnumeric = declared and not native_numeric(series, declared)
    present = [value for value in original if value is not None]
    # Numeric-looking identifiers preserved by ingestion remain text.
    codes = present and all(isinstance(value, str) and _types.NUMBER.fullmatch(value.strip()) for value in present) and any(
        _types.LEADING_ZERO.fullmatch(value.strip()) for value in present)
    compatible = not declared_nonnumeric and not codes and (
        native_numeric(series, declared) or bool(finite) or bool(nonfinite) or not present)
    return finite, counts, compatible


def _selected(args, frames, *, required):
    name, frame = single_table(args, frames, {"columns"})
    columns = args.get("columns", list(frame.columns) if not required else None)
    return name, frame, column_ids(columns, frame.columns, ["args", "columns"])


def validate_profile(args, frames):
    name, _, columns = _selected(args, frames, required=False)
    return {"input": name, "columns": columns}


def validate_distribution(args, frames):
    name, frame, columns = _selected(args, frames, required=True)
    declared = frame.attrs.get("column_types", {})
    for col in columns:
        _types.require_number_format(frame[col], ["args", "columns", col])
        if not numeric_sample(frame[col], declared.get(col))[2]:
            raise Invalid(f"列 {col!r} 不是数值列", ["args", "columns", col])
    return {"input": name, "columns": columns}


def _identity(value):
    if isinstance(value, dict):
        return ("object", frozenset((key, _identity(item)) for key, item in value.items()))
    if isinstance(value, list):
        return ("array", tuple(_identity(item) for item in value))
    return (_types.scalar_kind(value) or type(value).__name__, value)


def _iqr(finite, counts, reason):
    result = {key: counts[key] for key in ("valid", "missing", "non_numeric", "nonfinite_excluded")}
    result.update(q1=None, q3=None, iqr=None, lower=None, upper=None, outliers=None, status="undetermined")
    if reason:
        return {**result, "reason": reason}
    array = np.asarray(finite, dtype=float)
    magnitude = float(np.abs(array).max())
    scale = magnitude if magnitude > 1e300 else 1.0
    q1, q3 = map(float, np.quantile(array / scale, [0.25, 0.75], method="linear"))
    width = q3 - q1
    result.update(q1=q1 * scale, q3=q3 * scale)
    if not width:
        return {**result, "iqr": 0, "reason": "IQR 为零"}
    lower, upper = q1 - 1.5 * width, q3 + 1.5 * width
    bounds = [value * scale for value in (width, lower, upper)]
    result.update(zip(("iqr", "lower", "upper"), (value if isfinite(value) else None for value in bounds), strict=True))
    outliers = sum(not lower <= value / scale <= upper for value in finite)
    return {**result, "outliers": int(outliers), "status": "determined", "reason": None}


def profile(args, frame, adopted):
    declared = frame.attrs.get("column_types", {})
    source_types = {column["name"]: column["dtype"] for column in adopted.get("source_columns", [])}
    meanings = (adopted.get("description") or {}).get("columns", {})
    results = {}
    for col in args["columns"]:
        series = frame[col]
        original = _types.normalized_values(series)
        present = [value for value in original if value is not None]
        finite, numeric, compatible = numeric_sample(series, declared.get(col))
        missing = len(series) - len(present)
        valid = numeric["valid"] if compatible else len(present)
        reason = "非数值列" if not compatible else ("没有有限观测" if not finite else None)
        first = _identity(present[0]) if present else None
        results[col] = {"original_type": source_types.get(col) or declared.get(col) or str(series.dtype),
                        "description": meanings.get(col), "rows_total": len(series),
                        "valid": valid, "missing": missing, "excluded": len(present) - valid,
                        "constant": bool(present) and all(_identity(value) == first for value in present[1:]),
                        "iqr": _iqr(finite, numeric, reason)}
    return {"columns": results, "input_ref": adopted["ref"], "rows_total": len(frame),
            "description_revision": adopted.get("description_revision"), "limits": []}


def distribution(args, frame, describe):
    columns = {}
    declared = frame.attrs.get("column_types", {})
    for col in args["columns"]:
        finite, counts, _ = numeric_sample(frame[col], declared.get(col))
        columns[col] = describe(np.asarray(finite, dtype=float), counts, stable=True)
    return {"columns": columns, "rows_total": len(frame), "limits": []}


def validate_top(args, frames):
    name, frame = single_table(args, frames, {"sort_by", "n", "direction", "columns", "save_as"})
    n = args.get("n", 10)
    if type(n) is not int or n <= 0:
        raise Invalid("n 须为正整数", ["args", "n"])
    direction = args.get("direction", "desc")
    if direction not in ("asc", "desc"):
        raise Invalid("排序方向须为 asc 或 desc", ["args", "direction"])
    declared = frame.attrs.get("column_types", {})
    if "sort_by" in args:
        sort_by = column_id(args["sort_by"], frame.columns, ["args", "sort_by"])
    else:
        sort_by = next((col for col in frame if native_numeric(frame[col], declared.get(col))), None)
        if sort_by is None:
            raise Invalid("输入没有数值列，请显式指定排序列", ["args", "sort_by"])
    _transform.check_sort(frame[sort_by], ["args", "sort_by"])
    columns = column_ids(args.get("columns", list(frame.columns)), frame.columns, ["args", "columns"])
    save_as = args.get("save_as")
    if "save_as" in args and (not isinstance(save_as, str) or not save_as.strip()):
        raise Invalid("另存名称须为非空文本", ["args", "save_as"])
    return {"input": name, "sort_by": sort_by, "n": n, "direction": direction, "columns": columns,
            **({"save_as": save_as.strip()} if save_as else {})}


def top(args, frame, adopted):
    rule = {"column": args["sort_by"], "direction": args["direction"], "nulls": "last"}
    ordered = _transform.sort_table(frame.reset_index(drop=True), [rule])
    selected = ordered.iloc[:args["n"]].loc[:, args["columns"]].copy()
    _, values = _worker.jsonable(selected)
    rows = [[_types.preview_value(value) for value in row] for row in values]
    input_rows = [int(index) + 1 for index in selected.index]
    stats = {"input_rows": len(frame), "output_rows": len(selected), "columns": args["columns"],
             "sort_by": args["sort_by"], "direction": args["direction"], "n": args["n"],
             "input_ref": adopted["ref"], "preview": rows[:10], "limits": []}
    if not args.get("save_as"):
        return None, stats, {"output_input_rows": input_rows, "rows": rows}
    declared = frame.attrs.get("column_types", {})
    units = _transform.units_for(frame, adopted)
    selected.attrs["column_types"] = {col: declared[col] for col in selected if col in declared}
    selected.attrs["column_units"] = {col: units[col] for col in selected if col in units}
    return selected, stats, {"output_input_rows": input_rows}
