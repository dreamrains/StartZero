"""Compare explicitly ordered columns with independent or common row coverage."""

from decimal import Decimal, localcontext
from fractions import Fraction

import pandas as pd

from data_kratos.analysis import _transform, _types
from data_kratos.analysis._table_args import column_id, single_table
from data_kratos.contracts.errors import Invalid

ID = "compare.columns@1"
PARAMS = {
    "input": {"type": "string", "required": True},
    "metrics": {"type": "array", "required": True,
                "description": "按业务顺序给 {column, weight?, position?}。可指定每列的权重列。"
                               "有实际间隔时每项均给递增的 position；省略时按列次序比较。"},
    "membership": {"type": "string", "enum": ["independent", "common"], "description": "默认各列独立使用有效行"},
    "zeros": {"type": "string", "enum": ["include", "exclude"], "description": "默认保留真零；排零只作指定口径"},
}


def validate(args, frames):
    name, frame = single_table(args, frames, PARAMS.keys())
    items = args.get("metrics")
    if not isinstance(items, list) or len(items) < 2:
        raise Invalid("须按业务顺序给出至少两列", ["args", "metrics"])
    columns, positions = set(), []
    for i, item in enumerate(items):
        path = ["args", "metrics", i]
        if not isinstance(item, dict) or item.keys() - {"column", "weight", "position"}:
            raise Invalid("每项须声明实际列及可选权重和位置", path)
        column = column_id(item.get("column"), frame, [*path, "column"])
        if column in columns:
            raise Invalid("每列只比较一次", path)
        columns.add(column)
        _types.require_number_format(frame[column], [*path, "column"])
        if "weight" in item:
            weight = column_id(item["weight"], frame, [*path, "weight"])
            _types.require_number_format(frame[weight], [*path, "weight"])
        positions.append(item.get("position"))
    if any(pos is not None for pos in positions) and (
        not all(_types.finite_number(pos) for pos in positions) or
        any(left >= right for left, right in zip(positions, positions[1:]))
    ):
        raise Invalid("实际位置须全部为严格递增的有限数值", ["args", "metrics"])
    if args.get("membership", "independent") not in ("independent", "common"):
        raise Invalid("membership 须为 independent 或 common", ["args", "membership"])
    if args.get("zeros", "include") not in ("include", "exclude"):
        raise Invalid("zeros 须为 include 或 exclude", ["args", "zeros"])
    return {**args, "input": name}


def _column(frame, name):
    numbers = map(_types.number, _types.normalized_values(frame[name]))
    return [v if v is _types.INVALID or type(v) is int else Decimal(str(v)) for v in numbers]


def _mean(values, weights, used):
    if not used:
        return None, None
    # Each finite operand spans at most the binary64 exponent range. Keep
    # products and their sums exact, then divide once for the whole group.
    with localcontext() as ctx:
        ctx.prec = 1300 + len(str(len(used)))
        if weights is None:
            total = sum(values[i] for i in used)
            mass = len(used)
        else:
            total = mass = 0
            for i in used:
                total += values[i] * weights[i]
                mass += weights[i]
    if not mass:
        return None, 0
    weight_sum = mass if type(mass) is int else float(mass)
    if not _types.finite_number(weight_sum):
        return None, None
    return Fraction(total) / Fraction(mass), weight_sum


