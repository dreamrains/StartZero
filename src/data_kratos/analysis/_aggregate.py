"""单表的类型化分组和基础聚合。"""

from __future__ import annotations

from collections import Counter, defaultdict
from calendar import monthrange
from datetime import date, timedelta, timezone
from decimal import Decimal, localcontext
from fractions import Fraction
import math
import statistics
from numbers import Real

import pandas as pd

from data_kratos.analysis import _period_detail, _transform, _types
from data_kratos.analysis._table_args import column_id, column_ids, single_table
from data_kratos.contracts.errors import Invalid

NUMERIC = ("SUM", "SUM_PER_ROW", "MEAN", "MIN", "MAX")
OPERATIONS = ("SIZE", "COUNT", "COUNT_EQ", "NUNIQUE", "RATIO_OF_SUMS", "PEARSON", *NUMERIC)
WINDOW_COLUMNS = ["window_end", "calendar_days", "observed_days", "rows_in_window"]


def validate(args, frames):
    input_name, frame = single_table(args, frames, {"group_by", "aggregations", "order_by", "limit", "chart", "calendar", "share", "pair_date"})
    # The time column already selects a grouping dimension. Do not require
    # authors to repeat it in group_by, or silently replace another dimension.
    requested = args.get("group_by", [] if "calendar" in args else None)
    keys = [] if requested == [] else column_ids(requested, frame, ["args", "group_by"])
    if isinstance(window := args.get("calendar"), dict):
        axis = column_id(window.get("column"), frame, ["args", "calendar", "column"])
        if axis not in keys:
            keys = [axis, *keys]
    specs = args.get("aggregations")
    if not isinstance(specs, list) or not specs:
        raise Invalid("须声明至少一个聚合", ["args", "aggregations"])
    # SIZE counts rows. A null optional argument is not a second counting rule.
    specs = [{k: v for k, v in spec.items() if k != "column"}
             if isinstance(spec, dict) and spec.get("op") == "SIZE" and spec.get("column") is None else spec
             for spec in specs]
    for column in keys:
        _scalar_column(frame[column], ["args", "group_by", column])
    names = set(keys)
    if "calendar" in args:
        window = args["calendar"]
        if (not isinstance(window, dict) or set(window) - {"column", "period", "last_days", "coverage"}
                or window.get("coverage", "all") not in ("all", "complete")
                or window.get("column") not in keys or window.get("period") not in ("day", "week", "month")
                or names.intersection(WINDOW_COLUMNS)):
            raise Invalid("calendar 需分组键 column 和 period (day/week/month)，避免与窗口列重名", ["args", "calendar"])
        days = window.get("last_days", 1)
        if type(days) is not int or not 1 <= days <= {"day": 1, "week": 7, "month": 31}[window["period"]]:
            raise Invalid("last_days 须为周期内的正整数天数", ["args", "calendar", "last_days"])
        names.update(WINDOW_COLUMNS)
    renamed = {}
    checked_extrema = set()
    for index, spec in enumerate(specs):
        path = ["args", "aggregations", index]
        if not isinstance(spec, dict) or spec.get("op") not in OPERATIONS:
            raise Invalid("须声明受支持的聚合操作", path)
        op = spec["op"]
        # A derived coefficient or a self-ratio cannot take a conflicting
        # business name as its primary definition. Bind charts to the actual columns.
        canonical = op == "PEARSON" or (op == "RATIO_OF_SUMS" and spec.get("column") == spec.get("denominator"))
        if "name" not in spec or canonical:
            operands = ", ".join(str(spec[k]) for k in ("column", "denominator", "other", "value") if k in spec)
            name = f"{op}({operands})"
            if "divisor" in spec:
                name += f" / {spec['divisor']}"
            if canonical and isinstance(spec.get("name"), str) and spec["name"] != name:
                if spec["name"] in names or spec["name"] in renamed:
                    raise Invalid("聚合输出列 ID 须唯一", path + ["name"])
                renamed[spec["name"]] = name
            specs[index] = spec = {**spec, "name": name}
        output = spec["name"]
        if not isinstance(output, str) or not output.strip() or output in names or output in renamed:
            raise Invalid("聚合输出列 ID 须非空且唯一", path + ["name"])
        names.add(output)
        expected = {"name", "op"} if op == "SIZE" else {"name", "op", "column"}
        if op == "SUM" and "divisor" in spec:
            expected.add("divisor")
            if not _types.finite_number(spec["divisor"]) or spec["divisor"] <= 0:
                raise Invalid("合计换算除数须为有限正数", path + ["divisor"])
        if op in ("RATIO_OF_SUMS", "PEARSON"):
            other = "other" if op == "PEARSON" else "denominator"
            expected.add(other)
            if op == "RATIO_OF_SUMS" and (not isinstance(spec.get(other), str) or spec[other] not in frame):
                raise Invalid("denominator 须为输入表数值列名，不能嵌套聚合或用本步别名。"
                              "求有效行均值用 MEAN，合计除以全部行数用 SUM_PER_ROW，可另列 SUM 和 SIZE 核对。",
                              path + [other])
            column_id(spec.get(other), frame, path + [other])
        if op == "RATIO_OF_SUMS" and "ratio_scope" in spec:
            expected.add("ratio_scope")
            if spec["ratio_scope"] not in _types.RATIO_SCOPES:
                raise Invalid("ratio_scope 须为 full、paired 或 columns", path + ["ratio_scope"])
        if op == "COUNT_EQ":
            expected.add("value")
            if _types.scalar_kind(spec.get("value")) not in ("text", "numeric", "bool"):
                raise Invalid("条件计数须给有限数、文本或布尔比较值", path + ["value"])
        if set(spec) != expected:
            raise Invalid("SIZE 数行；其余聚合须指定目标列", path)
        if op != "SIZE":
            target = column_id(spec["column"], frame, path + ["column"])
            if op in ("MIN", "MAX") and target not in checked_extrema:
                # Date values cannot produce a numeric extremum. Report the
                # mismatch before registering a misleading pair of blank cells.
                checked_extrema.add(target)
                values = _types.normalized_values(frame[target])
                if (not any(_types.finite_number(v) for v in values)
                        and any(isinstance(v, (str, date)) and _instant(v) is not None for v in values)):
                    raise Invalid(f"{target} 含日期且无有限数值，{op} 仅计算数值极值。"
                                  "取实有首末日用 resample.calendar@1 的 first、last，"
                                  "另核缺失及无效日期。其余数值合计单独保留。", path + ["column"])
            if op in ("COUNT_EQ", "NUNIQUE"):
                _scalar_column(frame[target], path + ["column"], allow_nonfinite=True)
    params = {"input": input_name, "group_by": keys, "aggregations": specs}
    if "pair_date" in args:
        if keys or not any(s["op"] == "PEARSON" for s in specs):
            raise Invalid("pair_date 只标注整表 PEARSON 的配对日期，不分组", ["args", "pair_date"])
        params["pair_date"] = column_id(args["pair_date"], frame, ["args", "pair_date"])
    if "calendar" in args:
        params["calendar"] = window
    if "share" in args:
        share = args["share"]
        additive = [s["name"] for s in specs if s["op"] in ("SIZE", "COUNT", "COUNT_EQ", "SUM")]
        if (not isinstance(share, dict) or set(share) != {"measure", "within"}
                or share["measure"] not in additive or names.intersection(("share", "share_base", "rank"))):
            raise Invalid("share 指定可加聚合输出 measure 与分区键 within，保留 share、share_base、rank 列名", ["args", "share"])
        if share["within"] != []:
            column_ids(share["within"], keys, ["args", "share", "within"])
        names.update(("share", "share_base", "rank"))
        params["share"] = share
    if "chart" in args:
        chart = args["chart"]
        if renamed and isinstance(chart, dict) and isinstance(chart.get("y"), str):
            chart = {**chart, "y": renamed.get(chart["y"], chart["y"])}
        if (not isinstance(chart, dict) or not (
                (len(keys) == 1 and set(chart) == {"kind", "x", "y"}
                 and chart["kind"] in ("line", "bar") and chart["x"] == keys[0]) or
                (len(keys) == 2 and set(chart) == {"kind", "x", "y", "group"}
                 and chart["kind"] == "bar" and (chart["x"], chart["group"]) in (tuple(keys), tuple(reversed(keys)))))
                or chart["y"] not in [m["name"] for m in specs]):
            raise Invalid("单键图用 line/bar，双键构成图用 bar 和 group，y 选聚合输出列", ["args", "chart"])
        params["chart"] = dict(chart)
    if "order_by" in args:
        rules = args["order_by"]
        if renamed and isinstance(rules, list):
            rules = [{**r, "column": renamed.get(r["column"], r["column"])}
                     if isinstance(r, dict) and isinstance(r.get("column"), str) else r for r in rules]
        params["order_by"] = _transform.order_rules(rules, names, ["args", "order_by"])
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


