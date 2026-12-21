"""Explicit independent source operations and natural-day joint calculations."""

from collections import Counter, defaultdict

import pandas as pd

from data_kratos.analysis import _observations, _source_totals, _transform, _types
from data_kratos.analysis._table_args import column_id
from data_kratos.contracts.errors import Invalid

ID = "multi.sources@1"
MAX_INPUTS = 16
OPERATIONS = ("independent", "joint")
COMBINE = ("parallel", "sum", "difference")
PARAMS = {
    "operation": {"type": "string", "required": True, "enum": list(OPERATIONS)},
    "operations": {"type": "array", "minItems": 1, "maxItems": MAX_INPUTS,
                   "description": "independent 专用。按输入分别指定一种已有单表方法，各自保留结果或错误。",
                   "items": {"type": "object", "required": ["input", "method", "args"],
                             "properties": {"input": {"type": "string"}, "method": {"type": "string"},
                                            "args": {"type": "object", "description": "按单表方法签名，input 由外层指定"}}}},
    "metrics": {"type": "array", "minItems": 2, "maxItems": MAX_INPUTS,
                "description": "joint 专用。按顺序声明全部必要输入的实际日期和指标列，逐源按自然日求和。",
                "items": {"type": "object", "required": ["input", "date_column", "metric_column"],
                          "properties": {"input": {"type": "string"}, "date_column": {"type": "string"},
                                         "metric_column": {"type": "string"},
                                         "number_format": {"type": "string", "enum": list(_types.NUMBER_FORMATS)}}}},
    "combine": {"type": "string", "enum": list(COMBINE),
                "description": "joint 专用。parallel 为按日并列，sum 为全部声明源合计，difference 为第一源减第二源。"},
}
EXAMPLE_INPUTS = (("A", "source:activity_snapshot:v1"), ("B", "source:partner:v1"))
EXAMPLE = {"operation": "joint", "combine": "parallel", "metrics": [
    {"input": name, "date_column": "day", "metric_column": "amount"} for name, _ in EXAMPLE_INPUTS
]}
INDEPENDENT_EXAMPLE = {"operation": "independent", "operations": [
    {"input": name, "method": "aggregate.groups@1", "args": {"group_by": ["day"],
     "aggregations": [{"name": name+"_rows", "op": "SIZE"}, {"name": name+"_amount", "op": "SUM", "column": "amount"}]}}
    for name, _ in EXAMPLE_INPUTS
]}


def validate(args, inputs):
    operation = args.get("operation")
    if operation not in OPERATIONS:
        raise Invalid("operation 须为 independent 或 joint", ["args", "operation"])
    if operation == "joint":
        if set(args) != {"operation", "metrics", "combine"} or args.get("combine") not in COMBINE:
            raise Invalid("joint 须提供 metrics 和 combine（parallel、sum 或 difference）", ["args"])
        key, required, allowed = "metrics", {"input", "date_column", "metric_column"}, {"number_format"}
    else:
        if set(args) != {"operation", "operations"}:
            raise Invalid("independent 须提供 operations", ["args"])
        key, required, allowed = "operations", {"input", "method", "args"}, set()
    entries = args[key]
    if (not isinstance(entries, list) or len(entries) != len(inputs) or any(
            not isinstance(entry, dict) or not required <= entry.keys() <= required | allowed
            or not isinstance(entry.get("input"), str) for entry in entries)):
        raise Invalid("每个输入须有一项对应操作", ["args", key])
    names = [entry["input"] for entry in entries]
    if len(set(names)) != len(names) or set(names) != set(inputs):
        raise Invalid("逐项声明须对应全部输入别名且无重复", ["args", key])
    if operation == "independent":
        for index, entry in enumerate(entries):
            params = entry["args"]
            # A copied single-source template has a local placeholder. Only a second
            # bound role contradicts the explicit outer assignment.
            if (isinstance(params, dict) and "input" in params and
                    (not isinstance(params["input"], str) or
                     params["input"] in inputs and params["input"] != entry["input"])):
                raise Invalid("子操作的 input 与外层输入别名冲突", ["args", key, index, "args", "input"])
    return entries


