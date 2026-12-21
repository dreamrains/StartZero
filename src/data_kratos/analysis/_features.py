"""Row-preserving conditional, calendar and interval features. No expression evaluation."""
from bisect import bisect_right
from datetime import datetime
import json

import pandas as pd

from data_kratos.analysis import _period_detail, _reshape, _transform, _types
from data_kratos.analysis._table_args import SAVE_PARAMS, column_id, save_options, single_table
from data_kratos.contracts.errors import Invalid

ID = "derive.features@1"
PARAMS = {
    "input": {"type": "string", "required": True},
    "formulas": {"type": "array", "required": True, "items": {"type": "object"},
                 "description": "每项 name 为新列。op=if 给 where:{column,operator:eq/ne/lt/le/gt/ge,value}"
                 "（可用 all/any 数组组合），then 和 else 各给 {column:原列} 或 {value:常量}。"
                 "已知比例同尺度保留，尺度不同转比例小数。与已知比例混用的未明非零值按未知。"
                 "op=bin 给 column、递增 cuts、比切点多一个的 labels，左闭右开。"
                 "op=date 给 column 和 part=day/month/year/weekday（周一为1）。"
                 "op=relative_day 给记录时点 column 和同一行事件时点 event，默认 basis=calendar 算自然日差。"
                 "elapsed 算实际间隔天数，order 给先后 -1/0/1，时点粒度不足时保留未知。"
                 "可给 label 列及 before、since 两个原值，按所选口径核负值与非负值标签，不改原分组。"},
    **SAVE_PARAMS,
}


def validate(args, frames):
    name, frame = single_table(args, frames, PARAMS.keys())
    rules = args.get("formulas")
    if not isinstance(rules, list) or not rules:
        raise Invalid("请指定派生列", ["args", "formulas"])
    _reshape._limit(len(frame), len(frame.columns)+len(rules))
    names = set(frame.columns)
    for i, rule in enumerate(rules):
        path = ["args", "formulas", i]
        output = rule.get("name") if isinstance(rule, dict) else None
        if not isinstance(output, str) or not output.strip() or output in names:
            raise Invalid("新列名须非空且唯一", path)
        names.add(output)
        op = rule.get("op")
        if op not in ("if", "date", "bin", "relative_day"):
            raise Invalid("每项公式须指定 op，取 if、date、relative_day 或 bin", path + ["op"])
        fields = set(rule) - {"op", "name"}
        if op == "if":
            expected = {"where", "then", "else"}
            if fields != expected:
                issues = []
                if missing := sorted(expected - fields):
                    issues.append("缺少 " + "、".join(missing))
                if extra := sorted(fields - expected):
                    issues.append("多出 " + "、".join(extra))
                raise Invalid("条件公式" + "，".join(issues) + "。判断列放在 where 内。"
                              'then 和 else 分别给 {"column":"列名"} 或 {"value":常量}，明确留空用 {"value":null}。', path)
            _transform._validate_condition(rule["where"], frame, {c: c for c in frame}, path)
            for side in ["then", "else"]:
                branch = rule[side]
                if isinstance(branch, dict) and set(branch) == {"column"}:
                    column_id(branch["column"], frame, path + [side])
                elif not (isinstance(branch, dict) and set(branch) == {"value"} and
                          (branch["value"] is None or _types.scalar_kind(branch["value"]))):
                    raise Invalid("条件分支须给 column 或 value", path + [side])
        elif op == "relative_day":
            if rule.get("basis", "calendar") not in ("calendar", "elapsed", "order"):
                raise Invalid("basis 可用 calendar、elapsed 或 order", path + ["basis"])
            if fields - {"basis"} not in ({"column", "event"}, {"column", "event", "label", "before", "since"}):
                raise Invalid("给 column 和 event，核标签须同时给 label、before、since", path)
            for k in ("column", "event", "label"):
                if k in rule:
                    column_id(rule[k], frame, path + [k])
            if "label" in rule:
                a, b = (_types.scalar_key(rule[k]) for k in ("before", "since"))
                if not a[0] or not b[0] or a == b:
                    raise Invalid("请指定两个不同的已知标签", path)
        elif op == "date" and fields == {"column", "part"} and rule["part"] in ("day", "month", "year", "weekday"):
            column_id(rule["column"], frame, path)
        elif op == "bin" and fields == {"column", "cuts", "labels"}:
            column_id(rule["column"], frame, path)
            cuts, labels = rule["cuts"], rule["labels"]
            if not (isinstance(cuts, list) and cuts and all(map(_types.finite_number, cuts))
                    and cuts == sorted(set(cuts)) and isinstance(labels, list) and len(labels) == len(cuts)+1
                    and all(isinstance(v, str) and v.strip() for v in labels) and len(set(labels)) == len(labels)):
                raise Invalid("切点须严格递增，每个区间各给一个不同标签", path)
        else:
            raise Invalid("请按 if、date 或 bin 的参数声明公式", path)
    return {"input": name, "formulas": rules, **save_options(args)}


