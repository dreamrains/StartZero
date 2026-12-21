"""Observed time series. Regression indices and lag pairs never silently become days."""
from bisect import bisect_left
from collections import defaultdict
from itertools import accumulate
from statistics import mean, pstdev

import numpy as np
import pandas as pd
from scipy.stats import linregress

from data_kratos.analysis import _period_detail, _reshape, _types
from data_kratos.analysis._observations import exact, identities, number, numbers, unit_evidence
from data_kratos.analysis._table_args import SAVE_PARAMS, column_ids, save_options, single_table
from data_kratos.contracts.errors import Invalid

ID = "analyze.series@1"
PARAMS = {
    "input": {"type": "string", "required": True},
    "date_column": {"type": "string", "required": True},
    "value_column": {"type": "string", "required": True},
    "entity": {"type": "string", "description": "按实体独立排序"},
    "unit_column": {"type": "string", "description": "仅核四个描述统计量的单位"},
    "window": {"type": "integer", "description": "正整数，默认 max(3,n//5)，默认前后比较从10条观测起"},
    "window_unit": {"enum": ["observations", "days"], "description": "默认按观测，按天须每天至多一条，先按需重采样"},
    "min_periods": {"type": "integer", "description": "窗内有效观测下限，默认整个窗口"},
    "lag": {"type": "integer", "description": "输出列按排序观测滞后几条，默认1"},
    **SAVE_PARAMS,
}
COLUMNS = ["entity", "input_row", "time", "value", "lag_value", "rolling_n", "rolling_mean",
           "before_n", "after_n", "before_mean", "after_mean", "change", "change_pct", "over_10pct"]


def validate(args, frames):
    name, frame = single_table(args, frames, PARAMS.keys())
    cols = [args.get("date_column"), args.get("value_column")]
    column_ids(cols + [args[k] for k in ("entity", "unit_column") if k in args], frame, ["args"])
    for key in ("window", "min_periods", "lag"):
        if key in args and (type(args[key]) is not int or args[key] < 1):
            raise Invalid("窗口、最少样本、滞后数须为正整数", ["args", key])
    if "min_periods" in args and args["min_periods"] > args.get("window", 0):
        raise Invalid("最少样本不得超过显式窗口长度", ["args", "min_periods"])
    if args.get("window_unit", "observations") not in ("observations", "days"):
        raise Invalid("窗口按观测或自然日", ["args", "window_unit"])
    return {"lag": 1, "window_unit": "observations", **args, "input": name, **save_options(args)}


def _rounded(x, digits=4):
    v = number(x)
    return round(v, digits) if v is not None else None


