"""两期比较 V2：保留自然日、实际观测和公式两端的独立覆盖。"""

from datetime import date, datetime, timezone
from math import isfinite
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import pandas as pd

from data_kratos.analysis import _explore, _periods, _transform, _types
from data_kratos.analysis._table_args import column_id, single_table
from data_kratos.contracts.errors import Invalid

ID = "compare.periods@2"
PARAMS = {
    **_periods.PARAMS,
    "metric_column": {"type": "string", "description": "单指标计算时指定可加数值列"},
    "aggregation": {"type": "string", "enum": ["sum", "ratio_of_sums"],
                    "description": "按有限有效值求和，或分子合计除以分母合计"},
    "denominator_column": {"type": "string", "description": "ratio_of_sums 必填的实际分母列"},
    "timezone": {"type": "string", "description": "所选 IANA 时区或 ±HH:MM；省略时沿用同一源时区或统一无时区"},
    "ratio_scope": {"type": "string", "enum": list(_types.RATIO_SCOPES),
                    "description": "比率默认 full（全窗口）；明确要求时用 paired（共同有效行）或 columns（各列独立）"},
    "period_b_incomplete": {"type": "string", "description": "明确说明后期采样尚未结束的依据；无依据时省略"},
    "metrics": {"type": "array", "items": {"type": "object"},
                "description": "同一窗口多个指标，每项给 name、metric_column、aggregation，"
                               "比率另给 denominator_column，可选 ratio_scope。与单指标参数二选一。"},
}
MEASURE_FIELDS = {"metric_column", "aggregation", "denominator_column", "ratio_scope"}
PERIOD_KEYS = ("period_a", "period_b")


def _zone(value):
    if isinstance(value, str):
        try:
            return ZoneInfo(value)
        except (ValueError, ZoneInfoNotFoundError):
            if len(value) == 6 and value[0] in "+-" and value[3] == ":":
                try:
                    return datetime.fromisoformat(f"2000-01-01T00:00:00{value}").tzinfo
                except ValueError:
                    pass
    raise Invalid("timezone 须为有效 IANA 时区或 ±HH:MM", ["args", "timezone"])


def _timestamps(series, zone):
    stamps = [_types.calendar_timestamp(value) for value in series]
    observed = [stamp for stamp in stamps if stamp is not None]
    aware = {str(stamp.tzinfo) for stamp in observed if stamp.utcoffset() is not None}
    if aware and (any(stamp.utcoffset() is None for stamp in observed) or (zone is None and len(aware) > 1)):
        raise Invalid("日期列含混用的时间基准；请统一时间基准或为不同时区的时间戳指定 timezone",
                      ["args", "date_column"])
    if zone is not None and aware:
        return [stamp.astimezone(zone) if stamp is not None else None for stamp in stamps]
    return stamps


def _metric_columns(args, frame, path, checked):
    fields = ["metric_column"]
    aggregation = args.get("aggregation")
    if aggregation == "ratio_of_sums":
        fields.append("denominator_column")
        if args.get("ratio_scope", "full") not in _types.RATIO_SCOPES:
            raise Invalid("ratio_scope 须为 full、paired 或 columns", [*path, "ratio_scope"])
    elif aggregation != "sum" or {"denominator_column", "ratio_scope"} & args.keys():
        raise Invalid("aggregation 须为 sum 或 ratio_of_sums；仅比率声明分母列", [*path, "aggregation"])
    columns = {key: column_id(args.get(key), frame.columns, [*path, key]) for key in fields}
    declared = frame.attrs.get("column_types", {})
    for key, col in columns.items():
        if col in checked:
            continue
        _types.require_number_format(frame[col], [*path, key])
        if not _explore.numeric_rows(frame[col], declared.get(col))[2]:
            raise Invalid(f"列 {col!r} 须为数值列", [*path, key])
        checked.add(col)


def validate(args, frames):
    name, frame = single_table(args, frames, set(PARAMS))
    column = column_id(args.get("date_column"), frame.columns, ["args", "date_column"])
    if "metrics" in args:
        metrics = args["metrics"]
        if args.keys() & MEASURE_FIELDS or not isinstance(metrics, list) or not metrics:
            raise Invalid("metrics 须为非空数组，并与单指标参数二选一", ["args", "metrics"])
        names = set()
        for index, metric in enumerate(metrics):
            if (not isinstance(metric, dict) or metric.keys() - MEASURE_FIELDS - {"name"}
                    or not isinstance(metric.get("name"), str) or not metric["name"].strip()
                    or metric["name"] in names):
                raise Invalid("每项须声明唯一的指标名称及受支持的指标参数", ["args", "metrics", index])
            names.add(metric["name"])
    else:
        _metric_columns(args, frame, ["args"], set())
    periods = {key: _periods._period(args.get(key), key) for key in PERIOD_KEYS}
    if "period_b_incomplete" in args and (
        not isinstance(args["period_b_incomplete"], str) or not args["period_b_incomplete"].strip()
    ):
        raise Invalid("须提供采样尚未结束的依据", ["args", "period_b_incomplete"])
    return {**args, **periods, "date_column": column, "input": name}


