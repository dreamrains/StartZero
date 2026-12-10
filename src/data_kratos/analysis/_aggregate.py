"""单表的类型化分组和基础聚合。"""

from __future__ import annotations

import math
import statistics
from numbers import Real

import pandas as pd

from data_kratos.analysis import _transform, _types
from data_kratos.analysis._table_args import column_id, column_ids, single_table
from data_kratos.contracts.errors import Invalid

NUMERIC = ("SUM", "MEAN", "MIN", "MAX")
OPERATIONS = ("SIZE", "COUNT", "NUNIQUE", *NUMERIC)


def validate(args, frames):
    name, frame = single_table(args, frames, {"group_by", "aggregations", "order_by", "limit"})
    keys = [] if args.get("group_by") == [] else column_ids(args.get("group_by"), frame, ["args", "group_by"])
    specs = args.get("aggregations")
    if not isinstance(specs, list) or not specs:
        raise Invalid("须声明至少一个聚合", ["args", "aggregations"])
    for column in keys:
        _scalar_column(frame[column], ["args", "group_by", column])
    names = set(keys)
    for index, spec in enumerate(specs):
        path = ["args", "aggregations", index]
        if not isinstance(spec, dict) or spec.get("op") not in OPERATIONS:
            raise Invalid("须声明受支持的聚合操作", path)
        output, op = spec.get("name"), spec["op"]
        if not isinstance(output, str) or not output.strip() or output in names:
            raise Invalid("聚合输出列 ID 须非空且唯一", path + ["name"])
        names.add(output)
        expected = {"name", "op"} if op == "SIZE" else {"name", "op", "column"}
        if set(spec) != expected:
            raise Invalid("SIZE 数行；其余聚合须指定目标列", path)
        if op != "SIZE":
            target = column_id(spec["column"], frame, path + ["column"])
            if op == "NUNIQUE":
                _scalar_column(frame[target], path + ["column"], allow_nonfinite=True)
    params = {"input": name, "group_by": keys, "aggregations": specs}
    if "order_by" in args:
        params["order_by"] = _transform.order_rules(args["order_by"], names, ["args", "order_by"])
        for rule in params["order_by"]:
            if rule["column"] in keys:
                _transform.check_sort(frame[rule["column"]], ["args", "order_by", rule["column"]])
    if "limit" in args:
        limit = args["limit"]
        if type(limit) is not int or limit < 1:
            raise Invalid("limit 须为正整数", ["args", "limit"])
        params["limit"] = limit
    return params


def _scalar_column(series, path, allow_nonfinite=False):
    for value in _types.normalized_values(series):
        if value is None or _types.scalar_kind(value) is not None or (allow_nonfinite and isinstance(value, Real)):
            continue
        raise Invalid(f"列 {series.name!r} 含不可分组或去重的值，请先显式清洗或取字段", path)


def _identity(value):
    if value is None:
        return "missing", None
    return _types.scalar_kind(value) or "numeric", value


def _metric(op, values):
    observed = [value for value in values if value is not None]
    missing = len(values) - len(observed)
    if op == "COUNT":
        return len(observed), {"valid": len(observed), "missing": missing, "excluded": 0}
    if op == "NUNIQUE":
        unique = {_identity(value) for value in observed}
        return len(unique), {"valid": len(observed), "missing": missing, "excluded": 0}
    numeric = [value for value in observed if _types.finite_number(value)]
    counts = {"valid": len(numeric), "missing": missing, "excluded": len(observed) - len(numeric)}
    if not numeric:
        return None, {**counts, "reason": "组内没有有限数值"}
    try:
        if op == "SUM":
            value = math.fsum(numeric) if any(not isinstance(item, int) for item in numeric) else sum(numeric)
        elif op == "MEAN":
            value = statistics.mean(numeric)
        elif op == "MIN":
            value = min(numeric)
        else:
            value = max(numeric)
        if _types.finite_number(value):
            return value, counts
    except (ValueError, OverflowError):
        pass
    return None, {**counts, "reason": "聚合结果超出有限数值范围"}


def aggregate(args, frame, adopted):
    keys, specs = args["group_by"], args["aggregations"]
    wanted = set(keys) | {spec["column"] for spec in specs if "column" in spec}
    columns = {col: _types.normalized_values(frame[col]) for col in wanted}
    buckets = {} if keys else {(): list(range(len(frame)))}
    for position, key in enumerate(zip(*(columns[col] for col in keys), strict=True)):
        identity = tuple(_identity(value) for value in key)
        buckets.setdefault(identity, []).append(position)
    rows, groups = [], []
    for identity, positions in buckets.items():
        group = [value for _, value in identity]
        row, measures = list(group), {}
        for spec in specs:
            op = spec["op"]
            if op == "SIZE":
                value, counts = len(positions), {"valid": len(positions), "missing": 0, "excluded": 0}
            else:
                value, counts = _metric(op, [columns[spec["column"]][pos] for pos in positions])
            row.append(value)
            measures[spec["name"]] = {"value": value, **counts}
        rows.append(row)
        groups.append({"key": dict(zip(keys, map(_types.preview_value, group), strict=True)),
                       "key_types": dict(zip(keys, (kind for kind, _ in identity), strict=True)),
                       "input_rows": [pos + 1 for pos in positions], "aggregations": measures})
    labels = [*keys, *(spec["name"] for spec in specs)]
    result = pd.DataFrame(rows, columns=labels, dtype=object)
    if "order_by" in args:
        result = _transform.sort_table(result, args["order_by"])
    if "limit" in args:
        result = result.iloc[:args["limit"]]
    declared = frame.attrs.get("column_types", {})
    result.attrs["column_types"] = {**{col: declared[col] for col in keys if col in declared},
                                    **{spec["name"]: "numeric" for spec in specs}}
    units = _transform.units_for(frame, adopted)
    result.attrs["column_units"] = {**{col: units[col] for col in keys if col in units},
                                    **{spec["name"]: units[spec["column"]] for spec in specs
                                       if spec["op"] in NUMERIC and spec["column"] in units}}
    result.attrs["window"] = frame.attrs.get("window")
    stats = {"input_rows": len(frame), "output_rows": len(result), "groups_total": len(buckets),
             "groups_omitted": len(buckets) - len(result), "group_by": keys, "aggregations": specs,
             "order_by": args.get("order_by", []), "limits": []}
    if len(buckets) > len(result):
        stats["limits"] = [f"按请求返回前 {len(result)} 组，共 {len(buckets)} 组"]
    return result, stats, {"groups": [groups[pos] for pos in result.index], "window": result.attrs["window"]}
