"""按单个已绑定表的原列执行一层算术派生。"""

from __future__ import annotations

from fractions import Fraction

import pandas as pd

from data_kratos.analysis import _transform, _types
from data_kratos.analysis._table_args import column_id, single_table
from data_kratos.contracts.errors import Invalid

FORMULAS = {
    "difference": ("left - right", lambda left, right: left - right),
    "ratio": ("left / right", lambda left, right: left / right),
    "percentage": ("left / right × 100", lambda left, right: left / right * 100),
    "relative_change": ("(left - right) / abs(right) × 100", lambda left, right: (left - right) / abs(right) * 100),
    "percentage_points": ("(left - right) × 100（两列为比例小数）", lambda left, right: (left - right) * 100),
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
            column_id(rule[side], frame, path + [side])
    return {"input": name, "formulas": rules}


def _unit(op, left, right):
    if op in ("percentage", "relative_change"):
        return "%"
    if op == "percentage_points":
        return "百分点"
    if not left or not right:
        return None
    if op == "product":
        return f"{left}×{right}"
    if op == "ratio":
        return "无量纲" if left == right else f"{left}/{right}"
    return left if left == right else None


def _calculate(compute, left, right):
    # 用十进制文本恢复比例字面量，0.90 与 0.80 的差可准确表示为 10 个百分点。
    try:
        value = compute(Fraction(str(left)), Fraction(str(right)))
        result = int(value) if value.denominator == 1 else float(value)
    except (OverflowError, ValueError):
        return None
    return result if _types.finite_number(result) else None


def derive(args, frame, adopted):
    result = frame.copy()
    types = dict(frame.attrs.get("column_types", {}))
    source_units = _transform.units_for(frame, adopted)
    output_units = dict(source_units)
    descriptions, effects, limits = [], {}, []
    rules = args["formulas"]
    incoming = {rule[side] for rule in rules for side in ("left", "right")}
    columns = {name: _types.normalized_values(frame[name]) for name in incoming}
    for rule in rules:
        op, name, left, right = (rule[key] for key in ("op", "name", "left", "right"))
        formula, compute = FORMULAS[op]
        from_units = [source_units.get(col) for col in (left, right)]
        compatible_units = op not in COMMENSURATE or None in from_units or from_units[0] == from_units[1]
        unit = _unit(op, *from_units) if compatible_units else None
        values, absent = [], {}
        for row, (first, second) in enumerate(zip(columns[left], columns[right], strict=True), 1):
            value, reason = None, None
            if not compatible_units:
                reason = "两个输入列的已确认单位不一致"
            elif first is None or second is None:
                reason = "输入列含缺失"
            elif not (_types.finite_number(first) and _types.finite_number(second)):
                reason = "输入列存在非数值或非有限值"
            elif op in DIVISION and second == 0:
                reason = "分母为零"
            else:
                value = _calculate(compute, first, second)
                if value is None:
                    reason = "派生结果超出有限数值范围"
            if reason:
                absent.setdefault(reason, []).append(row)
            values.append(value)
        result[name] = pd.Series(values, index=result.index, dtype=object)
        types[name] = "numeric"
        if unit:
            output_units[name] = unit
        declaration = {**rule, "formula": formula, "unit": unit, "input_units": dict(zip((left, right), from_units)),
                       "valid": sum(value is not None for value in values),
                       "unknown": sum(map(len, absent.values())), "reasons": {why: len(rows) for why, rows in absent.items()}}
        evidence = {"unknown_input_rows": absent}
        if op in DIVISION:
            declaration["denominator_column"] = right
            denominators = [value if _types.finite_number(value) else None for value in columns[right]]
            if op == "relative_change":
                denominators = [abs(value) if value is not None else None for value in denominators]
            evidence["denominator_values"] = denominators
        descriptions.append(declaration)
        effects[name] = evidence
        limits.extend(f"{name}：{why}（{len(rows)} 行）" for why, rows in absent.items())
    result.attrs.update(column_types=types, column_units=output_units)
    stats = {"input_rows": len(frame), "output_rows": len(result), "formulas": descriptions,
             "window": frame.attrs.get("window"), "limits": limits}
    return result, stats, {"input_ref": adopted["ref"], "columns": effects, "window": stats["window"]}