def _finite(value):
    try:
        return value if isfinite(value) else None
    except OverflowError:
        return None


def _instants(stamps):
    return {stamp.astimezone(timezone.utc).isoformat() if stamp.utcoffset() is not None else stamp.isoformat()
            for stamp in stamps}


def _measure(values):
    rows, counts, _ = _explore.numeric_rows(values)
    finite = rows if counts["valid"] == len(rows) else [v for v in rows if v is not None]
    return {**counts, "sum": _types.numeric_total(finite)}, rows


def _window(bounds, stamps, table, incomplete):
    start, end = bounds
    positions = [pos for pos, stamp in enumerate(stamps) if stamp is not None and start <= stamp.date() <= end]
    observed = [stamps[pos] for pos in positions]
    days = {stamp.date() for stamp in observed}
    instants = _instants(observed)
    result = {"start": start.isoformat(), "end": end.isoformat(), "window_days": (end - start).days + 1,
              "rows": len(positions), "observed_days": len(days), "distinct_timestamps": len(instants),
              "duplicate_timestamp_rows": len(observed) - len(instants),
              "observed_start": min(days).isoformat() if days else None, "observed_end": max(days).isoformat() if days else None,
              "collection_status": "incomplete" if incomplete else "unknown",
              "collection_note": f"后期采样未结束：{incomplete}" if incomplete else "采样完整性未知"}
    return result, table.iloc[positions], positions


def _window_metric(window, selected, args):
    metric, numerator_rows = _measure(selected[args["metric_column"]])
    value, denominator, reason = metric["sum"], None, None
    if value is None:
        reason = "分子没有可用合计" if "denominator_column" in args else "没有可用合计"
    ratio = {}
    if "denominator_column" in args:
        denominator, denominator_rows = _measure(selected[args["denominator_column"]])
        pairs = list(zip(numerator_rows, denominator_rows, strict=True))
        value, ratio = _types.ratio_of_sums(pairs, args.get("ratio_scope", "full"))
        if value is None:
            if ratio["ratio_scope"] == "full" and ratio["paired_rows"] < len(selected):
                reason = "部分行缺少有限操作数，全窗口比率未知"
            elif ratio["denominator_sum"] == 0:
                reason = "分母合计为零"
            elif reason is None:
                reason = "无有效数值、分母为零或结果溢出"
    scope = ("unknown" if value is None else ratio["ratio_scope"] if ratio else
             "known_subtotal" if metric["valid"] < len(selected) else "all_input_rows")
    return {**window, "metric": metric, "denominator": denominator, "value": value, "value_unknown": reason,
            "value_scope": scope, **ratio}


def compare(args, table, adopted):
    zone = _zone(args["timezone"]) if "timezone" in args else None
    dates = table[args["date_column"]]
    stamps = _timestamps(dates, zone)
    windows = [tuple(date.fromisoformat(args[key][bound]) for bound in ("start", "end")) for key in PERIOD_KEYS]
    a, af, a_pos = _window(windows[0], stamps, table, None)
    b, bf, b_pos = _window(windows[1], stamps, table, args.get("period_b_incomplete"))
    union, overlap = set(a_pos) | set(b_pos), set(a_pos) & set(b_pos)
    first_start, last_end = min(start for start, _ in windows), max(end for _, end in windows)
    overlap_days = max(0, (min(end for _, end in windows) - max(start for start, _ in windows)).days + 1)
    missing_date = int(dates.isna().sum())
    coverage = {"window_union_days": a["window_days"] + b["window_days"] - overlap_days,
                "window_span_days": (last_end - first_start).days + 1, "overlap_days": overlap_days,
                "observed_union_days": len({stamps[pos].date() for pos in union}),
                "overlap_rows": len(overlap), "outside_rows": sum(stamp is not None for stamp in stamps) - len(union),
                "missing_date": missing_date, "invalid_date": stamps.count(None) - missing_date}
    basis = args.get("timezone") or next((str(stamp.tzinfo) for stamp in stamps
                                        if stamp is not None and stamp.utcoffset() is not None), "统一无时区")
    effects = {"input_ref": adopted["ref"], "date_column": args["date_column"],
               "period_a_rows": _member_rows(a_pos, dates, stamps), "period_b_rows": _member_rows(b_pos, dates, stamps)}
    shared = {"coverage": coverage, "date_basis": basis, "description_revision": adopted.get("description_revision")}
    units = _transform.units_for(table, adopted)
    if "metrics" not in args:
        rows, stats = _comparison(args, a, af, b, bf, shared, units)
        return pd.DataFrame(rows, dtype=object), stats, effects

    rows, metrics = [], []
    checked = set()
    for index, metric in enumerate(args["metrics"]):
        name = metric["name"]
        try:
            _metric_columns(metric, table, ["args", "metrics", index], checked)
        except Invalid as error:
            metrics.append({"name": name, "status": "unavailable", "reason": str(error)})
            rows.append({"metric_name": name, "status": "unavailable", "reason": str(error)})
            continue
        entries, stats = _comparison(metric, a, af, b, bf, shared, units)
        metrics.append({"name": name, "status": "computed", **stats})
        rows.extend({"metric_name": name, "status": "computed", **row, "difference": stats["difference"],
                     "relative_change": stats["relative_change"]} for row in entries)
    limits = [f"{m['name']}：{limit}" for m in metrics for limit in m.get("limits", [m.get("reason")]) if limit]
    return pd.DataFrame(rows, dtype=object), {**shared, "period_a": a, "period_b": b,
                                             "metrics": metrics, "limits": limits}, effects