def _metric(spec, values):
    op = spec["op"]
    observed = [value for value in values if value is not None]
    missing = len(values) - len(observed)
    if op == "COUNT_EQ":
        match = _identity(spec["value"])
        return sum(_identity(value) == match for value in observed), {
            "valid": len(observed), "missing": missing, "excluded": 0}
    if op == "COUNT":
        return len(observed), {"valid": len(observed), "missing": missing, "excluded": 0}
    if op == "NUNIQUE":
        unique = {_identity(value) for value in observed}
        return len(unique), {"valid": len(observed), "missing": missing, "excluded": 0}
    numeric = [value for value in observed if _types.finite_number(value)]
    counts = {"valid": len(numeric), "missing": missing, "excluded": len(observed) - len(numeric)}
    if op == "SUM_PER_ROW":
        counts.update(denominator=len(values), numerator=_types.numeric_total(numeric),
                      formula=f"SUM({spec['column']}) / SIZE()")
    if not numeric:
        return None, {**counts, "reason": "组内没有有限数值"}
    try:
        if op == "SUM":
            value = _types.numeric_total(numeric, spec.get("divisor", 1))
        elif op == "SUM_PER_ROW":
            value = _types.numeric_total(numeric, len(values))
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


def _calendar_bounds(day, window):
    start = end = day
    if window["period"] == "week":
        start = day - timedelta(days=day.weekday())
        end = start + timedelta(days=6)
    elif window["period"] == "month":
        start = day.replace(day=1)
        end = day.replace(day=monthrange(day.year, day.month)[1])
    if "last_days" in window:
        start = max(start, end - timedelta(days=window["last_days"] - 1))
    return start, end


