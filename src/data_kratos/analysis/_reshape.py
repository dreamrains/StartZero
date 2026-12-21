"""Calendar buckets and explicit table reshaping. Row positions refer to the immediate input."""
from calendar import monthrange
from datetime import timedelta

import pandas as pd

from data_kratos.analysis import _aggregate, _period_detail, _transform, _types, _worker
from data_kratos.analysis._table_args import SAVE_PARAMS, column_id, column_ids, save_options, single_table
from data_kratos.contracts.errors import Invalid

RESAMPLE = "resample.calendar@1"
RESHAPE = "reshape.table@1"
FREQUENCIES = ("day", "week", "month", "quarter", "year")
OPS = ("SUM", "SIZE", "COUNT", "NUNIQUE")
CALENDAR = {
    "input": {"type": "string", "required": True},
    "date_column": {"type": "string", "required": True},
    "frequency": {"type": "string", "required": True, "enum": list(FREQUENCIES)},
    "op": {"type": "string", "required": True, "enum": list(OPS)},
    "value": {"type": "string", "description": "除 SIZE 外须指定值列"},
    **SAVE_PARAMS,
}
SHAPE = {
    "input": {"type": "string", "required": True},
    "operation": {"type": "string", "required": True, "enum": ["pivot", "melt"]},
    "index": {"type": "array", "required": True, "description": "行标识列 ID 列表"},
    "key": {"type": "string", "required": True, "description": "透视的列键，或展开后承载原列名的新列"},
    "value": {"type": "string", "required": True, "description": "透视的值列，或展开后的新值列"},
    "op": {"type": "string", "enum": list(OPS), "description": "仅透视，重复键必须明确聚合"},
    "columns": {"type": "array", "description": "仅展开，逐项指定要转为行的列 ID"},
    **SAVE_PARAMS,
}


def validate_calendar(args, frames):
    name, frame = single_table(args, frames, CALENDAR.keys())
    column_id(args.get("date_column"), frame, ["args", "date_column"])
    if args.get("frequency") not in FREQUENCIES:
        raise Invalid("请选择日、周、月、季或年", ["args", "frequency"])
    if args.get("op") not in OPS:
        raise Invalid("须声明 SUM、SIZE、COUNT 或 NUNIQUE", ["args", "op"])
    if args["op"] != "SIZE":
        value = column_id(args.get("value"), frame, ["args", "value"])
        _aggregate._scalar_column(frame[value], ["args", "value"], allow_nonfinite=args["op"] == "SUM")
    elif "value" in args:
        raise Invalid("SIZE 计行，不接收值列", ["args", "value"])
    return {**args, "input": name, **save_options(args)}


def validate_shape(args, frames):
    name, frame = single_table(args, frames, SHAPE.keys())
    index = column_ids(args.get("index"), frame, ["args", "index"])
    for col in index:
        _aggregate._scalar_column(frame[col], ["args", "index"])
    key, value = args.get("key"), args.get("value")
    if not all(isinstance(c, str) and c.strip() and c not in index for c in (key, value)) or key == value:
        raise Invalid("键、值和行标识列须各不相同且非空", ["args", "key"])
    if args.get("operation") == "pivot":
        if "columns" in args or ("op" in args and args["op"] not in OPS):
            raise Invalid("透视可指定聚合 op，不接受展开列列表", ["args"])
        for role in ("key", "value"):
            col = column_id(args[role], frame, ["args", role])
            _aggregate._scalar_column(frame[col], ["args", role])
    elif args.get("operation") == "melt":
        cols = column_ids(args.get("columns"), frame, ["args", "columns"])
        if set(index).intersection(cols) or "op" in args:
            raise Invalid("展开列不得包含行标识，不接受聚合", ["args", "columns"])
        for col in cols:
            _aggregate._scalar_column(frame[col], ["args", "columns"])
    else:
        raise Invalid("请选择 pivot 或 melt", ["args", "operation"])
    return {**args, "input": name, **save_options(args)}


