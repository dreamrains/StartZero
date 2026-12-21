"""Two categories or closed windows, exact additive or centered observation-weighted decomposition."""
from collections import defaultdict
from datetime import date
from fractions import Fraction

import pandas as pd

from data_kratos.analysis import _period_detail, _periods, _reshape, _types
from data_kratos.analysis._observations import exact, identities, number, numbers, unit_evidence
from data_kratos.analysis._table_args import SAVE_PARAMS, column_ids, save_options, single_table
from data_kratos.contracts.errors import Invalid

ID = "decompose.change@1"
PARAMS = {
    **{k: {**v, "required": False} if k in ("date_column", "period_a", "period_b") else v
       for k, v in _periods.PARAMS.items()},
    "category_column": {"type": "string", "description": "sum 可用分类列与两个不同原值替代日期列和两个日期窗"},
    "category_a": {"description": "分类基准 A 原值，保留原类型"},
    "category_b": {"description": "分类对比 B 原值，差额为 B − A"},
    "aggregation": {"enum": ["sum", "mean"], "required": True},
    "dimension": {"type": "string", "required": True, "description": "分组列"},
    "unit_column": {"type": "string", "description": "核对两期有效记录的单位，仅对总量差提供单位证明"},
    **SAVE_PARAMS,
}
COLUMNS = ["group", "state", "count_a", "count_b", "weight_a", "weight_b", "value_a", "value_b",
           "component_a", "component_b", "contribution", "contribution_pct"]


def validate(args, frames):
    name, frame = single_table(args, frames, PARAMS.keys())
    categorical = bool(args.keys() & {"category_column", "category_a", "category_b"})
    selector = "category_column" if categorical else "date_column"
    cols = [args.get(k) for k in ("metric_column", "dimension", selector)]
    column_ids(cols + ([args["unit_column"]] if "unit_column" in args else []), frame, ["args"])
    if args.get("aggregation") not in ("sum", "mean"):
        raise Invalid("仅支持 sum 或 mean", ["args", "aggregation"])
    if categorical:
        if args["aggregation"] != "sum" or args.keys() & {"date_column", "period_a", "period_b"}:
            raise Invalid("分类对比只支持 sum，不能混用日期窗", ["args"])
        a, b = (_types.scalar_key(args.get(k)) for k in ("category_a", "category_b"))
        if not a[0] or not b[0] or a == b or not {a, b} <= set(identities(frame, args[selector])):
            raise Invalid("请指定分类列中两个不同原值，按 B − A 比较", ["args", selector])
        return {**args, "input": name, **save_options(args)}
    periods = {k: _periods._period(args.get(k), k) for k in _period_detail.PERIOD_KEYS}
    return {**args, **periods, "input": name, **save_options(args)}


def _window(args, side, frame, stamps, categories, values, groups):
    if categories is not None:
        value = args["category_" + side]
        key = _types.scalar_key(value)
        positions = [i for i, category in enumerate(categories) if category == key]
        window = dict(category=value, rows=len(positions))
    else:
        bounds = [date.fromisoformat(args["period_" + side][k]) for k in ("start", "end")]
        window, _, positions = _period_detail._window(bounds, stamps, frame, None)
    valid, excluded = defaultdict(list), []
    for i in positions:
        if values[i] is None or groups[i][0] is None:
            excluded.append(i+1)
        else:
            valid[groups[i]].append(i)
    window.update(valid=len(positions)-len(excluded), excluded=len(excluded))
    return window, valid, set(positions), excluded


def _pct(delta, base):
    return number(delta*100/abs(base)) if base and delta is not None else None


