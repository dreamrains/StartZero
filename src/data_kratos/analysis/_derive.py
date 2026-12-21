"""按单个已绑定表的原列执行一层算术派生。"""

from __future__ import annotations

from fractions import Fraction
import re

import pandas as pd

from data_kratos.analysis import _transform, _types
from data_kratos.analysis._table_args import column_id, single_table
from data_kratos.contracts.errors import Invalid

FORMULAS = {
    "difference": ("left - right", lambda left, right: left - right),
    "ratio": ("left / right", lambda left, right: left / right),
    "percentage": ("left / right × 100", lambda left, right: left / right * 100),
    "relative_change": ("(left - right) / abs(right) × 100", lambda left, right: (left - right) / abs(right) * 100),
    "percentage_points": _types.point_change(1, 1),
    "sum": ("left + right", lambda left, right: left + right),
    "product": ("left × right", lambda left, right: left * right),
}
DIVISION = ("ratio", "percentage", "relative_change")
COMMENSURATE = ("difference", "sum", "percentage", "relative_change", "percentage_points")


def validate(args, frames):
    name, frame = single_table(args, frames, {"formulas"})
    rules = args.get("formulas")
    if not isinstance(rules, list) or not rules:
        raise Invalid("须声明至少一个派生列", ["args", "formulas"])
    names = set(frame.columns)
    for index, rule in enumerate(rules):
        path = ["args", "formulas", index]
        if not isinstance(rule, dict) or set(rule) != {"name", "op", "left", "right"}:
            raise Invalid("每个派生列须给出 name、op、left、right", path)
        op, output = rule["op"], rule["name"]
        if not isinstance(op, str) or op not in FORMULAS:
            raise Invalid("未知的派生操作", path + ["op"])
        if not isinstance(output, str) or not output.strip() or output in names:
            raise Invalid("派生列 ID 须非空且不能覆盖原列或重复", path + ["name"])
        names.add(output)
        for side in ("left", "right"):
            if isinstance(rule[side], str) and rule[side] in names and rule[side] not in frame.columns:
                raise Invalid(f"列不存在：{rule[side]!r} 是本次待派生列。一次只能用原列，"
                              "先登记独立公式，再用返回的表另行派生。", path + [side])
            column_id(rule[side], frame, path + [side])
    return {"input": name, "formulas": rules}


def _unit(op, left, right):
    if op in ("percentage", "relative_change"):
        return "%"
    if op == "percentage_points":
        return "百分点"
    if not left or not right:
        return None
    scalars = ("比例小数", "无量纲")
    if op == "product":
        if left in scalars and right in scalars:
            return left if left == right else "无量纲"
        if left in scalars or right in scalars:
            return right if left in scalars else left
        return f"{left}×{right}"
    if op == "ratio":
        if left == right or (left in scalars and right in scalars):
            return "无量纲"
        return left if right in scalars else f"{left}/{right}"
    return left if left == right else None


def _calculate(compute, left, right, divisors):
    # 用十进制文本恢复比例字面量，0.90 与 0.80 的差可准确表示为 10 个百分点。
    try:
        a, b = Fraction(str(left)), Fraction(str(right))
        if divisors != (1, 1):
            a, b = a / divisors[0], b / divisors[1]
        value = compute(a, b)
        result = int(value) if value.denominator == 1 else float(value)
    except (OverflowError, ValueError):
        return None
    return result if _types.finite_number(result) else None


