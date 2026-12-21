"""Compare groups over common closed windows. Unit labels are checked before splitting."""
from datetime import date

import pandas as pd

from data_kratos.analysis import _period_detail, _reshape, _transform, _types
from data_kratos.analysis._observations import identities, unit_evidence
from data_kratos.analysis._table_args import SAVE_PARAMS, column_id, column_ids, save_options, single_table
from data_kratos.contracts.errors import Invalid

ID = "compare.groups@1"
PARAMS = {
    **{k: v for k, v in _period_detail.PARAMS.items() if k not in ("metrics", "period_b_incomplete")},
    "group_by": {"type": "array", "required": True, "description": "完整分组键列表，保留未知组"},
    "source_unit_columns": {"type": "object", "description": "sum 时从度量列ID到单位列ID的映射，核两期全范围"},
    "formula_unit_columns": {"type": "object", "description": "比率约分时分子和分母原列ID各映射其单位列ID"},
    **SAVE_PARAMS,
}


def validate(args, frames):
    name, frame = single_table(args, frames, PARAMS.keys())
    groups = column_ids(args.get("group_by"), frame, ["args", "group_by"])
    base = _period_detail.validate({k: v for k, v in args.items() if k in _period_detail.PARAMS}, frames)
    operands = {args["metric_column"]}
    parameter = "source_unit_columns"
    if "denominator_column" in args:
        operands.add(args["denominator_column"])
        parameter = "formula_unit_columns"
    for key in ("source_unit_columns", "formula_unit_columns"):
        if key not in args:
            continue
        mapping = args[key]
        if key != parameter or not isinstance(mapping, dict) or set(mapping) != operands:
            raise Invalid("单位映射必须绑定本次公式的真实操作列", ["args", key])
        for col in mapping.values():
            column_id(col, frame, ["args", key])
            if col in operands:
                raise Invalid("单位列不能代用数值列", ["args", key])
    return {**args, **base, "group_by": groups, "input": name, **save_options(args)}


def compare(args, frame, adopted):
    zone = _period_detail._zone(args["timezone"]) if "timezone" in args else None
    stamps = _period_detail._timestamps(frame[args["date_column"]], zone)
    windows = [tuple(date.fromisoformat(args[key][k]) for k in ("start", "end"))
               for key in _period_detail.PERIOD_KEYS]
    positions = [set(_period_detail._window(w, stamps, frame, None)[2]) for w in windows]
    included = positions[0] | positions[1]
    group_columns = [identities(frame, col) for col in args["group_by"]]
    groups = {}
    for i in sorted(included):
        groups.setdefault(tuple(column[i] for column in group_columns), []).append(i)
    units = _transform.units_for(frame, adopted)
    issue = None
    mapping = args.get("source_unit_columns") or args.get("formula_unit_columns", {})
    for metric, label in mapping.items():
        unit, issue = unit_evidence(frame, adopted, metric, label, included)
        if issue:
            break
        units[metric] = unit
    name, denom = args["metric_column"], args.get("denominator_column")
    if denom and mapping and not issue and units[name] != units[denom]:
        issue = "公式两端标签不同，不能约分"
    unit = (None if issue else "无量纲" if denom and mapping else
            units.get(name) if not denom else None)
    labels = [f"key_{i+1}" for i in range(len(group_columns))]
    fields = ["rows", "valid", "numerator", "denominator", "value"]
    columns = [*labels, *(s+"_"+f for s in ("a", "b") for f in fields), "difference", "relative_change"]
    _reshape._limit(len(groups), len(columns))
    records, effects = [], []
    for key, members in groups.items():
        row = [_types.preview_value(v) for _, v in key]
        details, values = [], []
        for period in positions:
            selected = [i for i in members if i in period]
            window = _period_detail._window_metric({"rows": len(selected)}, frame.iloc[selected], args)
            value = None if issue else window["value"]
            numerator = window["metric"]["sum"]
            denominator = None
            if denom:
                numerator, denominator = window["numerator_sum"], window["denominator_sum"]
            row.extend([len(selected), window.get("paired_rows", window["metric"]["valid"]),
                        None if issue else numerator, None if issue else denominator, value])
            details.append({"input_rows": [i+1 for i in selected], "scope": window["value_scope"] if not issue else "unknown",
                            "reason": issue or window["value_unknown"]})
            values.append(value)
        a, b = values
        change = _types.numeric_total([b, -a]) if None not in values else None
        relative = _period_detail._finite(change/abs(a)) if a and change is not None else None
        records.append([*row, change, relative])
        effects.append(dict(a=details[0], b=details[1]))
    formula = f"SUM({name})" + (f" / SUM({denom})" if denom else "")
    scope = (f"按 {', '.join(args['group_by'])} 原值分组，A {windows[0][0]} 至 {windows[0][1]}，"
             f"B {windows[1][0]} 至 {windows[1][1]}，含首尾。重叠记录分别计入，空组不补零。"
             f"每期 {formula}，差值 B−A，相对变化 (B−A)/|A|，零基期未知。")
    scope += (f"比率范围 {args.get('ratio_scope', 'full')}，零分母未知。" if denom else "缺值时仅比较有效值小计。")
    if issue:
        scope += issue + "，仅提供覆盖数。"
    table = pd.DataFrame(records, columns=columns, dtype=object)
    if unit:
        table.attrs["column_units"] = dict.fromkeys(["a_value", "b_value", "difference"], unit)
    stats = dict(input_rows=len(frame), output_rows=len(records), group_by=args["group_by"],
                 overlap=len(positions[0] & positions[1]), unit=unit, limits=[scope],
                 calculations=[dict(label="组内两期比较", formula=scope, unit=unit)])
    return table, stats, dict(source=adopted["ref"], groups=effects,
                              outside=[i+1 for i,t in enumerate(stamps) if t is not None and i not in included],
                              invalid=[i+1 for i,t in enumerate(stamps) if t is None])
