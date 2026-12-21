"""Explicit preparation rules and observed membership. Never modify a source in place."""

from datetime import date
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import pandas as pd

from data_kratos.analysis import _transform, _types
from data_kratos.analysis._table_args import column_id, column_ids, single_table
from data_kratos.contracts.errors import Invalid

BOUNDS = {
    "column": {"type": "string", "required": True, "description": "待检数值列"},
    "lower": {"type": "number", "description": "含边界的最小正常值"},
    "upper": {"type": "number", "description": "含边界的最大正常值"},
    "action": {"enum": ["inspect", "flag", "clip", "drop"], "description": "默认仅检查。标记、截尾或删除须明确指定"},
    "flag_column": {"type": "string", "description": "新增标记列名称，仅 flag"},
}
RECORDS = {
    "keys": {"type": "array", "items": {"type": "string"}, "description": "只检查明确的业务键，另核完全重复"},
    "event_column": {"type": "string", "description": "事件发生日期或时间"},
    "reported_column": {"type": "string", "description": "补录、提取或统计时间列，须结合实际含义解释"},
    "start": {"type": "string", "description": "含首尾的应观察起日 YYYY-MM-DD，与 end 同给"},
    "end": {"type": "string", "description": "应观察末日 YYYY-MM-DD"},
    "cutoff": {"type": "string", "description": "明确给出的观察截止日 YYYY-MM-DD，不从末行猜测"},
    "timezone": {"type": "string", "description": "明确的 IANA 时区。无偏移的时间按表内本地日读取"},
}


def validate_bounds(args, frames):
    name, frame = single_table(args, frames, set(BOUNDS))
    column_id(args.get("column"), frame.columns, ["args", "column"])
    if not {"lower", "upper"}.intersection(args) or any(
        not _types.finite_number(args[k]) for k in ("lower", "upper") if k in args
    ):
        raise Invalid("明确指定至少一个有限界值", ["args"])
    if "lower" in args and "upper" in args and args["lower"] > args["upper"]:
        raise Invalid("下界不能超过上界", ["args", "lower"])
    action = args.get("action", "inspect")
    if action not in BOUNDS["action"]["enum"]:
        raise Invalid("异常处理须指定 inspect、flag、clip 或 drop", ["args", "action"])
    if action == "flag":
        label = args.get("flag_column", "outlier")
        if not isinstance(label, str) or not label.strip() or label in frame.columns:
            raise Invalid("标记列须为不重名的非空列", ["args", "flag_column"])
        args = {**args, "flag_column": label}
    elif "flag_column" in args:
        raise Invalid("仅 flag 接受标记列", ["args", "flag_column"])
    return {**args, "input": name, "action": action}


def bounds(args, frame, adopted):
    col, action = args["column"], args["action"]
    _types.require_number_format(frame[col], ["args", "column"])
    low, high = args.get("lower"), args.get("upper")
    raw = _types.normalized_values(frame[col])
    prior, after, hits, unknown, flags, kept = [], [], [], [], [], []
    values = raw.copy()
    for i, original in enumerate(raw, 1):
        n = _types.number(original)
        if n is _types.INVALID:
            unknown.append(i)
            flags.append(None)
        else:
            prior.append(n)
            small = low is not None and n < low
            large = high is not None and n > high
            flags.append(small or large)
            if small or large:
                hits.append(i)
                if action == "drop":
                    continue
                if action == "clip":
                    n = values[i - 1] = low if small else high
            after.append(n)
        kept.append(i)
    units = _transform.units_for(frame, adopted)
    limits = ["仅按指定边界判断，等于界值保留。越界不代表违规。"]
    if unknown:
        limits.append("缺失或非数值无法判断，保留原行，合计仅含已知值。")
    stats = {"column": col, "unit": units.get(col), "action": action, "lower": low, "upper": high,
             "input_rows": len(frame), "output_rows": len(kept), "matched": len(hits), "matched_examples": hits[:10],
             "changed_rows": len(hits) if action in ("clip", "drop") else 0,
             "unknown": len(unknown), "input_valid": len(prior), "output_valid": len(after),
             "before_sum": _types.numeric_total(prior), "after_sum": _types.numeric_total(after), "limits": limits}
    effects = {"matched_input_rows": hits, "unknown_input_rows": unknown, "output_input_rows": kept}
    if action == "inspect":
        return None, stats, effects
    result = frame.iloc[[i - 1 for i in kept]].copy()
    if action == "clip":
        result[col] = pd.array(values, dtype=object)
    if action == "flag":
        result[args["flag_column"]] = pd.array(flags, dtype=object)
        stats["flag_column"] = args["flag_column"]
    result.attrs["column_units"] = units
    return result, stats, effects