def compare(args, frame, adopted):
    items = args["metrics"]
    units = _transform.units_for(frame, adopted)
    inputs = {item[key] for item in items for key in ("column", "weight") if key in item}
    cache = {col: _column(frame, col) for col in inputs}
    members = []
    for item in items:
        values = cache[item["column"]]
        weights = cache[item["weight"]] if "weight" in item else (1,) * len(frame)
        valid = {i for i, (value, weight) in enumerate(zip(values, weights, strict=True))
                 if value is not _types.INVALID and weight is not _types.INVALID and weight >= 0
                 and (value != 0 or args.get("zeros") != "exclude")}
        members.append((values, weights, valid))
    shared = set.intersection(*(valid for _, _, valid in members))
    common = args.get("membership") == "common"
    rows, effects, means = [], {}, []
    for item, (values, weights, valid) in zip(items, members, strict=True):
        column, weight = item["column"], item.get("weight")
        used = sorted(shared if common else valid)
        exact_mean, weight_sum = _mean(values, weights if weight else None, used)
        means.append(exact_mean)
        mean = float(exact_mean) if exact_mean is not None else None
        reason = None
        if mean is None:
            reason = ("没有有效行" if not used else "有效权重合计为零" if weight_sum == 0 else "均值超出可表示范围")
        rows.append({"column": column, "position": item.get("position"), "value": mean,
                     "unit": units.get(column), "eligible_rows": len(valid), "valid_rows": len(used),
                     "zeros": values.count(0), "included_zeros": sum(values[i] == 0 for i in used),
                     "weight_sum": weight_sum, "value_unknown": reason,
                     "formula": f"SUM({column} × {weight}) / SUM({weight})" if weight else f"MEAN({column})"})
        effects[column] = [i + 1 for i in used]
    changes = []
    scales = frame.attrs.get("rate_scales", {})
    raw_units = {r["unit"] for r in rows if r["column"] not in scales}
    has_rates = any(r["column"] in scales for r in rows)
    ambiguous = [r["column"] for r in rows if r["column"] not in scales and r["unit"] in ("%", "％")]
    comparable = not ambiguous and len(raw_units) + int(has_rates) == 1
    for index, (left, right) in enumerate(zip(rows, rows[1:])):
        before, after = scales.get(left["column"]), scales.get(right["column"])
        rates = bool(before and after)
        same = not before and not after and left["unit"] == right["unit"]
        delta = points = None
        if (rates or same) and left["value"] is not None and right["value"] is not None:
            # Subtract before rounding, so equivalent changes tie across display scales.
            x, y = means[index + 1], means[index]
            if rates:
                formula, compute = _types.point_change(after, before, "本列均值", "上列均值")
                exact = compute(x, y) / 100
            else:
                exact = x - y
            try:
                delta = float(exact)
                if rates:
                    points = float(exact * 100)
            except OverflowError:
                pass
        interval = None if left["position"] is None else _types.numeric_total([right["position"], -left["position"]])
        a, b = (shared, shared) if common else (members[index][2], members[index + 1][2])
        overlap = len(shared) if common else len(a & b)
        changes.append({"from": left["column"], "to": right["column"], "interval": interval, "difference": delta,
                        "common_rows": overlap, "left_only": len(a) - overlap, "right_only": len(b) - overlap,
                        "same_members": a == b,
                        "change_per_interval_unit": _types.numeric_total([delta], interval) if interval and delta is not None else None})
        if rates:
            changes[-1]["difference_unit"] = right["difference_unit"] = "比例小数"
        if points is not None:
            changes[-1]["change_pp"] = right["change_pp"] = points
            changes[-1]["change_pp_formula"] = formula
    differences = {c["difference"] for c in changes if comparable and c["difference"] is not None}
    ranks = {value: i for i, value in enumerate(sorted({abs(d) for d in differences}, reverse=True), 1)}
    drops = {value: i for i, value in enumerate(sorted(d for d in differences if d < 0), 1)}
    for row, change in zip(rows[1:], changes, strict=True):
        delta = change["difference"]
        change["absolute_rank"] = ranks.get(abs(delta)) if delta is not None else None
        change["drop_rank"] = drops.get(delta)
        change["drop"] = -delta if delta is not None and delta < 0 else None
        row.update(previous_column=change["from"], interval=change["interval"], difference=delta,
                   change_per_interval_unit=change["change_per_interval_unit"], absolute_rank=change["absolute_rank"],
                   drop_rank=change["drop_rank"], drop=change["drop"])
    limits = ["可比时，相邻差 difference = 同尺度后列均值 − 同尺度前列均值。下降时正降幅 drop = −difference。absolute_rank 按差的绝对值，drop_rank 仅对负差按降幅排名，并列同名次。"]
    limits.append("有效行与共同成员仅对应本次执行的各列，不能跨含零和排零口径沿用。")
    if has_rates:
        limits.append("已知比例保留原均值，相邻差、降幅和单位间隔变化按比例小数算。change_pp 单列百分点变化。")
    if not comparable:
        limits.append("单位或尺度无法统一比较，保留可核的分段变化，不给全序列排名。")
    if ambiguous:
        limits.append(f"{'、'.join(ambiguous)} 的均值和差为原始数值。仅凭 % 标签无法换算百分点。")
    if args.get("zeros") == "exclude":
        limits.append("排零是本次指定的敏感性口径，仅凭零值不能判断采集成熟度。")
    stats = {"input_rows": len(frame), "common_rows": len(shared),
             "same_members_within_run": all(rows_used == effects[rows[0]["column"]] for rows_used in effects.values()),
             "membership": args.get("membership", "independent"),
             "zeros": args.get("zeros", "include"), "columns": rows, "adjacent": changes, "limits": limits}
    return pd.DataFrame(rows, dtype=object), stats, {
        "source": adopted["ref"], "input_window": frame.attrs.get("window"), "used_input_rows": effects}