def _comparison(args, a, af, b, bf, shared, units):
    a, b = _window_metric(a, af, args), _window_metric(b, bf, args)
    base = a["value"]
    diff = _types.numeric_total([b["value"], -base]) if base is not None and b["value"] is not None else None
    relative = _finite(diff / abs(base)) if diff is not None and base else None
    limits = []
    if diff is None:
        limits.append("任一期比较值未知或差值不可表示，相对变化也未知")
    elif relative is None:
        limits.append("基期为零或相对变化不可表示，相对变化未知")
    if shared["coverage"]["overlap_days"]:
        limits.append("两期重复日期分别计入各期，窗口并集只计一次")
    if "known_subtotal" in (a["value_scope"], b["value_scope"]):
        limits.append("指标有缺失或无效值的期间仅有已知小计，变化也只比较可用部分")
    metric = args["metric_column"]
    denominator = args.get("denominator_column")
    formula = f"SUM({metric})" + (f"/SUM({denominator})" if denominator else "")
    stats = {**shared, "period_a": a, "period_b": b, "difference": diff, "relative_change": relative,
             "relative_denominator": abs(base) if base is not None else None,
             "formula": {"value": formula, "difference": "B−A", "relative_change": "(B−A)/abs(A)"},
             "unit": None if denominator else units.get(metric),
             "metric_unit": units.get(metric), "denominator_unit": units.get(denominator),
             "limits": limits}
    if denominator and all(period.get("ratio_scope") == "full" and period["value"] is not None
                           for period in (a, b)):
        # Keep the ratio as its actual operands. A displayed rounded ratio cannot reproduce the exact numerator.
        product = {key: {"scale": period["denominator_sum"], "unit_value_numerator": period["numerator_sum"],
                         "unit_value_denominator": period["denominator_sum"], "amount": period["numerator_sum"]}
                   for key, period in zip(PERIOD_KEYS, (a, b), strict=True)}
        product["net_amount_change"] = _types.numeric_total([b["numerator_sum"], -a["numerator_sum"]])
        if 0 < b["denominator_sum"] < a["denominator_sum"] and b["value"] > a["value"] and product["net_amount_change"] is not None:
            # Holding the old total requires the old numerator over the new scale.
            needed = _types.numeric_total([a["numerator_sum"]], b["denominator_sum"])
            product["break_even"] = {"numerator": a["numerator_sum"], "denominator": b["denominator_sum"],
                                     "value": needed}
            product["offset"] = "insufficient" if product["net_amount_change"] < 0 else "at_least_full"
        product["scope"] = "核分量与实际合计的算术关系和净变化。未检验业务成因，不判断驱动或拖累，不分配贡献。"
        stats["product_reconciliation"] = product
    rows = []
    for label, period in (("基期", a), ("对比期", b)):
        row = {"period": label, **{key: value for key, value in period.items() if key not in {"metric", "denominator"}},
               **{f"metric_{key}": value for key, value in period["metric"].items() if key != "rows_total"},
               "formula": formula}
        if denominator:
            row.update({f"denominator_{key}": value for key, value in period["denominator"].items() if key != "rows_total"})
        if "product_reconciliation" in stats:
            row["net_amount_change"] = stats["product_reconciliation"]["net_amount_change"]
            row["offset"] = stats["product_reconciliation"].get("offset")
        rows.append(row)
    return rows, stats


def _member_rows(positions, raw, stamps):
    return [{"input_row": pos + 1,
             "timestamp": raw.iloc[pos] if isinstance(raw.iloc[pos], str) else raw.iloc[pos].isoformat(),
             "window_timestamp": stamps[pos].isoformat()} for pos in positions]