def validate_records(args, frames):
    name, frame = single_table(args, frames, set(RECORDS))
    if "keys" in args:
        column_ids(args["keys"], frame.columns, ["args", "keys"])
    for key in ("event_column", "reported_column"):
        if key in args:
            column_id(args[key], frame.columns, ["args", key])
    if "event_column" not in args and set(args) - {"keys", "input"}:
        raise Invalid("检查时间须指定事件列", ["args", "event_column"])
    if "reported_column" in args and args["reported_column"] == args["event_column"]:
        raise Invalid("登记时间和事件时间须为不同列", ["args", "reported_column"])
    for key in ("cutoff", "start", "end"):
        if key in args:
            try:
                if date.fromisoformat(args[key]).isoformat() != args[key]:
                    raise ValueError
            except (ValueError, TypeError):
                raise Invalid("日期须为 YYYY-MM-DD", ["args", key]) from None
    if ("start" in args) != ("end" in args) or args.get("start", "") > args.get("end", ""):
        raise Invalid("须同时指定有序起止日", ["args"])
    if "timezone" in args:
        try:
            ZoneInfo(args["timezone"])
        except (ZoneInfoNotFoundError, ValueError, TypeError):
            raise Invalid("时区须为可用的 IANA 名称", ["args", "timezone"]) from None
    return {**args, "input": name}


def _days(series, zone):
    for value in _types.normalized_values(series):
        stamp = _types.calendar_timestamp(value)
        if stamp is not None and zone and stamp.tzinfo is not None:
            stamp = stamp.astimezone(zone)
        yield stamp.date() if stamp is not None else None


def _coverage(args, frame, effects, limits):
    event, reported = args["event_column"], args.get("reported_column")
    zone = ZoneInfo(args["timezone"]) if "timezone" in args else None
    cutoff = date.fromisoformat(args["cutoff"]) if "cutoff" in args else None
    periods = list(_days(frame[event], zone))
    logs = list(_days(frame[reported], zone)) if reported else [None] * len(frame)
    days = sorted({day for day in periods if day})
    start = date.fromisoformat(args["start"]) if "start" in args else (days[0] if days else None)
    end = date.fromisoformat(args["end"]) if "end" in args else (days[-1] if days else None)
    covered = [d for d in days if start <= d <= end]
    gaps = []
    if start:
        cursor = start.toordinal()
        for point in [d.toordinal() for d in covered] + [end.toordinal() + 1]:
            if cursor < point:
                gaps.append([date.fromordinal(cursor).isoformat(), date.fromordinal(point - 1).isoformat()])
            cursor = point + 1
    counts = {"invalid_event": [], "outside_window": [], "after_cutoff": [],
              "invalid_reported": [], "late": [], "early": [], "reported_after_cutoff": []}
    lags, followups = [], []
    for i, (day, log) in enumerate(zip(periods, logs, strict=True), 1):
        if not day:
            counts["invalid_event"].append(i)
        elif not start <= day <= end:
            counts["outside_window"].append(i)
        if cutoff and day and day > cutoff:
            counts["after_cutoff"].append(i)
        if reported and not log:
            counts["invalid_reported"].append(i)
        if cutoff and log and log > cutoff:
            counts["reported_after_cutoff"].append(i)
        lag = (log - day).days if log and day else None
        if lag:
            counts["late" if lag > 0 else "early"].append(i)
        lags.append(lag)
        followups.append((cutoff - day).days if cutoff and day and day <= cutoff else None)
    effects.update(input_rows_by_status=counts, lag_days=lags, days_to_cutoff=followups, missing_ranges=gaps)
    limits.append("按事件自然日查覆盖，空档只说明没有观测。跨日登记可能是补录或提取延迟，不能当作登记日新增。")
    unknown = set()
    if not reported:
        unknown.update(("late", "early", "invalid_reported", "reported_after_cutoff"))
        limits.append("未指定登记时间，补录和延迟未知。")
    if not cutoff:
        unknown.update(("after_cutoff", "reported_after_cutoff"))
        limits.append("未提供观察截止，不能判定随访成熟度。")
    if not zone:
        limits.append("按各时间戳写出的日期读取，未统一时区。")
    available = [n for n in followups if n is not None]
    if cutoff:
        limits.append("距截止天数按截止日减事件日，不含事件当天。它是可观察上限，不证明期间已完整采集。")
    span = (end - start).days + 1 if start else 0
    return {"event_column": event, "reported_column": reported, "timezone": args.get("timezone"),
            "cutoff": args.get("cutoff"), "expected_window": "start" in args,
            "start": start.isoformat() if start else None, "end": end.isoformat() if end else None,
            "calendar_days": span, "observed_days": len(covered), "missing_days": span - len(covered),
            "first_missing_ranges": gaps[:10], "max_delay_days": max((x for x in lags if x is not None and x >= 0), default=None),
            "followup": {"available_rows": len(available), "min_days": min(available, default=None),
                         "max_days": max(available, default=None)} if cutoff else None,
            "lag_examples": [{"input_row": i, "lag_days": lag, "days_to_cutoff": followups[i-1]}
                             for i, lag in enumerate(lags[:10], 1)],
            **{key: None if key in unknown else len(rows) for key, rows in counts.items()}}