def _describe(values):
    n = len(values)
    statistics = dict(mean=_rounded(mean(values)), std=_rounded(pstdev(values)),
                      min=_rounded(min(values)), max=_rounded(max(values)))
    slope = r2 = p = None
    correlations = []
    y = np.array(values, dtype=float)
    with np.errstate(all="ignore"):
        if n >= 3:
            if min(values) == max(values):
                slope = 0
            else:
                fit = linregress(np.arange(n), y)
                slope, r2, p = _rounded(fit.slope), _rounded(fit.rvalue**2), _rounded(fit.pvalue, 6)
        if n >= 14:
            for lag in range(1, min(n//2, 30)+1):
                a, b = y[:-lag], y[lag:]
                r = _rounded(np.corrcoef(a, b)[0, 1]) if a.std() and b.std() else None
                correlations.append(dict(lag=lag, pairs=len(a), correlation=r))
    best = max((r for r in correlations if r["correlation"] is not None),
               key=lambda r: abs(r["correlation"]), default=None)
    return dict(statistics=statistics, slope=slope, r_squared=r2, p_value=p, autocorrelation=correlations,
                candidate_lag=best["lag"] if best and abs(best["correlation"]) > .5 else None)


def _windows(args, stamps, values, positions, entity, blocked):
    n, lag = len(positions), args["lag"]
    days = [stamps[i].date().toordinal() for i in positions]
    calendar = args["window_unit"] == "days"
    if calendar and len(set(days)) != n:
        raise Invalid("同一自然日多条记录，先明确聚合规则并重采样", ["args", "window_unit"])
    width = args.get("window", max(3, n//5))
    minimum = args.get("min_periods", width)
    ordered = [values[i] for i in positions]
    sums = list(accumulate(map(exact, ordered), initial=0))

    def average(start, end):
        if not blocked and end-start >= minimum:
            return (sums[end]-sums[start]) / (end-start)
        return None

    rows = []
    for j, i in enumerate(positions):
        if calendar:
            begin = bisect_left(days, days[j]-width)
            end = bisect_left(days, days[j]+width)
            rolling = bisect_left(days, days[j]-width+1)
        else:
            begin, end, rolling = max(j-width, 0), min(j+width, n), max(0, j-width+1)
        # Keep the original strict upper split boundary for the default scan.
        scan = "window" in args or (n >= 10 and width <= j < n-width)
        before = average(begin, j) if scan else None
        after = average(j, end) if scan else None
        change = after-before if before is not None and after is not None else None
        pct = change*100/abs(before) if change is not None and before else None
        rows.append([entity, i+1, stamps[i].isoformat(), values[i], ordered[j-lag] if j >= lag else None,
                     j+1-rolling, number(average(rolling, j+1)), j-begin, end-j, number(before), number(after),
                     number(change), number(pct), abs(pct) > 10 if pct is not None else None])
    intervals = {stamps[b]-stamps[a] for a, b in zip(positions, positions[1:])}
    report = dict(entity=entity, valid=n, window=width, min_periods=minimum, first=rows[0][2], last=rows[-1][2],
                  duplicate_timestamps=n-len({stamps[i] for i in positions}), observed_days=len(set(days)),
                  equal_intervals=len(intervals) == 1 if intervals else None, lag_pairs=max(n-lag, 0))
    if not blocked:
        report.update(_describe(ordered))
    return rows, report


def analyze(args, frame, adopted):
    dates = _types.normalized_values(frame[args["date_column"]])
    stamps = _period_detail._timestamps(dates, None)
    values = numbers(frame, args["value_column"])
    entities = identities(frame, args["entity"]) if "entity" in args else [("all", None)]*len(frame)
    groups, excluded = defaultdict(list), defaultdict(list)
    for i, key in enumerate(entities):
        if stamps[i] is None:
            excluded["missing_date" if dates[i] is None else "invalid_date"].append(i+1)
        if values[i] is None:
            excluded["invalid_or_missing_value"].append(i+1)
        if key[0] is None:
            excluded["missing_entity"].append(i+1)
        elif stamps[i] is not None and values[i] is not None:
            groups[key].append(i)
    valid = [i for group in groups.values() for i in group]
    _reshape._limit(len(valid), len(COLUMNS))
    unit, issue = unit_evidence(frame, adopted, args["value_column"], args.get("unit_column"), valid)
    rows, summaries = [], []
    for (_, entity), positions in groups.items():
        positions.sort(key=stamps.__getitem__)
        output, report = _windows(args, stamps, values, positions, _types.preview_value(entity), issue)
        rows.extend(output)
        summaries.append(report)
    width = str(args.get("window", "max(3,n//5)"))
    minimum = args.get("min_periods", width)
    by = f"在 {args['entity']} 内" if "entity" in args else ""
    formula = (f"{args['value_column']} {by}按 {args['date_column']} 升序，同刻保留输入顺序。"
               f"滞后 {args['lag']} 条，斜率按排序观测序号回归（至少3条）。"
               f"窗口长 {width} {'自然日' if args['window_unit']=='days' else '条观测'}，最少 {minimum} 条有效，含当前点向前取均值。"
               "前后差为从当前起的后窗均值减不含当前的前窗均值，除以前均值绝对值乘100得变化百分比，零基期未知。")
    limits = [formula, "原始回归 p 值未校正时间相关性，独立性未验证。自相关从14条起，绝对值超过0.5仅候选。"
              "均值变化超过10%仅提示波动，未验证变点、周期或因果。"]
    if issue:
        limits.append(issue + "，只列单条原值、滞后值和计数。")
    if "window" not in args:
        limits.append("默认前后比较从10条起，零基序号 i 满足 w ≤ i < n−w，w=max(3,n//5)。")
    if len(rows) < len(frame):
        limits.append(f"共排除 {len(frame)-len(rows)} 行，原因可重叠。")
    stats = dict(input_rows=len(frame), output_rows=len(rows), excluded=len(frame)-len(rows),
                 reasons={k: len(v) for k, v in excluded.items()}, series=summaries, limits=["".join(limits)],
                 statistics_unit=unit, calculations=[dict(label="观测与滑窗", formula=formula,
                                                          coverage=[len(rows), len(frame)])])
    table = pd.DataFrame(rows, columns=COLUMNS, dtype=object)
    table.attrs["metric_basis"] = dict(source=adopted["ref"], grain="observation", parameters=args)
    return table, stats, dict(excluded=dict(excluded), ordered_input_rows=[r[1] for r in rows])
