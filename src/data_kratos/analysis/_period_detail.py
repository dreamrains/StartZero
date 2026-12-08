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
    "aggregation": {"type": "string", "required": True, "enum": ["sum", "ratio_of_sums"],
                    "description": "按有限有效值求和，或分子合计除以分母合计"},
    "denominator_column": {"type": "string", "description": "ratio_of_sums 必填的实际分母列"},
    "timezone": {"type": "string", "description": "所选 IANA 时区或 ±HH:MM；省略时沿用同一源时区或统一无时区"},
    "period_b_incomplete": {"type": "string", "description": "明确说明后期采样尚未结束的依据；无依据时省略"},
}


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


def _stamp(value):
    if isinstance(value, (dict, list)):
        return None
    parsed = _periods._timestamp(value)
    if isinstance(value, str) and parsed is not None:
        # The ISO check is shared with V1; Timestamp also retains fractional nanoseconds.
        try:
            return pd.Timestamp(value.strip())
        except (ValueError, OverflowError):
            return parsed
    return parsed


def _timestamps(series, zone):
    stamps = [_stamp(value) for value in series]
    observed = [stamp for stamp in stamps if stamp is not None]
    aware = {str(stamp.tzinfo) for stamp in observed if stamp.utcoffset() is not None}
    if aware and (any(stamp.utcoffset() is None for stamp in observed) or (zone is None and len(aware) > 1)):
        raise Invalid("日期列含混用的时间基准；请统一时间基准或为不同时区的时间戳指定 timezone",
                      ["args", "date_column"])
    if zone is not None and aware:
        return [stamp.astimezone(zone) if stamp is not None else None for stamp in stamps]
    return stamps


def validate(args, frames):
    name, frame = single_table(args, frames, set(PARAMS))
    fields = ["date_column", "metric_column"]
    aggregation = args.get("aggregation")
    if aggregation == "ratio_of_sums":
        fields.append("denominator_column")
    elif aggregation != "sum" or "denominator_column" in args:
        raise Invalid("aggregation 须为 sum 或 ratio_of_sums；仅比率声明分母列", ["args", "aggregation"])
    columns = {key: column_id(args.get(key), frame.columns, ["args", key]) for key in fields}
    declared = frame.attrs.get("column_types", {})
    for key in fields[1:]:
        col = columns[key]
        _types.require_number_format(frame[col], ["args", key])
        if not _explore.numeric_sample(frame[col], declared.get(col))[2]:
            raise Invalid(f"列 {col!r} 须为数值列", ["args", key])
    periods = {key: _periods._period(args.get(key), key) for key in ("period_a", "period_b")}
    _timestamps(frame[columns["date_column"]], _zone(args["timezone"]) if "timezone" in args else None)
    if "period_b_incomplete" in args and (
        not isinstance(args["period_b_incomplete"], str) or not args["period_b_incomplete"].strip()
    ):
        raise Invalid("须提供采样尚未结束的依据", ["args", "period_b_incomplete"])
    return {**args, **columns, **periods, "input": name}


def _finite(value):
    try:
        return value if isfinite(value) else None
    except OverflowError:
        return None


def _instants(stamps):
    return {stamp.astimezone(timezone.utc).isoformat() if stamp.utcoffset() is not None else stamp.isoformat()
            for stamp in stamps}


def _measure(values):
    finite, counts, _ = _explore.numeric_sample(values)
    return {**counts, "sum": _finite(sum(finite)) if finite else None}