def _bounds(day, frequency):
    if frequency in ("day", "week", "month"):
        return _aggregate._calendar_bounds(day, {"period": frequency})
    months = 3 if frequency == "quarter" else 12
    first = 1 + (day.month - 1) // months * months
    last = first + months - 1
    return day.replace(month=first, day=1), day.replace(month=last, day=monthrange(day.year, last)[1])


def _measure(op, values):
    if op == "SIZE":
        return len(values), dict(valid=len(values), missing=0, excluded=0)
    if not op:
        return values[0], dict(valid=int(values[0] is not None), missing=int(values[0] is None), excluded=0)
    return _aggregate._metric({"op": op}, values)


def _limit(rows, width):
    if rows * width > _worker.MAX_CELLS:
        raise Invalid(f"输出超过 {_worker.MAX_CELLS} 个单元格，请先筛选或缩小范围", ["args"])


def resample(args, frame, adopted):
    date_col, freq, op = args["date_column"], args["frequency"], args["op"]
    dates = _types.normalized_values(frame[date_col])
    stamps = _period_detail._timestamps(dates, None)
    buckets, missing, invalid = {}, [], []
    for pos, stamp in enumerate(stamps, 1):
        if stamp is None:
            (missing if dates[pos - 1] is None else invalid).append(pos)
        else:
            buckets.setdefault(stamp.date(), []).append(pos)
    if not buckets:
        raise Invalid(f"没有有效日期，缺失 {len(missing)} 行，坏日期 {len(invalid)} 行", ["args", "date_column"])
    values = _types.normalized_values(frame[args["value"]]) if op != "SIZE" else dates
    first, last = min(buckets), max(buckets)
    days = iter(sorted(buckets))
    day = next(days)
    start, end = _bounds(first, freq)
    rows, groups = [], []
    columns = ["start", "end", "rows", "valid", "missing", "excluded", "value"]
    while True:
        _limit(len(rows) + 1, len(columns))
        members = []
        while day is not None and day <= end:
            members.extend(buckets[day])
            day = next(days, None)
        result, counts = _measure(op, [values[i - 1] for i in members])
        rows.append([start.isoformat(), end.isoformat(), len(members), counts["valid"],
                     counts["missing"], counts["excluded"], result])
        groups.append({"start": rows[-1][0], "end": rows[-1][1], "input_rows": members, **counts})
        if end >= last:
            break
        start, end = _bounds(end + timedelta(days=1), freq)
    table = pd.DataFrame(rows, columns=columns, dtype=object)
    unit = _transform.units_for(frame, adopted).get(args.get("value")) if op == "SUM" else None
    table.attrs["column_units"] = {"value": unit} if unit else {}
    formula = f"{op}({args.get('value', '*')})"
    empty = sum(r[2] == 0 for r in rows)
    table.attrs["row_basis"] = {"group_by": ["start"], "calendar": {"column": "start", "period": freq},
                                "measures": [dict(name="value", formula=formula), dict(name="rows", formula="SIZE(*)")],
                                "coverage": {"included_dates": [str(first), str(last)], "empty_buckets": empty}}
    scope = (f"{freq} · {formula}，实际 {first} 至 {last}，缺日期 {len(missing)} 行，坏日期 {len(invalid)} 行。"
             "按自然边界含两端，周一至周日。SUM 只合计有限值，无有效值为未知，边界桶不代表完整采集。"
             f"共 {len(rows)} 个日历桶，其中 {empty} 个无输入行。补出的空桶不代表源中有记录或业务量为零。")
    stats = dict(input_rows=len(frame), output_rows=len(rows), first=str(first), last=str(last),
                 missing_dates=len(missing), invalid_dates=len(invalid), empty_buckets=empty, formula=formula, unit=unit,
                 valid=sum(r[3] for r in rows), limits=[scope])
    return table, stats, dict(source=adopted["ref"], missing_rows=missing, invalid_rows=invalid, buckets=groups)