def _pearson(pairs):
    """One set of exact centered values for direction, correlation and collinearity."""
    n = len(pairs)

    def center(index):
        # Common units keep equality exact even with a recurring mean.
        ratios = []
        scale = 1
        for pair in pairs:
            v = pair[index]
            a, b = (v, 1) if isinstance(v, int) else Decimal(str(v)).as_integer_ratio()
            scale = math.lcm(scale, b)
            ratios.append((a, b))
        units = [a * (scale // b) for a, b in ratios]
        total = sum(units)
        return Fraction(total, scale * n), [n * x - total for x in units], scale * n

    x_mean, xs, x_scale = center(0)
    y_mean, ys, y_scale = center(1)
    positive = negative = total = xx = yy = 0
    for x, y in zip(xs, ys, strict=True):
        xx += x * x
        yy += y * y
        product = x * y
        positive += product > 0
        negative += product < 0
        total += product
    if not xx or not yy:
        return None, {"reason": "至少一列为常量"}
    basis = {"centered_products": {
        "means": [str(x_mean), str(y_mean)], "positive": positive, "negative": negative,
        "zero": n - positive - negative, "sum": str(Fraction(total, x_scale * y_scale))}}
    # Per-column scales cancel. Only round after centering, even for large offsets.
    with localcontext() as ctx:
        ctx.prec = 40
        value = float(Decimal(total) / Decimal(xx * yy).sqrt())
    if math.isclose(abs(value), 1, rel_tol=1e-14):
        basis["exact_linear"] = total * total == xx * yy
        if basis["exact_linear"]:
            slope = Fraction(total * x_scale, xx * y_scale)
            basis["observed_line"] = {"slope": str(slope), "intercept": str(y_mean - slope * x_mean)}
    return value, basis


def _paired(spec, columns, positions):
    other = "other" if spec["op"] == "PEARSON" else "denominator"
    pairs = [(columns[spec["column"]][i], columns[spec[other]][i]) for i in positions]
    valid = [(a, b) for a, b in pairs if _types.finite_number(a) and _types.finite_number(b)]
    missing = sum(a is None or b is None for a, b in pairs)
    counts = {"valid": len(valid), "missing": missing, "excluded": len(pairs) - len(valid) - missing}
    if len(valid) != len(pairs) and spec.get("ratio_scope") != "columns":
        counts["excluded_input_rows"] = [i + 1 for i, (a, b) in zip(positions, pairs)
                                         if not (_types.finite_number(a) and _types.finite_number(b))]
    if spec["op"] == "PEARSON":
        if len(valid) < 2:
            return None, {**counts, "reason": "有效数值对不足"}
        value, basis = _pearson(valid)
        return value, {**counts, **basis}
    numeric_pairs = [(a if _types.finite_number(a) else None, b if _types.finite_number(b) else None)
                     for a, b in pairs]
    value, coverage = _types.ratio_of_sums(numeric_pairs, spec.get("ratio_scope", "full"))
    if coverage["ratio_scope"] == "columns" and len(valid) != len(pairs):
        # A row missing one operand can still contribute to the other column.
        for j, field in enumerate(("numerator", "denominator")):
            counts[field + "_excluded_input_rows"] = [i + 1 for i, pair in zip(positions, numeric_pairs)
                                                      if pair[j] is None]
    if value is None:
        counts["reason"] = ("部分行缺少有限操作数，全范围比率未知"
                            if coverage["ratio_scope"] == "full" and len(valid) < len(pairs)
                            else "无有效数值、分母为零或结果溢出")
    return value, {**counts, **coverage}


def _pair_scope(args, frame, adopted, measures):
    """Describe the input rows actually paired. Labels never establish a time grain."""
    table = adopted.get("table") or {}
    parent = table.get("row_basis") or table.get("metric_basis", {})
    calendar = parent.get("calendar")
    scope = {"grain": "row"}
    if parent.get("group_by"):
        scope.update(grain="group", group_by=parent["group_by"])
        columns = {s[k] for s in args["aggregations"] if s["op"] == "PEARSON" for k in ("column", "other")}
        scope["definitions"] = [s for s in parent.get("measures", []) if s["name"] in columns]
        scope["coverage"] = parent.get("coverage", {})
        if counts := {k: v for k, v in parent.get("constant_valid_counts", {}).items() if k in columns}:
            scope["constant_valid_counts"] = counts
        if parent.get("origin"):
            scope.update(origin=parent["origin"], subset=parent["subset"])
        if calendar:
            scope["calendar"] = calendar
            if parent["group_by"] == [calendar["column"]]:
                scope["grain"] = calendar["period"]
    axis = calendar["column"] if calendar else args.get("pair_date")
    if calendar and args.get("pair_date", axis) != axis:
        raise Invalid("请使用上游日历分组键，不能用窗口末日替代", ["args", "pair_date"])
    if axis:
        stamps = _period_detail._timestamps(_types.normalized_values(frame[axis]), None)
        dates = [d.date().isoformat() if d is not None else None for d in stamps]
        scope["date_column"] = axis
        for spec in args["aggregations"]:
            if spec["op"] != "PEARSON":
                continue
            counts = measures[spec["name"]]
            excluded = set(counts.get("excluded_input_rows", ()))
            distinct = {day for i, day in enumerate(dates, 1) if day and i not in excluded}
            missing = sum(not day and i not in excluded for i, day in enumerate(dates, 1))
            counts["pair_dates"] = {"distinct": len(distinct), "undated": missing,
                                    "range": [min(distinct), max(distinct)] if distinct else []}
    return scope


def _shares(result, groups, share):
    measure = share["measure"]
    partitions = defaultdict(list)
    for i, group in enumerate(groups):
        key = tuple((group["key_types"][k], group["key"][k]) for k in share["within"])
        partitions[key].append(i)
    evidence = []
    values = result[measure].tolist()
    totals, shares, ranks = [[None]*len(result) for _ in range(3)]
    for positions in partitions.values():
        observed = [values[i] for i in positions if values[i] is not None]
        # Rank and divide on all groups before ordering/truncation. An incomplete
        # sum may be shown as a subtotal, but cannot prove the full denominator.
        complete = all(groups[i]["aggregations"][measure].get("value_scope") not in ("unknown", "known_subtotal")
                       for i in positions)
        total = _types.numeric_total(observed) if complete else None
        rank = {}
        for n, value in enumerate(sorted(observed, reverse=True), 1):
            rank.setdefault(value, n)
        for i in positions:
            totals[i] = total
            if total and values[i] is not None:
                ratio = values[i] / total
                shares[i] = ratio if _types.finite_number(ratio) else None
            ranks[i] = rank.get(values[i]) if complete else None
        evidence.append({"input_rows": [r for i in positions for r in groups[i]["input_rows"]],
                         "denominator": total, "groups": len(positions), "complete": complete})
    for key, data in zip(("share_base", "share", "rank"), (totals, shares, ranks)):
        result[key] = pd.Series(data, dtype=object)
    return evidence


def aggregate(args, frame, adopted):
    keys, specs = args["group_by"], args["aggregations"]
    wanted = set(keys) | {s[k] for s in specs for k in ("column", "denominator", "other") if k in s}
    columns = {col: _types.normalized_values(frame[col]) for col in wanted}
    window = args.get("calendar")
    if window:
        axis = window["column"]
        stamps = _period_detail._timestamps(columns[axis], None)
        if any(stamp is None for stamp in stamps):
            raise Invalid("日历键含缺失或不可解析日期，请先清洗", ["args", "calendar", "column"])
        dates = [stamp.date() for stamp in stamps]
        bounds = [_calendar_bounds(day, window) for day in dates]
        columns[axis] = [start.isoformat() for start, _ in bounds]
    buckets = {} if keys else {(): list(range(len(frame)))}
    for position, key in enumerate(zip(*(columns[col] for col in keys), strict=True)):
        identity = tuple(_identity(value) for value in key)
        positions = buckets.setdefault(identity, [])
        if not window or dates[position] >= bounds[position][0]:
            positions.append(position)
    rows, groups, incomplete = [], [], []
    for identity, positions in buckets.items():
        group = [value for _, value in identity]
        row, measures = list(group), {}
        observed_range = {}
        if window:
            start, end = _calendar_bounds(date.fromisoformat(group[keys.index(axis)]), window)
            days = (end - start).days + 1
            days_present = {dates[i] for i in positions}
            observed = len(days_present)
            if days_present:
                observed_range = {"first_observed": min(days_present).isoformat(),
                                  "last_observed": max(days_present).isoformat()}
            if observed < days:
                incomplete.append({**observed_range, "key": dict(zip(keys, map(_types.preview_value, group))), "observed": observed, "days": days,
                                   "input_rows": [i + 1 for i in positions]})
                if window.get("coverage") == "complete":
                    continue
            row.extend([end.isoformat(), days, observed, len(positions)])
        for spec in specs:
            op = spec["op"]
            if op == "SIZE":
                value, counts = len(positions), {"valid": len(positions), "missing": 0, "excluded": 0}
            elif op in ("RATIO_OF_SUMS", "PEARSON"):
                value, counts = _paired(spec, columns, positions)
            else:
                values = [columns[spec["column"]][pos] for pos in positions]
                value, counts = _metric(spec, values)
                if op == "SUM_PER_ROW":
                    counts["value_scope"] = "unknown" if value is None else "valid_sum_over_all_rows"
                if op == "SUM":
                    divisor = spec.get("divisor", 1)
                    counts["formula"] = f"SUM({spec['column']})" + (f" / {divisor}" if divisor != 1 else "")
                    counts["value_scope"] = ("unknown" if value is None else
                                             "known_subtotal" if counts["valid"] < len(values) else "all_input_rows")
                if counts["missing"] or counts["excluded"]:
                    counts["excluded_input_rows"] = [
                        pos + 1 for pos, v in zip(positions, values)
                        if v is None or (op in NUMERIC and not _types.finite_number(v))]
            row.append(value)
            measures[spec["name"]] = {"value": value, **counts}
        rows.append(row)
        groups.append({**observed_range, "key": dict(zip(keys, map(_types.preview_value, group), strict=True)),
                       "key_types": dict(zip(keys, (kind for kind, _ in identity), strict=True)),
                       "input_rows": [pos + 1 for pos in positions], "aggregations": measures})
    labels = [*keys, *(WINDOW_COLUMNS if window else []), *(spec["name"] for spec in specs)]
    result = pd.DataFrame(rows, columns=labels, dtype=object)
    if "share" in args:
        partitions = _shares(result, groups, args["share"])
    if "order_by" in args:
        result = _transform.sort_table(result, args["order_by"])
    elif window:
        result = result.sort_values(axis, kind="stable")
    rank = {}
    if "limit" in args:
        limit = args["limit"]
        if args.get("order_by") and 0 < limit < len(result):
            first_key = args["order_by"][0]["column"]
            boundary = _identity(result[first_key].iloc[limit - 1])
            rank = {"column": first_key, "boundary": _types.preview_value(boundary[1]),
                    "omitted_equal": sum(_identity(v) == boundary for v in result[first_key].iloc[limit:])}
        result = result.iloc[:limit]
    declared = frame.attrs.get("column_types", {})
    result.attrs["column_types"] = {**{col: declared[col] for col in keys if col in declared},
                                    **{spec["name"]: "numeric" for spec in specs}}
    units = _transform.units_for(frame, adopted)
    origins = {key: key for key in keys}
    origins.update({s["name"]: s["column"] for s in specs if s["op"] in NUMERIC and s.get("divisor", 1) == 1})
    _transform.project_units(result, frame, units, origins)
    result.attrs["window"] = frame.attrs.get("window")
    selected = [groups[pos] for pos in result.index]
    coverage = {"included_rows": sum(len(g["input_rows"]) for g in selected),
                "rank_omitted": len(groups) - len(result)}
    if rank:
        coverage["ranking"] = rank
    if window:
        coverage.update(incomplete_groups=len(incomplete), partial_returned=int(
            (result["observed_days"] < result["calendar_days"]).sum()))
    result.attrs["metric_basis"] = {"source": adopted["ref"], "group_by": keys, "measures": specs,
                                    "input_rows": len(frame), "window": result.attrs["window"],
                                    "input_units": {c: units[c] for c in sorted(wanted) if c in units},
                                    "coverage": coverage}
    if keys and len(selected) > 1:
        # Equal bucket widths or row counts do not imply equal non-null denominators.
        constant = {}
        for spec in specs:
            if spec["op"] in ("SUM", "MEAN") and spec.get("divisor", 1) == 1:
                name = spec["name"]
                n = selected[0]["aggregations"][name]["valid"]
                if n and all(g["aggregations"][name]["valid"] == n for g in selected):
                    constant[name] = n
        if constant:
            result.attrs["metric_basis"]["constant_valid_counts"] = constant
    if not keys:
        if any(spec["op"] == "PEARSON" for spec in specs):
            result.attrs["metric_basis"]["pair_scope"] = _pair_scope(args, frame, adopted, selected[0]["aggregations"])
        result.attrs["metric_basis"]["calculations"] = {
            col: {k: v for k, v in calculation.items() if not k.endswith("excluded_input_rows")}
            for col, calculation in selected[0]["aggregations"].items()}
    stats = {"input_rows": len(frame), "output_rows": len(result), "groups_total": len(buckets),
             "groups_omitted": len(buckets) - len(result), "group_by": keys, "aggregations": specs,
             "order_by": args.get("order_by", []), "limits": []}
    for spec in specs:
        if spec["op"] != "PEARSON" or not selected:
            continue
        name = spec["name"]
        metrics = [g["aggregations"][name] for g in selected]
        if keys and len(metrics) > 1 and all(m.get("observed_line") for m in metrics):
            lines = [m["observed_line"] for m in metrics]
            slopes = {line["slope"] for line in lines}
            intercepts = {line["intercept"] for line in lines}
            note = (f"{name} 返回的 {len(lines)} 组中，各组有效点分别共线。按两列顺序，"
                    f"组内直线共有 {len(slopes)} 种斜率、{len(intercepts)} 种截距。仅描述组内观测点。")
            # Use the returned order after sorting and ranking, with no truncated list.
            detail = "按结果行顺序，各组（斜率，截距）依次为"
            for line in lines:
                detail += f"（{line['slope']}，{line['intercept']}）"
                if len(note) + len(detail) >= 400:
                    break
            else:
                note += detail + "。"
            stats["limits"].append(note)
        if all(m["value"] is None for m in metrics):
            maximum = max(m["valid"] for m in metrics)
            reason = ("每组至少需两对有效数值" if maximum < 2 else "需核对成对有效数和常量列")
            limit = f"{name} 在返回的 {len(metrics)} 组中均不可计算，单组最多 {maximum} 对有效数值，{reason}。"
            if keys:
                limit += "组内相关不代表整表相关。"
            stats["limits"].append(limit + ("若要整表相关，另用 group_by=[] 且不设 calendar。" if keys else ""))
            result.attrs["metric_basis"].setdefault("undefined_measures", {})[name] = limit
    for spec in specs:
        if spec["op"] not in ("SUM", "SUM_PER_ROW"):
            continue
        name = spec["name"]
        unknown = [g["aggregations"][name] for g in selected
                   if g["aggregations"][name]["value_scope"] == "unknown"]
        if unknown:
            coverage.setdefault("unknown_sums", {})[name] = len(unknown)
            missing = sum(c["missing"] for c in unknown)
            excluded = sum(c["excluded"] for c in unknown)
            stats["limits"].append(f"{name} 有 {len(unknown)} 组无有效数值，合计未知。缺失 {missing} 行，排除 {excluded} 行。")
    if any(m.get("value_scope") == "known_subtotal" for g in selected for m in g["aggregations"].values()):
        stats["limits"].append("不完整合计仅表示有效值小计；报告覆盖和缺口")
    if len(groups) > len(result):
        stats["limits"].append(f"按请求返回前 {len(result)} 组，候选 {len(groups)} 组")
    effects = {"groups": selected, "window": result.attrs["window"]}
    if "share" in args:
        effects["partitions"] = partitions
        result.attrs["metric_basis"]["share"] = stats["share"] = args["share"]
        result.attrs["column_types"].update(dict.fromkeys(("share_base", "share", "rank"), "numeric"))
        measure = args["share"]["measure"]
        if unit := result.attrs["column_units"].get(measure):
            result.attrs["column_units"]["share_base"] = unit
        stats["limits"].append("截取前按分区全体计算，占比为小数。分母零时占比未知，合计不全时占比及排名未知。")
    if window:
        result.attrs["column_types"].update({axis: "date", "window_end": "date",
                                             **dict.fromkeys(WINDOW_COLUMNS[1:], "numeric")})
        result.attrs["metric_basis"]["calendar"] = {**window, "key": "inclusive_start", "end": "inclusive",
                                                    "week_starts": "Monday"}
        # Store actual observations separately from the edges of a natural
        # period. The start of the first week may precede every source row.
        if dates:
            effects["source_dates"] = [min(dates).isoformat(), max(dates).isoformat()]
        represented = [group for group in selected if "first_observed" in group]
        if represented:
            effects["included_dates"] = [min(g["first_observed"] for g in represented),
                                         max(g["last_observed"] for g in represented)]
            coverage["included_dates"] = effects["included_dates"]
        effects["outside_window"] = [i + 1 for i, (start, _) in enumerate(bounds) if dates[i] < start]
        stats["excluded_rows"] = len(effects["outside_window"])
        if incomplete:
            effects["incomplete"] = incomplete
            if window.get("coverage") == "complete":
                stats["limits"].append(f"日期未覆盖整个窗口的 {len(incomplete)} 组已排除")
            else:
                stats["limits"].append(f"有 {coverage['partial_returned']} 个返回组的日期未覆盖整个窗口")
    return result, stats, effects


def validate_frequency(args, frames):
    _, frame = single_table(args, frames, {"entity", "category", "time"})
    for key in ["entity", *(key for key in ("category", "time") if key in args)]:
        col = column_id(args.get(key), frame, ["args", key])
        _scalar_column(frame[col], ["args", key])
    if "time" in args and "category" not in args:
        raise Invalid("类别顺序须提供 category", ["args", "category"])
    return args


def _instant(value):
    try:
        stamp = _types.calendar_timestamp(value)
        return stamp.astimezone(timezone.utc) if stamp is not None and stamp.tzinfo else stamp
    except (ValueError, OverflowError):
        return None


def _entity_buckets(ids):
    buckets = defaultdict(list)
    for pos, value in enumerate(ids):
        if value is not None and (not isinstance(value, str) or value.strip()):
            buckets[_identity(value)].append(pos)
    return buckets


def entity_frequency(args, frame, adopted):
    ids = _types.normalized_values(frame[args["entity"]])
    buckets = _entity_buckets(ids)
    sizes = Counter(map(len, buckets.values()))
    counts = sorted(sizes.items())
    table = pd.DataFrame(counts, columns=["记录笔数", "实体数"])
    table.attrs["metric_basis"] = {"source": adopted["ref"], "entity": args["entity"],
                                   "grain": "entities_grouped_by_observed_row_count"}
    stats = {"entity": args["entity"], "entities": len(buckets), "input_rows": len(frame),
             "missing_entity_rows": len(ids) - sum(map(len, buckets.values())),
             "repeated_entities": sum(n for size, n in counts if size > 1),
             "rows_of_repeated_entities": sum(size * n for size, n in counts if size > 1),
             "rows_after_first_per_entity": sum((size - 1) * n for size, n in counts),
             "limits": ["实体仅按输入表中非空标识计数。"]}
    if "category" in args:
        categories = _types.normalized_values(frame[args["category"]])
        times = [_instant(value) for value in frame[args["time"]]] if "time" in args else None
        paths = Counter()
        crossed = unknown = unordered = 0
        for positions in buckets.values():
            if len(positions) < 2:
                continue
            sequence = [categories[i] for i in positions]
            observed = {_identity(value) for value in sequence if value is not None}
            crossed += len(observed) > 1
            unknown += len(observed) < 2 and None in sequence
            if times is not None:
                stamps = [times[i] for i in positions]
                if (None in stamps or None in sequence or len(set(stamps)) != len(stamps)
                        or len({stamp.tzinfo is None for stamp in stamps}) > 1):
                    unordered += 1
                else:
                    paths[tuple(_identity(categories[i]) for i in sorted(positions, key=times.__getitem__))] += 1
        stats.update(category=args["category"], observed_multi_category_entities=crossed, unknown_membership=unknown)
        if times is not None:
            stats.update(time=args["time"], ambiguous_order_entities=unordered, omitted_path_groups=max(0, len(paths) - 30),
                         repeat_paths=[{"path": [_types.preview_value(value) for _, value in path], "entities": n}
                                       for path, n in paths.most_common(30)])
            stats["limits"].append("仅对类别完整、时间明确且无并列的重复实体给出顺序。最多展示 30 种路径。")
    return table, stats


def validate_sequence(args, frames):
    _, frame = single_table(args, frames, {"entity", "time", "category", "amount"})
    for key in ("entity", "time", *(k for k in ("category", "amount") if k in args)):
        column = column_id(args.get(key), frame, ["args", key])
        if key == "amount":
            _types.require_number_format(frame[column], ["args", key])
        elif key != "time":
            _scalar_column(frame[column], ["args", key])
    return args


def entity_sequence(args, frame, adopted):
    ids = _types.normalized_values(frame[args["entity"]])
    buckets = _entity_buckets(ids)
    stamps = [_instant(value) for value in frame[args["time"]]]
    amounts = [_types.number(value) for value in frame[args["amount"]]] if "amount" in args else None
    categories = _types.normalized_values(frame[args["category"]]) if "category" in args else None
    rows, repeated, following, second, ambiguous = [], [], [], [], []
    paths = Counter()
    repeats = exactly_two = 0
    for positions in buckets.values():
        count = len(positions)
        if count > 1:
            repeats += 1
            exactly_two += count == 2
            repeated.extend(positions)
        times = [stamps[i] for i in positions]
        determinate = (None not in times and len(set(times)) == count
                       and len({stamp.tzinfo is None for stamp in times}) == 1)
        ordered = sorted(positions, key=stamps.__getitem__) if determinate else positions
        if determinate:
            following.extend(ordered[1:])
            second.extend(ordered[1:2])
            if categories is not None and count > 1 and all(categories[i] is not None for i in ordered):
                paths[tuple(_identity(categories[i]) for i in ordered)] += 1
        elif count > 1:
            ambiguous.extend(positions)
        first, previous = stamps[ordered[0]], None
        for rank, i in enumerate(ordered, 1):
            stamp = stamps[i]
            row = {"input_row": i + 1, "entity": _types.preview_value(ids[i]),
                   "timestamp": stamp.isoformat() if stamp is not None else None,
                   "event_number": rank if determinate else None,
                   "seconds_from_first": (stamp - first).total_seconds() if determinate else None,
                   "seconds_from_previous": (stamp - previous).total_seconds() if previous is not None else None}
            if categories is not None:
                row["category"] = _types.preview_value(categories[i])
            if amounts is not None:
                row["amount"] = None if amounts[i] is _types.INVALID else amounts[i]
            rows.append(row)
            if determinate:
                previous = stamp
    measures = {"repeat": repeated, "after_first": following, "second": second}
    stats = {"input_rows": len(frame), "entities": len(buckets), "repeated_entities": repeats,
             "entity_column": args["entity"], "time_column": args["time"],
             "exactly_two_entities": exactly_two, "missing_entity_rows": len(ids) - sum(map(len, buckets.values())),
             **{f"{key}_rows": len(positions) for key, positions in measures.items()},
             "repeat_rows_with_unknown_order": len(ambiguous),
             "limits": ["顺序仅覆盖输入表中已观测的事件；间隔分别从首个观测事件及上一个观测事件开始。"]}
    if ambiguous:
        stats["limits"].append("有重复实体的时间缺失、并列或时间基准不可比；其顺序和间隔未登记。")
    if categories is not None:
        stats["paths"] = [{"path": [_types.preview_value(value) for _, value in path], "entities": n}
                          for path, n in paths.most_common(30)]
        stats["omitted_path_groups"] = max(0, len(paths) - 30)
    if amounts is not None:
        stats["amount_column"] = args["amount"]
        stats["amount_unit"] = _transform.units_for(frame, adopted).get(args["amount"])
        for key, positions in measures.items():
            valid = [amounts[i] for i in positions if amounts[i] is not _types.INVALID]
            stats[f"{key}_amount"] = {"known_sum": _types.numeric_total(valid), "valid_rows": len(valid),
                                      "unknown_rows": len(positions) - len(valid)}
    known = [stamp for stamp in stamps if stamp is not None]
    if known and len({stamp.tzinfo is None for stamp in known}) == 1:
        stats["observed_range"] = [min(known).isoformat(), max(known).isoformat()]
    effects = {"source": adopted["ref"], "input_window": frame.attrs.get("window"),
               **{f"{key}_input_rows": [i + 1 for i in sorted(positions)] for key, positions in measures.items()},
               "ambiguous_input_rows": [i + 1 for i in sorted(ambiguous)]}
    columns = ["input_row", "entity", "timestamp", "event_number", "seconds_from_first", "seconds_from_previous",
               *(["category"] if categories is not None else []), *(["amount"] if amounts is not None else [])]
    table = pd.DataFrame(rows, columns=columns, dtype=object)
    return table, stats, effects