def derive(args, frame, adopted):
    result = frame.copy()
    types = dict(frame.attrs.get("column_types", {}))
    source_units = _transform.units_for(frame, adopted)
    output_units = dict(source_units)
    scales = dict(frame.attrs.get("rate_scales", {}))
    descriptions, effects, limits = [], {}, []
    rules = args["formulas"]
    incoming = {rule[side] for rule in rules for side in ("left", "right")}
    columns = {name: _types.normalized_values(frame[name]) for name in incoming}
    for rule in rules:
        op, name, left, right = (rule[key] for key in ("op", "name", "left", "right"))
        formula, compute = FORMULAS[op]
        from_units = [source_units.get(col) for col in (left, right)]
        # A percentage-point change already converts both operands directly into points.
        # Other operations consume fractions while preserving the original columns.
        units = ["比例小数" if col in scales else source_units.get(col) for col in (left, right)]
        divisors = (scales.get(left, 1), scales.get(right, 1))
        unit_issue = None
        if any(u in ("%", "％") for u in units) and (
                op not in ("difference", "sum") or left in scales or right in scales):
            unit_issue = "仅凭百分号不能确定数值尺度。带 % 的文本先转为比例小数，纯数值尺度未明确时先澄清"
        elif op == "percentage_points":
            if all(u in (None, "比例小数", "无量纲") for u in units):
                formula, compute = _types.point_change(*divisors)
                divisors = (1, 1)
            else:
                unit_issue = "百分点差要求两个输入均为比例"
        elif op in COMMENSURATE and units[0] != units[1]:
            unit_issue = "只有一侧有单位依据" if None in units else "两个输入列的已确认单位不一致"
        if unit_issue and op == "percentage_points":
            formula = "left 与 right 的百分点差未计算"
        unit = _unit(op, *units) if not unit_issue else None
        values, absent = [], {}
        for row, (first, second) in enumerate(zip(columns[left], columns[right], strict=True), 1):
            value, reason = None, None
            if unit_issue:
                reason = unit_issue
            elif first is None or second is None:
                missing = dict.fromkeys(c for c, v in ((left, first), (right, second)) if v is None)
                reason = "无可用输入的列为 " + "、".join(missing)
            elif not (_types.finite_number(first) and _types.finite_number(second)):
                reason = "输入列存在非数值或非有限值"
            elif op in DIVISION and second == 0:
                reason = "分母为零"
            else:
                value = _calculate(compute, first, second, divisors)
                if value is None:
                    reason = "派生结果超出有限数值范围"
            if reason:
                absent.setdefault(reason, []).append(row)
            values.append(value)
        result[name] = pd.Series(values, index=result.index, dtype=object)
        types[name] = "numeric"
        if unit:
            output_units[name] = unit
            if op in ("percentage", "relative_change"):
                scales[name] = 100
            elif unit == "比例小数":
                scales[name] = 1
        operands = {side: f"(`{rule[side]}` ÷ {divisor})" if divisor != 1 else f"`{rule[side]}`"
                    for side, divisor in zip(("left", "right"), divisors)}
        rendered = re.sub(r"left|right", lambda token: operands[token.group()], formula)
        declaration = {**rule, "formula": rendered, "unit": unit, "input_units": dict(zip((left, right), from_units)),
                       "valid": sum(value is not None for value in values),
                       "unknown": sum(map(len, absent.values())), "reasons": {why: len(rows) for why, rows in absent.items()}}
        evidence = {"unknown_input_rows": absent}
        if op in DIVISION:
            declaration["denominator_column"] = right
            denominators = [value if _types.finite_number(value) else None for value in columns[right]]
            if divisors[1] != 1:
                denominators = [_types.numeric_total([value], divisors[1]) if value is not None else None
                                for value in denominators]
            if op == "relative_change":
                denominators = [abs(value) if value is not None else None for value in denominators]
            evidence["denominator_values"] = denominators
        descriptions.append(declaration)
        effects[name] = evidence
        limits.extend(f"{name}：{why}（{len(rows)} 行）" for why, rows in absent.items())
    result.attrs.update(column_types=types, column_units=output_units, rate_scales=scales)
    _transform.inherit_groups(adopted, result, derived=descriptions)
    result.attrs["metric_basis"] = {"source": adopted["ref"], "grain": "input_row",
                                    "measures": [{k: d[k] for k in ("name", "op", "left", "right", "formula", "unit")}
                                                 for d in descriptions], "window": frame.attrs.get("window")}
    _transform.inherit_measure_sources(adopted, result, (
        (rule["name"], [rule["left"], rule["right"]]) for rule in rules))
    stats = {"input_rows": len(frame), "output_rows": len(result), "formulas": descriptions,
             "window": frame.attrs.get("window"), "limits": limits}
    return result, stats, {"input_ref": adopted["ref"], "columns": effects, "window": stats["window"]}