def reshape(args, frame, adopted):
    keys, key, value = args["index"], args["key"], args["value"]
    units = _transform.units_for(frame, adopted)
    output_units = {k: units[k] for k in keys if k in units}
    effects = {"source": adopted["ref"], "index": keys}
    data = {c: _types.normalized_values(frame[c]) for c in dict.fromkeys(keys + args.get("columns", [key, value]))}
    rows = []
    if args["operation"] == "melt":
        cols = args["columns"]
        _limit(len(frame) * len(cols), len(keys) + 2)
        for pos in range(len(frame)):
            index = [data[k][pos] for k in keys]
            rows.extend([*index, col, data[col][pos]] for col in cols)
        declared = {units.get(c) for c in cols}
        if len(declared) == 1 and None not in declared:
            output_units[value] = declared.pop()
        table = pd.DataFrame(rows, columns=[*keys, key, value], dtype=object)
        effects.update(column_order=cols, units={c: units[c] for c in cols if c in units},
                       row_mapping="按原行顺序，每行按 column_order 依次展开，保留空值")
        scope = f"每个输入行展开为 {len(cols)} 行，保留空值。"
        if len(declared) > 1:
            scope += "各列单位不同或未知，须按原列区分，不可直接加总。"
    else:
        groups, headings, cells = {}, {}, {}
        for pos, label in enumerate(data[key]):
            heading = str(_types.preview_value(label))
            identity = _types.scalar_key(label)
            if (label is None or not heading.strip() or heading in keys
                    or headings.setdefault(heading, identity) != identity):
                raise Invalid("列键为空或转为列名后重名，请先处理列键", ["args", "key"])
            index = tuple(_types.scalar_key(data[k][pos]) for k in keys)
            row = groups.setdefault(index, len(groups))
            cells.setdefault((row, heading), []).append(pos + 1)
        _limit(len(groups), len(keys) + len(headings))
        duplicate = sum(len(m) > 1 for m in cells.values())
        op = args.get("op")
        if duplicate and not op:
            raise Invalid(f"{duplicate} 格含多行，须先明确聚合口径", ["args", "op"])
        for index, i in groups.items():
            row = [v for _, v in index] + [None] * len(headings)
            rows.append(row)
        positions = {h: i for i, h in enumerate(headings, len(keys))}
        effects["cells"] = []
        for (row, heading), members in cells.items():
            result, counts = _measure(op, [data[value][i - 1] for i in members])
            rows[row][positions[heading]] = result
            effects["cells"].append(dict(row=row + 1, column=heading, input_rows=members, **counts))
        effects["column_keys"] = {h: _types.preview_value(v) for h, (_, v) in headings.items()}
        table = pd.DataFrame(rows, columns=[*keys, *headings], dtype=object)
        if value in units and op in (None, "SUM"):
            output_units.update(dict.fromkeys(headings, units[value]))
        unobserved = len(groups) * len(headings) - len(cells)
        all_missing = sum(all(data[value][i - 1] is None for i in positions) for positions in cells.values())
        effects.update(unobserved_cells=unobserved, all_missing_cells=all_missing)
        scope = (f"透视 {value}，{op or '原值'}。{unobserved} 格无对应行，保留未知；"
                 f"{all_missing} 格有行但值列全空。{duplicate} 格含重复键。"
                 + ("展开时无对应行的格也会生成空值行，原成员见透视依据。" if unobserved else "")
                 + ("聚合后不能还原逐行原值。" if duplicate or op in ("COUNT", "SIZE", "NUNIQUE") else ""))
    table.attrs["column_units"] = output_units
    stats = dict(input_rows=len(frame), output_rows=len(rows), output_columns=list(table.columns), limits=[scope])
    return table, stats, effects