def records(args, frame, adopted):
    distinct, duplicates = _transform._distinct_rows(frame.reset_index(drop=True))
    limits = ["整行重复与业务键重复分开统计，重复数为每组首条以外的行数，未删除记录。"]
    stats = {"input_rows": len(frame), "exact_duplicates": len(duplicates), "duplicate_examples": duplicates[:5], "limits": limits}
    stats.update(distinct_rows=len(distinct), exact_groups=len({d["kept_input_row"] for d in duplicates}))
    effects = {"duplicates": duplicates}
    if "keys" in args:
        keys = args["keys"]
        first, again, missing = {}, [], []
        for i, values in enumerate(zip(*(_types.normalized_values(frame[k]) for k in keys), strict=True), 1):
            if any(v is None or (isinstance(v, str) and not v.strip()) for v in values):
                missing.append(i)
                continue
            key = tuple(map(_types.scalar_key, values))
            if key in first:
                again.append({"input_row": i, "first_input_row": first[key]})
            else:
                first[key] = i
        effects.update(duplicate_keys=again, missing_keys=missing)
        stats.update(keys=keys, key_examples=again[:5], duplicate_keys=len(again), missing_keys=len(missing))
    if "event_column" in args:
        stats["coverage"] = _coverage(args, frame, effects, limits)
    return None, stats, effects

LAYOUT = {
    "header_rows": {"type": "array", "items": {"type": "integer"},
                    "description": "从导入表中选择连续表头，0 表示导入列名，1 表示第一条数据。默认 [0]。"},
    "fill_upper": {"type": "boolean", "description": "仅明确上层合并表头时横向填充，默认关闭"},
    "exclude_rows": {"type": "array", "items": {"type": "integer"},
                     "description": "明确排除的标题、脚注或合计行号，1 表示导入后第一条数据。表头前的行也须明列。"},
}


def validate_layout(args, frames):
    name, frame = single_table(args, frames, set(LAYOUT))
    header = args.get("header_rows", [0])
    excluded = args.get("exclude_rows", [])
    for key, rows, minimum in (("header_rows", header, 0), ("exclude_rows", excluded, 1)):
        if (not isinstance(rows, list) or any(type(i) is not int or not minimum <= i <= len(frame) for i in rows)
                or len(set(rows)) != len(rows)):
            raise Invalid("行号须为不重复的有效整数，导入后第一条数据为 1", ["args", key])
    if not header or header != list(range(header[0], header[-1] + 1)):
        raise Invalid("表头行须连续且升序", ["args", "header_rows"])
    if set(header).intersection(excluded) or set(range(1, header[0])).difference(excluded):
        raise Invalid("须明列跳过的标题，不能排除已选表头", ["args", "exclude_rows"])
    fill = args.get("fill_upper", False)
    if not isinstance(fill, bool) or (fill and len(header) < 2):
        raise Invalid("仅多层表头可填充上层空格", ["args", "fill_upper"])
    return dict(input=name, header_rows=header, exclude_rows=sorted(excluded), fill_upper=fill)


def layout(args, frame, adopted):
    header, excluded = args["header_rows"], args["exclude_rows"]
    labels = [[] for _ in frame.columns]
    original = adopted.get("original_header") if len(header) > 1 else None
    for i in header:
        last = ""
        row = (original or list(frame.columns)) if i == 0 else frame.iloc[i - 1].tolist()
        for j, value in enumerate(row):
            if isinstance(value, (list, dict)):
                raise Invalid("表头须为单值", ["args", "header_rows"])
            text = "" if pd.isna(value) else str(value).strip()
            if i == 0 and not original and re.fullmatch(r"column_\d+|Unnamed: \d+", text) and len(header) > 1:
                raise Invalid("导入列名可能是自动补位，请核实原表头或另选完整的表头", ["args", "header_rows"])
            if not text and args["fill_upper"] and i != header[-1]:
                text = last
            if text:
                labels[j].append(text)
                last = text
    names = [" / ".join(parts) for parts in labels]
    if not all(names) or len(set(names)) != len(names):
        raise Invalid("新表头含空列名或重名，请补全后再用", ["args", "header_rows"])
    removed = set(header + excluded)
    kept = [i for i in range(1, len(frame) + 1) if i not in removed]
    table = frame.iloc[[i - 1 for i in kept]].copy().reset_index(drop=True)
    table.columns = names
    known = _transform.units_for(frame, adopted)
    table.attrs.clear()
    units = {}
    for old, new in zip(frame.columns, names, strict=True):
        match = re.search(r"[（(](元|万元|分|件|人|笔|次|天|CNY|USD)[）)]$", new)
        if match and known.get(old, match[1]) != match[1]:
            raise Invalid("表头单位与已确认说明冲突", ["args", "header_rows"])
        if old in known or match:
            units[new] = known[old] if old in known else match[1]
    table.attrs["column_units"] = units
    stats = dict(input_rows=len(frame), output_rows=len(kept), header_rows=header, excluded_rows=len(excluded),
                 excluded_examples=excluded[:12], columns=names, column_units=units, fill_upper=args["fill_upper"],
                 limits=["行号从导入后第1条数据起，0 指原列名。只整理表头并排除明确指定的行，不换算、不补值。"])
    return table, stats, {"excluded_input_rows": excluded, "output_input_rows": kept,
                          "original_columns": list(frame.columns)}