def _condition_inputs(rule):
    columns = sorted(_transform._condition_columns(rule["where"]))
    columns.extend(rule[k]["column"] for k in ("then", "else") if "column" in rule[k])
    return list(dict.fromkeys(columns))


def _values(rule, frame, units):
    op = rule["op"]
    if op == "if":
        branches = [rule[k] for k in ("then", "else")]
        data = {c: _types.normalized_values(frame[c]) for c in _condition_inputs(rule)}
        predicate = _transform._predicate(rule["where"], data)
        values, hits, unknown = [], [], []
        known = [units.get(b.get("column")) for b in branches if b.get("value", 0) not in (0, None)
                 or "column" in b]
        unit = known[0] if len(set(known)) == 1 else None
        scales = frame.attrs.get("rate_scales", {})
        branch_scales = [scales.get(b.get("column")) for b in branches]
        scale_set = set(branch_scales) - {None}
        scale = min(scale_set, default=None)  # Mixed percentage and fraction inputs use fractions.
        evidence = {"true_rows": hits, "undecided_rows": unknown}
        if scale:
            if set(known) - {None, "%", "％", "比例小数", "无量纲"}:
                raise Invalid("条件两端已知单位不一致", ["args", "formulas"])
            unit = "%" if scale == 100 else "比例小数"
            evidence["rate_scale"] = scale
            if len(scale_set) > 1:
                evidence["percent_column"] = branches[branch_scales.index(100)]["column"]
        elif len(set(known) - {None}) > 1:
            raise Invalid("条件两端已知单位不一致", ["args", "formulas"])
        for i in range(len(frame)):
            match = predicate(i)
            if match is None:
                unknown.append(i+1)
                values.append(None)
                continue
            if match:
                hits.append(i+1)
            index = 0 if match else 1
            branch = branches[index]
            value = data[branch["column"]][i] if "column" in branch else branch["value"]
            if value is None and "column" in branch:
                evidence.setdefault("missing_by_column", {}).setdefault(branch["column"], []).append(i+1)
            if scale and value is not None:
                if not branch_scales[index] and not (_types.finite_number(value) and value == 0):
                    evidence.setdefault("unscaled_rows", []).append(i+1)
                    value = None
                elif branch_scales[index] == 100 and scale == 1:
                    value = _types.numeric_total([value], 100)
            values.append(value)
        return values, unit, evidence
    column = frame[rule["column"]]
    if op == "relative_day":
        stamps = _period_detail._timestamps(pd.concat([column, frame[rule["event"]]]), None)
        basis = rule.get("basis", "calendar")
        days, audit = [], {}
        date_only = frame.attrs.get("date_only_rows", {})
        imprecise = {i for c in (rule["column"], rule["event"]) for i in date_only.get(c, ())}
        def timed(v):
            return isinstance(v, datetime) or (isinstance(v, str) and ":" in v)
        for i, (d, e) in enumerate(zip(stamps[:len(frame)], stamps[len(frame):], strict=True)):
            if d is None or e is None:
                days.append(None)
                continue
            delta = (d.date() - e.date()).days
            if basis == "calendar":
                days.append(delta)
                continue
            if i + 1 not in imprecise and timed(column.iloc[i]) and timed(frame[rule["event"]].iloc[i]):
                seconds = (d - e).total_seconds()
                if seconds == 0:
                    audit.setdefault("simultaneous", []).append(i + 1)
                days.append(seconds / 86400 if basis == "elapsed" else (seconds > 0) - (seconds < 0))
            elif basis == "order" and delta:
                days.append(1 if delta > 0 else -1)
            else:
                days.append(None)
                audit.setdefault("insufficient_precision", []).append(i + 1)
        if "label" in rule:
            audit.update(mismatched=[], unchecked=[])
            for i, (day, label) in enumerate(zip(days, _types.normalized_values(frame[rule["label"]]), strict=True), 1):
                if day is None or not _types.scalar_kind(label):
                    audit["unchecked"].append(i)
                elif _types.scalar_key(label) != _types.scalar_key(rule["before" if day < 0 else "since"]):
                    audit["mismatched"].append(i)
        return days, None if basis == "order" else "天", audit
    if op == "date":
        part = rule["part"]
        def extract(stamp):
            if stamp is None:
                return None
            if part == "weekday":
                return stamp.isoweekday()
            return stamp.date().isoformat()[:{"day": 10, "month": 7, "year": 4}[part]]
        return [extract(s) for s in _period_detail._timestamps(column, None)], None, {}
    return [rule["labels"][bisect_right(rule["cuts"], v)] if _types.finite_number(v) else None
            for v in _types.normalized_values(column)], None, {}


