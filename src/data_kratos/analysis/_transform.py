"""有序的单表筛选、排序、选列和重命名。"""

from __future__ import annotations

import operator
from datetime import date, datetime, time

from data_kratos.analysis import _types
from data_kratos.analysis._table_args import column_id, column_ids, single_table
from data_kratos.contracts.errors import Invalid

COMPARE = {"eq": operator.eq, "ne": operator.ne, "lt": operator.lt, "le": operator.le, "gt": operator.gt, "ge": operator.ge}
NULL_TESTS = ("is_null", "is_not_null")


def validate(args, frames):
    name, frame = single_table(args, frames, {"steps"})
    steps = args.get("steps")
    if not isinstance(steps, list) or not steps:
        raise Invalid("须按要求顺序声明至少一个步骤", ["args", "steps"])
    origins = {col: col for col in frame.columns}
    rules = []
    filtered = False
    for index, step in enumerate(steps):
        path = ["args", "steps", index]
        if not isinstance(step, dict):
            raise Invalid("变换步骤须为对象", path)
        op = step.get("op")
        if op == "filter" and set(step) == {"op", "where"}:
            _validate_condition(step["where"], frame, origins, path + ["where"])
            filtered = True
        elif op == "distinct_rows" and set(step) == {"op"}:
            if len(origins) != len(frame.columns):
                raise Invalid("整行去重须在删除任何输入列之前执行", path)
        elif op == "sort" and "keys" in step and not set(step) - {"op", "keys", "limit", "ties"}:
            if "limit" in step and (type(step["limit"]) is not int or step["limit"] < 1):
                raise Invalid("前 N 行须给正整数 limit", path + ["limit"])
            if "ties" in step and ("limit" not in step or type(step["ties"]) is not bool):
                raise Invalid("ties 须与 limit 同用且为布尔值", path + ["ties"])
            step = {**step, "keys": order_rules(step["keys"], origins, path + ["keys"])}
            if not filtered:
                for rule in step["keys"]:
                    check_sort(frame[origins[rule["column"]]], path + ["keys", rule["column"]])
        elif op == "select" and set(step) == {"op", "columns"}:
            columns = column_ids(step["columns"], origins, path + ["columns"])
            origins = {col: origins[col] for col in columns}
        elif op == "rename" and set(step) == {"op", "columns"}:
            origins = _renamed(origins, step["columns"], path + ["columns"])
        else:
            raise Invalid("步骤须为 filter、sort、distinct_rows、select 或 rename，并声明各自参数", path)
        rules.append(step)
    return {"input": name, "steps": rules}


def _renamed(origins, names, path):
    if not isinstance(names, dict) or not names:
        raise Invalid("重命名须声明原列 ID 到新列 ID 的映射", path)
    for column, target in names.items():
        column_id(column, origins, path + [column])
        if not isinstance(target, str) or not target.strip():
            raise Invalid("新列 ID 须为非空字符串", path + [column])
    new_names = [names.get(col, col) for col in origins]
    if len(set(new_names)) != len(new_names):
        raise Invalid("重命名导致重复的目标列 ID", path)
    return dict(zip(new_names, origins.values(), strict=True))


def order_rules(keys, available, path):
    if not isinstance(keys, list) or not keys:
        raise Invalid("排序须声明至少一个排序列", path)
    normalized = []
    for index, key in enumerate(keys):
        here = path + [index]
        if not isinstance(key, dict) or set(key) - {"column", "direction", "nulls"}:
            raise Invalid("排序键须声明 column，并可指定 direction 与 nulls", here)
        column = column_id(key.get("column"), available, here + ["column"])
        direction, nulls = key.get("direction", "asc"), key.get("nulls", "last")
        if direction not in ("asc", "desc"):
            raise Invalid("排序方向须为 asc 或 desc", here + ["direction"])
        if nulls not in ("first", "last"):
            raise Invalid("空值位置须为 first 或 last", here + ["nulls"])
        normalized.append({"column": column, "direction": direction, "nulls": nulls})
    column_ids([rule["column"] for rule in normalized], available, path)
    return normalized


def _kind(value):
    if isinstance(value, datetime) and value.utcoffset() is not None:
        return "datetime_tz"
    return _types.scalar_kind(value)


def _values_kind(values):
    return {_kind(value) for value in values if value is not None}


def _comparable(value):
    if isinstance(value, date) and not isinstance(value, datetime):
        return datetime.combine(value, time.min)
    return value


def _literal(value, kinds):
    if isinstance(value, str) and kinds and kinds <= {"datetime", "datetime_tz"}:
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return value
    return value