def align(entries, combine, bound, frames, source_limits=()):
    if combine == "difference" and len(entries) != 2:
        raise Invalid("difference 须声明正好两源", ["args", "combine"])
    identities = [item.get("source_id") or item.get("result_id") for item in bound.values()]
    if len(set(identities)) != len(identities):
        raise Invalid("联合计算不能重复使用同一源版或结果身份", ["inputs"])
    scopes, daily, zones, meanings, grains = {}, {}, set(), set(), set()
    for index, entry in enumerate(entries):
        name = entry["input"]
        item, frame = bound[name], frames[name]
        path = ["args", "metrics", index]
        day = column_id(entry["date_column"], frame.columns, [*path, "date_column"])
        metric = column_id(entry["metric_column"], frame.columns, [*path, "metric_column"])
        if day == metric:
            raise Invalid("日期列和指标列须为不同列", path)
        fmt = entry.get("number_format")
        if fmt is not None and fmt not in _types.NUMBER_FORMATS:
            raise Invalid("数字格式须为 decimal_point 或 decimal_comma", [*path, "number_format"])
        if fmt is None:
            _types.require_number_format(frame[metric], [*path, "metric_column"])
        values, scope, observed_zones = _daily(frame[day], frame[metric], fmt)
        if not values:
            raise Invalid(f"{item['ref']} 没有日期和指标均有效的观测", path)
        description = item.get("description") or {}
        column = description.get("columns", {}).get(metric, {})
        unit = _transform.units_for(frame, item).get(metric)
        meanings.add(column.get("meaning") or None)
        grains.add(description.get("grain") or None)
        zones.update(observed_zones)
        daily[name] = values
        scopes[name] = {"ref": item["ref"], "date_column": day, "metric_column": metric, "unit": unit,
                        "grain": description.get("grain") or None, "measure": column.get("meaning") or None,
                        "number_format": fmt, "description_revision": item.get("description_revision"), **scope}
    if len(zones) != 1:
        raise Invalid("联合计算的有效观测须使用同一时区或同为无时区", ["args", "metrics"])
    days = sorted(set().union(*daily.values()))
    common_units = {scope["unit"] for scope in scopes.values()}
    limits = []
    if combine != "parallel":
        if len(common_units) != 1 or None in common_units:
            limits.append("各源单位缺少相同的已确认依据")
        if len(meanings) != 1 or None in meanings or len(grains) != 1 or None in grains:
            limits.append("各源缺少可使用的同一已确认度量和粒度")
        if any(len(values) != len(days) for values in daily.values()):
            limits.append("各源有效自然日集合不同，所求联合量缺少共同观测窗口")
        if combine == "sum" and not limits and source_limits:
            limits.extend(_source_totals.sum_limits(scopes, frames, source_limits))
    elif len(common_units) != 1 or None in common_units:
        limits.append("各源单位不同或未知，并列值按源保留")
    names = [f"value:{name}" for name in daily]
    rows = [[day.isoformat(), *(_observations.number(values.get(day)) for values in daily.values())] for day in days]
    columns = ["date", *names]
    units = {col: scope["unit"] for col, scope in zip(names, scopes.values(), strict=True) if scope["unit"]}
    if combine != "parallel" and not limits:
        columns.append("combined")
        units["combined"] = next(iter(common_units))
        for day, row in zip(days, rows, strict=True):
            values = [series[day] for series in daily.values()]
            total = sum(values) if combine == "sum" else values[0] - values[1]
            row.append(_observations.number(total))
        if any(row[-1] is None for row in rows):
            limits.append("部分联合值超出可表示范围")
    frame = pd.DataFrame(rows, columns=columns, dtype=object)
    frame.attrs["column_units"] = units
    scope = {"sources": scopes, "source_count": len(scopes), "timezone": next(iter(zones)),
             "union_days": len(days), "union_start": days[0].isoformat(), "union_end": days[-1].isoformat(),
             "combine": combine, "limits": limits}
    return frame, scope


def _daily(dates, metrics, fmt):
    buckets = defaultdict(int)
    excluded = Counter()
    timestamps, zones = set(), set()
    for date_cell, metric_cell in zip(_types.normalized_values(dates), _types.normalized_values(metrics), strict=True):
        stamp = _types.calendar_timestamp(date_cell)
        value = _types.number(metric_cell, fmt)
        if stamp is None or value is _types.INVALID:
            if stamp is None:
                excluded["missing_date" if date_cell is None else "invalid_date"] += 1
            if value is _types.INVALID:
                excluded["missing_metric" if metric_cell is None else "invalid_metric"] += 1
            excluded["rows"] += 1
            continue
        timestamps.add(stamp)
        zones.add(str(stamp.tzinfo) if stamp.utcoffset() is not None else None)
        buckets[stamp.date()] += value if type(value) is int else _observations.exact(value)
    totals = buckets
    if any(not _types.finite_number(total) for total in totals.values()):
        raise Invalid(f"指标 {metrics.name!r} 的日合计超出可表示范围", ["args", "metrics"])
    days = sorted(totals)
    return totals, {"input_rows": len(dates), "valid_rows": len(dates) - excluded["rows"],
                    "excluded_rows": excluded.pop("rows", 0), "excluded_by_reason": dict(excluded),
                    "distinct_timestamps": len(timestamps), "observed_days": len(days),
                    "observed_start": days[0].isoformat() if days else None,
                    "observed_end": days[-1].isoformat() if days else None,
                    "span_days": (days[-1] - days[0]).days + 1 if days else 0}, zones