def derive(args, frame, adopted):
    out = frame.copy()
    units = _transform.units_for(frame, adopted)
    types = dict(frame.attrs.get("column_types", {}))
    details, effects, measures = [], {}, []
    rules = args["formulas"]
    scope = ["逐行保留原列和顺序"]
    if any(r["op"] == "if" for r in rules):
        scope.append("条件未知不命中任一分支")
    if any(r["op"] == "bin" for r in rules):
        scope.append("分箱左闭右开")
    if any(r.get("part") == "weekday" for r in rules):
        scope.append("星期从周一算起")
    limits = ["，".join(scope) + "。"]
    for rule in rules:
        name = rule["name"]
        values, unit, evidence = _values(rule, frame, units)
        out[name] = pd.Series(values, index=frame.index, dtype=object)
        if unit:
            units[name] = unit
        if {_types.scalar_kind(v) for v in values if v is not None} == {"numeric"}:
            types[name] = "numeric"
        missing = [i for i, v in enumerate(values, 1) if v is None]
        effects[name] = {**evidence, "unknown_rows": missing}
        formula = json.dumps({k: v for k, v in rule.items() if k != "name"}, ensure_ascii=False)
        if rule["op"] == "if":
            yes, undecided = len(evidence["true_rows"]), len(evidence["undecided_rows"])
            formula += f"（条件成立 {yes} 行，不成立 {len(values)-yes-undecided} 行，无法判定 {undecided} 行）"
            if scale := evidence.get("rate_scale"):
                out.attrs.setdefault("rate_scales", {})[name] = scale
            if percent := evidence.get("percent_column"):
                formula += f"；选取 `{percent}` 时 ÷ 100，统一为比例小数"
            if gaps := evidence.get("unscaled_rows"):
                note = f"{name} 有 {len(gaps)} 行选中值尺度未明，按未知处理"
                limits.append(note)
                formula += f"；{note}"
        if rule["op"] == "bin":
            formula += "（左闭右开）"
        measures.append({**rule, "formula": formula, "unit": unit} if "rate_scale" in evidence else rule)
        details.append(dict(name=name, formula=formula, unit=unit, valid=len(values)-len(missing)))
        if rule["op"] == "relative_day":
            known = [v for v in values if v is not None]
            basis = rule.get("basis", "calendar")
            if basis != "order":
                details[-1].update(min_day=min(known, default=None), max_day=max(known, default=None))
            details[-1].update(basis=basis, **{k: len(v) for k, v in evidence.items()})
            note = {"calendar": "记录日减事件日，当日为 0。", "elapsed": "记录时点减事件时点，按 24 小时折天。",
                    "order": "记录在事件前、同时、后分别为 -1、0、1。"}[basis]
            limits.append(note + "原标签未改。观察范围不证明采集截止或窗口完整，末次记录只能作假设代理。")
        if rule["op"] == "if":
            details[-1].update(true_count=yes, false_count=len(values)-yes-undecided, undecided=undecided)
    _transform.inherit_groups(adopted, out, derived=details)
    out.attrs.update(column_types=types, column_units=units, metric_basis={
        "source": adopted["ref"], "grain": "input_row", "measures": measures, "window": frame.attrs.get("window")})
    # Keys identify groups, not metric inputs. Branch membership stays in effects.
    keys = set(out.attrs.get("row_basis", {}).get("group_by", ()))
    _transform.inherit_measure_sources(adopted, out, (
        (rule["name"], [c for c in _condition_inputs(rule) if c not in keys])
        for rule in rules if rule["op"] == "if"))
    return out, dict(input_rows=len(frame), output_rows=len(out), formulas=details,
                     limits=limits), effects