def _validate_condition(node, frame, origins, path):
    if not isinstance(node, dict):
        raise Invalid("筛选条件须为对象", path)
    for combinator in ("all", "any"):
        if set(node) == {combinator}:
            children = node[combinator]
            if not isinstance(children, list) or not children:
                raise Invalid("组合条件须含至少一条子条件", path + [combinator])
            for index, child in enumerate(children):
                _validate_condition(child, frame, origins, path + [combinator, index])
            return
    col = column_id(node.get("column"), origins, path + ["column"])
    op = node.get("operator")
    if op in NULL_TESTS and set(node) == {"column", "operator"}:
        return
    if not isinstance(op, str) or op not in COMPARE or set(node) != {"column", "operator", "value"}:
        raise Invalid("比较须声明 eq、ne、lt、le、gt 或 ge 及类型化的值；空值用 is_null 或 is_not_null", path)
    kinds = _values_kind(_types.normalized_values(frame[origins[col]]))
    literal = _literal(node["value"], kinds)
    kind = _kind(literal)
    if kind is None or (kinds and kind not in kinds) or (op not in ("eq", "ne") and kind == "bool"):
        raise Invalid(f"比较值与列 {col!r} 的类型或比较方式不符", path + ["value"])


def check_sort(series, path):
    kinds = _values_kind(_types.normalized_values(series))
    if None in kinds or len(kinds) > 1:
        raise Invalid(f"列 {series.name!r} 有不可直接比较的混合类型，请先清洗或转换", path)


def _predicate(node, columns):
    for combinator in ("all", "any"):
        if combinator in node:
            children = [_predicate(child, columns) for child in node[combinator]]
            decisive, otherwise = (False, True) if combinator == "all" else (True, False)

            def combine(position):
                matches = [child(position) for child in children]
                if decisive in matches:
                    return decisive
                return None if None in matches else otherwise

            return combine
    values = columns[node["column"]]
    op = node["operator"]
    if op == "is_null":
        return lambda position: values[position] is None
    if op == "is_not_null":
        return lambda position: values[position] is not None
    literal = _literal(node["value"], _values_kind(values))
    kind, comparison = _kind(literal), COMPARE[op]

    def compare(position):
        value = values[position]
        if value is None or _kind(value) != kind:
            return None
        return comparison(_comparable(value), _comparable(literal))

    return compare


def sort_table(frame, keys):
    """从低优先级到高优先级稳定排序，各列独立放置空值。"""
    positions = list(range(len(frame)))
    for rule in reversed(keys):
        series = frame[rule["column"]]
        check_sort(series, ["args", "order_by", rule["column"]])
        values = _types.normalized_values(series)
        known = [pos for pos in positions if values[pos] is not None]
        missing = [pos for pos in positions if values[pos] is None]
        known.sort(key=lambda pos: _comparable(values[pos]), reverse=rule["direction"] == "desc")
        positions = missing + known if rule["nulls"] == "first" else known + missing
    return frame.iloc[positions]


def units_for(frame, adopted):
    if "column_units" in frame.attrs:
        units = dict(frame.attrs["column_units"])
    else:
        description = adopted.get("description") or {}
        units = {col: info["unit"] for col, info in description.get("columns", {}).items() if info.get("unit")}
    units.update(adopted.get("unit_basis", {}).get("units", {}))
    for name, scale in frame.attrs.get("rate_scales", {}).items():
        if scale == 1 and name not in frame.attrs.get("rate_exclusions", {}):
            units[name] = "比例小数"
    return units


def project_units(result, frame, units, origins):
    """按真实列映射传递单位与数值尺度，不能从新列名推断。"""
    for key, known in (("column_units", units), ("rate_scales", frame.attrs.get("rate_scales", {}))):
        result.attrs[key] = {col: known[origin] for col, origin in origins.items() if origin in known}


def _condition_columns(node):
    if "column" in node:
        return {node["column"]}
    return {col for children in node.values() for child in children for col in _condition_columns(child)}


def _distinct_rows(result):
    """Only exact whole rows. Keep type tags so True and 1 are not collapsed."""
    first, kept, duplicates = {}, [], []
    columns = [_types.normalized_values(result[col]) for col in result.columns]
    for pos, row in enumerate(zip(*columns, strict=True)):
        key = tuple(_types.scalar_key(value) for value in row)
        if any(kind is None and value is not None for kind, value in key):
            raise Invalid("整行去重须先处理结构值和非有限值", ["args", "steps"])
        original = int(result.index[pos]) + 1
        if key in first:
            duplicates.append({"input_row": original, "kept_input_row": first[key]})
        else:
            first[key] = original
            kept.append(pos)
    return result.iloc[kept], duplicates


def measure_sources(adopted):
    """Only known measure dependencies. Keys and membership are separate evidence."""
    basis = (adopted.get("table") or {}).get("metric_basis", {})
    if "group_by" in basis:
        return {m["name"]: [basis["source"]] for m in basis["measures"]}
    return basis.get("column_sources", {})