def _window(bounds, stamps, table, args, incomplete):
    start, end = bounds
    positions = [pos for pos, stamp in enumerate(stamps) if stamp is not None and start <= stamp.date() <= end]
    observed = [stamps[pos] for pos in positions]
    days = {stamp.date() for stamp in observed}
    instants = _instants(observed)
    selected = table.iloc[positions]
    metric = _measure(selected[args["metric_column"]])
    value, denominator, reason = metric["sum"], None, None
    if value is None:
        reason = "分子没有可用合计" if "denominator_column" in args else "没有可用合计"
    if "denominator_column" in args:
        denominator = _measure(selected[args["denominator_column"]])
        total = denominator["sum"]
        if total is None or total == 0:
            gap = "分母没有可用合计" if total is None else "分母合计为零"
            reason = f"{reason}；{gap}" if reason else gap
        value = _finite(value / total) if reason is None else None
        if value is None and reason is None:
            reason = "比率超出有限范围"
    result = {"start": start.isoformat(), "end": end.isoformat(), "window_days": (end - start).days + 1,
              "rows": len(selected), "observed_days": len(days), "distinct_timestamps": len(instants),
              "duplicate_timestamp_rows": len(observed) - len(instants),
              "observed_start": min(days).isoformat() if days else None, "observed_end": max(days).isoformat() if days else None,
              "metric": metric, "denominator": denominator, "value": value, "value_unknown": reason,
              "collection_status": "incomplete" if incomplete else "unknown",
              "collection_note": f"后期采样未结束：{incomplete}" if incomplete else "采样完整性未知"}
    return result, positions


def compare(args, table, adopted):
    zone = _zone(args["timezone"]) if "timezone" in args else None
    dates = table[args["date_column"]]
    stamps = _timestamps(dates, zone)
    windows = [tuple(date.fromisoformat(args[key][bound]) for bound in ("start", "end")) for key in ("period_a", "period_b")]
    a, a_pos = _window(windows[0], stamps, table, args, None)
    b, b_pos = _window(windows[1], stamps, table, args, args.get("period_b_incomplete"))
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
    base = a["value"]
    diff = _finite(b["value"] - base) if base is not None and b["value"] is not None else None
    relative = _finite(diff / abs(base)) if diff is not None and base else None
    limits = []
    if diff is None:
        limits.append("任一期比较值未知或差值不可表示，相对变化也未知")
    elif relative is None:
        limits.append("基期为零或相对变化不可表示，相对变化未知")
    if overlap_days:
        limits.append("两期重复日期分别计入各期，窗口并集只计一次")
    metric = args["metric_column"]
    denominator = args.get("denominator_column")
    formula = f"SUM({metric})" + (f"/SUM({denominator})" if denominator else "")
    units = _transform.units_for(table, adopted)
    stats = {"period_a": a, "period_b": b, "coverage": coverage, "difference": diff, "relative_change": relative,
             "relative_denominator": abs(base) if base is not None else None,
             "formula": {"value": formula, "difference": "B−A", "relative_change": "(B−A)/abs(A)"},
             "unit": None if denominator else units.get(metric),
             "metric_unit": units.get(metric), "denominator_unit": units.get(denominator),
             "description_revision": adopted.get("description_revision"), "date_basis": basis, "limits": limits}
    rows = []
    for label, period in (("基期", a), ("对比期", b)):
        row = {"period": label, **{key: value for key, value in period.items() if key not in {"metric", "denominator"}},
               **{f"metric_{key}": value for key, value in period["metric"].items() if key != "rows_total"},
               "formula": formula}
        if denominator:
            row.update({f"denominator_{key}": value for key, value in period["denominator"].items() if key != "rows_total"})
        rows.append(row)
    effects = {"input_ref": adopted["ref"], "date_column": args["date_column"],
               "period_a_rows": _member_rows(a_pos, dates, stamps), "period_b_rows": _member_rows(b_pos, dates, stamps)}
    return pd.DataFrame(rows, dtype=object), stats, effects


def _member_rows(positions, raw, stamps):
    return [{"input_row": pos + 1,
             "timestamp": raw.iloc[pos] if isinstance(raw.iloc[pos], str) else raw.iloc[pos].isoformat(),
             "window_timestamp": stamps[pos].isoformat()} for pos in positions]
