"""单个已绑定表的自然日 SUM 比较。"""

from datetime import date, datetime
from math import isfinite

import pandas as pd

from data_kratos.analysis import _types
from data_kratos.contracts.errors import Invalid

ID = "compare.periods@1"
PARAMS = {
    "input": {"type": "string", "required": True, "description": "本次唯一输入的别名"},
    "date_column": {"type": "string", "required": True, "description": "ISO 日期或时间戳列"},
    "metric_column": {"type": "string", "required": True, "description": "可加数值指标列"},
    "period_a": {"type": "object", "required": True, "description": "基期闭区间，start 和 end 为 YYYY-MM-DD"},
    "period_b": {"type": "object", "required": True, "description": "对比期闭区间，start 和 end 为 YYYY-MM-DD"},
    "aggregation": {"type": "string", "required": True, "enum": ["sum"], "description": "对有限有效值求和"},
}
EXAMPLE = {"input": "orders", "date_column": "order_date", "metric_column": "amount",
           "period_a": {"start": "2026-01-05", "end": "2026-01-06"},
           "period_b": {"start": "2026-01-07", "end": "2026-01-08"}, "aggregation": "sum"}


def _day(text):
    return date.fromisoformat(text).isoformat()


def _period(value, key):
    if not isinstance(value, dict) or set(value) != {"start", "end"}:
        raise Invalid("时期须给出 start 和 end", ["args", key])
    try:
        start, end = _day(value["start"]), _day(value["end"])
    except (TypeError, ValueError):
        raise Invalid("起止日须为 YYYY-MM-DD", ["args", key]) from None
    if start != value["start"] or end != value["end"] or start > end:
        raise Invalid("起止日须为 YYYY-MM-DD 且开始日不晚于结束日", ["args", key])
    return {"start": start, "end": end}


def validate(params, frames):
    unknown = sorted(set(params) - PARAMS.keys())
    if unknown:
        raise Invalid(f"未知的参数：{', '.join(unknown)}", ["args", unknown[0]])
    name = params.get("input")
    if not isinstance(name, str) or name not in frames:
        raise Invalid("input 须为本次 inputs 中的别名", ["args", "input"])
    if len(frames) != 1:
        raise Invalid("两期比较使用一个输入表", ["inputs"])
    table = frames[name]
    for key in ("date_column", "metric_column"):
        column = params.get(key)
        if not isinstance(column, str) or column not in table.columns:
            raise Invalid(f"列不存在：{column!r}", ["args", key])
        if table[column].map(lambda value: isinstance(value, (dict, list))).any():
            raise Invalid(f"列 {column!r} 含结构值，请先显式取字段或转换", ["args", key])
    metric = table[params["metric_column"]]
    _types.require_number_format(metric, ["args", "metric_column"])
    if metric.notna().any() and not pd.to_numeric(metric, errors="coerce").notna().any():
        raise Invalid("指标列须为数值列", ["args", "metric_column"])
    if params.get("aggregation") != "sum":
        raise Invalid("aggregation 须为 sum", ["args", "aggregation"])
    return {**params, "period_a": _period(params.get("period_a"), "period_a"),
            "period_b": _period(params.get("period_b"), "period_b")}


def _timestamp(value):
    if pd.isna(value):
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime.combine(value, datetime.min.time())
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.strip())
        except ValueError:
            return None
    return None


def _finite(value):
    return value if isfinite(value) else None


def _summarize_window(window, stamps, metrics):
    selected = [stamp for stamp, inside in zip(stamps, window, strict=True) if inside]
    days = {stamp.date() for stamp in selected}
    instants = {stamp.isoformat() for stamp in selected}
    numeric = pd.to_numeric(metrics, errors="coerce")
    finite = numeric[numeric.map(isfinite, na_action="ignore").fillna(False)]
    return {"rows": len(metrics), "valid": len(finite), "missing": int(metrics.isna().sum()),
            "non_numeric": int((metrics.notna() & numeric.isna()).sum()),
            "nonfinite_excluded": int(numeric.notna().sum()) - len(finite),
            "zeros": int((finite == 0).sum()), "observed_days": len(days),
            "distinct_timestamps": len(instants), "duplicate_timestamp_rows": len(selected) - len(instants),
            "observed_start": min(days).isoformat() if days else None,
            "observed_end": max(days).isoformat() if days else None,
            "sum": _finite(sum(finite.tolist())) if len(finite) else None}


def compare(params, table, adopted):
    dates = table[params["date_column"]]
    stamps = [_timestamp(value) for value in dates]
    days = [stamp.date() if stamp is not None else None for stamp in stamps]
    results, masks, bounds = [], [], []
    for key in ("period_a", "period_b"):
        period = params[key]
        start, end = date.fromisoformat(period["start"]), date.fromisoformat(period["end"])
        window = [day is not None and start <= day <= end for day in days]
        sample = _summarize_window(window, stamps, table.loc[window, params["metric_column"]])
        results.append({**period, "window_days": (end - start).days + 1, **sample})
        masks.append(window)
        bounds.append((start, end))

    a, b = results
    overlap_days = max(0, (min(end for _, end in bounds) - max(start for start, _ in bounds)).days + 1)
    coverage = {"window_union_days": a["window_days"] + b["window_days"] - overlap_days,
                "window_span_days": (max(end for _, end in bounds) - min(start for start, _ in bounds)).days + 1,
                "overlap_days": overlap_days,
                "overlap_rows": sum(in_a and in_b for in_a, in_b in zip(*masks, strict=True)),
                "outside_rows": sum(day is not None and not (in_a or in_b)
                                    for day, in_a, in_b in zip(days, *masks, strict=True)),
                "missing_date": int(dates.isna().sum()),
                "invalid_date": sum(day is None for day in days) - int(dates.isna().sum())}
    diff = _finite(b["sum"] - a["sum"]) if a["sum"] is not None and b["sum"] is not None else None
    relative = _finite(diff / abs(a["sum"])) if diff is not None and a["sum"] else None
    description = adopted.get("description") or {}
    unit = (description.get("columns") or {}).get(params["metric_column"], {}).get("unit") or None
    limits = []
    if diff is None:
        limits.append("任一期无可用合计或差值不可表示，差和相对变化未知")
    elif relative is None:
        limits.append("基期为零或相对变化不可表示，相对变化未知")
    if overlap_days:
        limits.append("两期有重叠，各期分别计算，窗口并集重复日期只计一次")
    return {"period_a": a, "period_b": b, "coverage": coverage, "difference": diff,
            "relative_change": relative, "relative_denominator": abs(a["sum"]) if a["sum"] is not None else None,
            "formula": {"difference": "B−A", "relative_change": "(B−A)/abs(A)"}, "unit": unit,
            "description_revision": adopted.get("description_revision"),
            "date_basis": "按时间戳所写的自然日，不推断采集完整性", "limits": limits}