def inherit_measure_sources(adopted, result, dependencies):
    """Carry grouped input references only when all measure operands are traceable."""
    sources = measure_sources(adopted)
    if not sources:
        return
    output = sources.copy()
    for name, operands in dependencies:
        if operands and all(sources.get(col) for col in operands):
            output[name] = list(dict.fromkeys(ref for col in operands for ref in sources[col]))
    result.attrs["metric_basis"]["column_sources"] = output


def inherit_groups(adopted, result, *, origins=None, derived=()):
    """Keep group identity through row-wise derivations and explicit column maps only."""
    table = adopted.get("table") or {}
    basis = table.get("row_basis") or table.get("metric_basis", {})
    keys = basis.get("group_by")
    if not keys:
        return
    mapping = {original: current for current, original in origins.items()} if origins is not None else {
        name: name for name in table["columns"]}
    # Never promote a month x store group to one row per month after dropping store.
    if not all(k in mapping for k in keys):
        return
    measures = [{**m, "name": mapping[m["name"]]} for m in basis["measures"] if m["name"] in mapping]
    measures.extend({"name": f["name"], "formula": f["formula"]} for f in derived)
    child = {"group_by": [mapping[k] for k in keys], "measures": measures,
             "origin": basis.get("origin", adopted["ref"]), "coverage": basis.get("coverage", {}),
             "subset": bool(basis.get("subset") or len(result) != len(table["rows"]))}
    if window := basis.get("calendar"):
        child["calendar"] = {**window, "column": mapping[window["column"]]}
    result.attrs["row_basis"] = child


def transform(args, frame, adopted):
    result = frame.reset_index(drop=True)
    origins = {col: col for col in frame.columns}
    steps, datetime_filters = [], list(frame.attrs.get("window") or [])
    declared = frame.attrs.get("column_types", {})
    units = units_for(frame, adopted)
    for step in args["steps"]:
        before, op = len(result), step["op"]
        before_columns = list(result.columns)
        details = {}
        if op == "filter":
            available = _condition_columns(step["where"])
            columns = {col: _types.normalized_values(result[col]) for col in available}
            predicate = _predicate(step["where"], columns)
            matches = [predicate(pos) for pos in range(len(result))]
            details["unknown_input_rows"] = [int(row) + 1 for row, match in zip(result.index, matches) if match is None]
            result = result.iloc[[pos for pos, match in enumerate(matches) if match]]
            if any(declared.get(origins[col]) == "datetime" or
                   _values_kind(columns[col]) & {"datetime", "datetime_tz"} for col in available):
                datetime_filters.append({"input_ref": adopted["ref"], "where": step["where"],
                                         "columns": {col: origins[col] for col in available}})
        elif op == "distinct_rows":
            result, details["duplicates"] = _distinct_rows(result)
        elif op == "sort":
            result = sort_table(result, step["keys"])
            if (limit := step.get("limit")) and limit < len(result):
                key = step["keys"][0]["column"]
                values = _types.normalized_values(result[key])
                end = limit
                while end < len(result) and values[end] == values[limit - 1]:
                    end += 1
                details["boundary_ties_after_limit"] = end - limit
                result = result.iloc[:end if step.get("ties") else limit]
        elif op == "select":
            result = result.loc[:, step["columns"]]
            origins = {col: origins[col] for col in result.columns}
        else:
            result = result.rename(columns=step["columns"])
            origins = dict(zip(result.columns, origins.values(), strict=True))
        steps.append({**step, "input_rows": before, "output_rows": len(result), "excluded_rows": before - len(result),
                      "input_columns": before_columns, "output_columns": list(result.columns), **details})
    result = result.copy()
    result.attrs["column_types"] = {col: declared[origin] for col, origin in origins.items() if origin in declared}
    project_units(result, frame, units, origins)
    _types.project_cell_rows(result, frame, origins)
    result.attrs["window"] = datetime_filters or None
    inherit_groups(adopted, result, origins=origins)
    sources = measure_sources(adopted)
    if kept := {col: sources[origin] for col, origin in origins.items() if origin in sources}:
        result.attrs["metric_basis"] = {"column_sources": kept}
    stats = {"input_rows": len(frame), "output_rows": len(result), "excluded_rows": len(frame) - len(result),
             "input_columns": list(frame.columns), "output_columns": list(result.columns), "limits": []}
    for step in steps:
        if step["op"] == "distinct_rows":
            stats["limits"].append(f"按全部输入列去重，保留遇到的首行，排除 {step['excluded_rows']} 条完整重复行。")
    return result, stats, {"steps": steps, "column_lineage": origins,
                           "output_input_rows": [int(pos) + 1 for pos in result.index], "window": datetime_filters or None}