def decompose(args, frame, adopted):
    categories = identities(frame, args["category_column"]) if "category_column" in args else None
    stamps = _period_detail._timestamps(frame[args["date_column"]], None) if categories is None else None
    values = numbers(frame, args["metric_column"])
    groups = identities(frame, args["dimension"])
    a, ga, pa, ea = _window(args, "a", frame, stamps, categories, values, groups)
    b, gb, pb, eb = _window(args, "b", frame, stamps, categories, values, groups)
    union = pa | pb
    valid = union - {i-1 for i in ea+eb}
    unit, issue = unit_evidence(frame, adopted, args["metric_column"], args.get("unit_column"), valid)
    is_sum = args["aggregation"] == "sum"
    raw = {i: exact(values[i]) for i in valid}
    keys = list(dict.fromkeys([*ga, *gb]))
    # An observed member with no usable amount is not an absent member.
    unknown_a = {groups[i-1] for i in ea if groups[i-1][0]} - ga.keys()
    unknown_b = {groups[i-1] for i in eb if groups[i-1][0]} - gb.keys()
    keys = list(dict.fromkeys([*keys, *(groups[i-1] for i in ea+eb if groups[i-1][0])]))
    _reshape._limit(len(keys), len(COLUMNS))
    seen_a, seen_b = ga.keys() | unknown_a, gb.keys() | unknown_b
    counts = dict(union=len(keys), both=len(seen_a & seen_b), only_a=len(seen_a - seen_b),
                  only_b=len(seen_b - seen_a), positive=0, negative=0, zero=0, unknown=0)
    known_net = absolute = 0
    totals = []
    for window, grouped in [(a, ga), (b, gb)]:
        n = window["valid"]
        total = sum(raw[i] for indices in grouped.values() for i in indices) if n and not issue else None
        value = total/n if total is not None and not is_sum else total
        window["value"] = number(value)
        totals.append(value)
    x, y = totals
    delta = y-x if None not in totals else None
    rows, members = [], []
    check = 0
    for key in keys:
        sides = []
        for w, positions in ((a, ga.get(key, [])), (b, gb.get(key, []))):
            n = len(positions)
            weight = Fraction(n, w["valid"]) if w["valid"] else None
            total = sum((raw[i] for i in positions), Fraction()) if w["valid"] and not issue else None
            value = total if is_sum else total/n if n and total is not None else None
            component = None
            if delta is not None:
                component = total if is_sum else weight*(value-x) if n else 0
            sides.append((n, weight, value, component))
        (na, wa, va, ca), (nb, wb, vb, cb) = sides
        change = cb-ca if delta is not None else None
        # Reconcile effective totals before withholding unobservable member differences.
        check += change or 0
        state = "present" if na and nb else ("new" if nb else "lost") if delta is not None else "unknown"
        if key in unknown_a or key in unknown_b:
            state, change = "unknown", None
            if key in unknown_a:
                va = ca = None
            if key in unknown_b:
                vb = cb = None
        if change is None:
            counts["unknown"] += 1
        else:
            known_net += change
            absolute += abs(change)
            counts["positive" if change > 0 else "negative" if change < 0 else "zero"] += 1
        rows.append([_types.preview_value(key[1]), state, na, nb, *map(number, (wa, wb, va, vb, ca, cb, change)),
                     _pct(change, delta)])
        members.append({"a": [i+1 for i in ga.get(key, [])], "b": [i+1 for i in gb.get(key, [])]})
    if delta is not None and check != delta:
        raise Invalid("组贡献未能复原总体变化", ["args"])
    formula = ("分组贡献 = 组内合计 B − A，缺席组贡献基数按0" if is_sum else
               "组贡献 = 权重B × (组均值B − 总均值A) − 权重A × (组均值A − 总均值A)，缺席组均值未知且加权项为0")
    if categories is not None:
        scope = (f"{args['metric_column']} 按 {args['dimension']}，{args['category_column']} "
                 f"A={a['category']!r}，B={b['category']!r}。{formula}。仅计文件内有效记录，"
                 "缺席不代表实际为零，权重按各类有效观测数。算术贡献不能证明原因。")
        if ea or eb:
            scope += f"A、B 分别排除 {len(ea)}、{len(eb)} 行，仅核有效小计。成员某侧有记录但金额全无效时贡献未知。"
    else:
        scope = (f"{args['metric_column']} 按 {args['dimension']}，{a['start']} 至 {a['end']} 为 A，"
                 f"{b['start']} 至 {b['end']} 为 B。{formula}。权重按各期有效观测数。"
                 "只比较有效记录，重叠日分别计入两期。算术贡献不能证明原因。")
    if issue:
        scope += issue + "，只列成员计数和权重。"
    if not a["valid"] or not b["valid"]:
        scope += "有一类无有效记录，总差未知。" if categories is not None else "存在空期，总差未知。"
    if delta == 0:
        scope += "总差为零，贡献百分比未知。"
    effects = dict(groups=members, excluded_a=ea, excluded_b=eb)
    if categories is not None:
        effects["outside"] = [i+1 for i in range(len(frame)) if i not in union]
        coverage = dict(category_column=args["category_column"], outside_rows=len(effects["outside"]))
    else:
        effects.update(invalid_date=[i+1 for i, t in enumerate(stamps) if t is None],
                       outside=[i+1 for i, t in enumerate(stamps) if t is not None and i not in union],
                       overlap=[i+1 for i in sorted(pa & pb)])
        coverage = dict(outside_rows=len(effects["outside"]), overlap_rows=len(pa & pb),
                        invalid_date=stamps.count(None), equal_duration=a["window_days"] == b["window_days"],
                        overlap_days=max(0, (date.fromisoformat(min(a["end"], b["end"])) -
                                             date.fromisoformat(max(a["start"], b["start"]))).days+1))
        if not coverage["equal_duration"]:
            scope += "两期天数不同。"
    stats = dict(input_rows=len(frame), output_rows=len(rows), period_a=a, period_b=b, coverage=coverage,
                 aggregation=args["aggregation"], total_change=number(delta), total_change_pct=_pct(delta, x),
                 contribution_denominator=number(abs(delta)) if delta is not None else None,
                 change_denominator=number(abs(x)) if x is not None else None, limits=[scope],
                 calculations=[dict(label="总体变化", unit=unit if is_sum else None,
                                    formula=f"B − A，B={b['value']}，A={a['value']}，变化率分母为 |A|"),
                               dict(label="组贡献", formula=formula + "。贡献百分比 = 贡献 / |总体变化| × 100")])
    counts.update(net=number(known_net) if counts["union"] > counts["unknown"] else None,
                  absolute=number(absolute) if counts["union"] > counts["unknown"] else None,
                  residual=number(delta - known_net) if delta is not None else None)
    stats["members"] = counts
    stats["limits"].append("成员按实际出现计，缺值不等于缺席。net、absolute 分别为可算贡献的净和与绝对值之和，"
                           "residual 为有效总体变化减净和。贡献百分比分母用总体变化绝对值，净零时未知。")
    if categories is None and is_sum and delta is not None:
        da, db = x/a["window_days"], y/b["window_days"]
        stats.update(daily_a=number(da), daily_b=number(db), daily_change=number(db-da),
                     daily_change_pct=_pct(db-da, da))
        stats["calculations"].append(dict(label="日均差", formula=f"B / {b['window_days']} − A / {a['window_days']}（含首尾自然日）"))
    return pd.DataFrame(rows, columns=COLUMNS, dtype=object), stats, effects
