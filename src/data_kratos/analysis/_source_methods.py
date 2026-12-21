"""Offer executable calls using only metadata and values already visible on this source page."""
from __future__ import annotations

import re

from data_kratos.analysis import _methods, _types

_DATE = re.compile(r"^\d{4}[-/]\d{1,2}[-/]\d{1,2}(?:$|[ T])")


def candidates(page: dict, *, member: int | None = None) -> list[dict]:
    columns = page.get("columns", [])
    rows = page.get("rows", [])
    if not rows or not columns:
        return []
    dimensions, times, numeric = [], [], []
    distinct = {}
    convertible = []
    for index, column in enumerate(columns):
        cells = [r[index] for r in rows if r[index] is not None]
        if not cells:
            continue
        if all(isinstance(v, str) and _DATE.match(v) for v in cells):
            times.append(column)
        elif all(type(v) in (int, float) for v in cells):
            numeric.append(column)
            distinct[column] = len(set(cells))
        elif all(isinstance(v, str) and len(v) <= 80 and not v.endswith("%") for v in cells):
            dimensions.append((column, list(dict.fromkeys(cells))))
            if (not any(_types.LEADING_ZERO.fullmatch(v.strip()) or _types.ambiguous_number(v) for v in cells)
                    and any(_types.number(v) is not _types.INVALID for v in cells)):
                convertible.append(column)

    # Cardinality ranks possible argument combinations. It does not assign a business role to a column.
    entity = group = None
    if times and len(dimensions) == 2:
        high, low = sorted(dimensions, key=lambda pair: len(pair[1]), reverse=True)
        entity, group = high[0], low[0]
    elif len(dimensions) == 1:
        group, values = dimensions[0]
        larger = [column for column in numeric if distinct[column] > len(values)]
        if len(larger) == 1:
            entity = larger[0]

    def option(method_id: str, args: dict, **extra) -> dict:
        method = _methods.METHODS[method_id]
        return {"use": method.applicable, "call": {"mode": "method", "method": method.id,
                "inputs": [{"name": "t", "ref": page["ref"]}], "args": {"input": "t", **args}}, **extra}

    options = []
    if member and not page.get("offset") and len(rows) == page.get("row_count"):
        # Offer a possible per-source step, never select a grain or prove additivity for the user.
        description = page.get("description") or {}
        declared = description.get("columns") or {}
        metrics = [col for col in numeric if declared.get(col, {}).get("unit") and declared[col].get("meaning")]
        keys = [col for col, values in dimensions if len(values) == 1 and values[0].strip()
                and all(r[columns.index(col)] == values[0] for r in rows)]
        if (description.get("grain") and len(metrics) == 1 and 0 < len(keys) <= 3
                and all(row[columns.index(metrics[0])] is not None for row in rows)
                and not set(keys).intersection({f"n{member}", f"sum{member}"})):
            options.append(option("aggregate.groups@1", {"group_by": keys, "aggregations": [
                {"name": f"n{member}", "op": "SIZE"},
                {"name": f"sum{member}", "op": "SUM", "column": metrics[0]}]},
                scope="若要逐源计行与求和，先核每行含义、指标可加性和跨源共同键。候选键为本表恒定文本列，"
                      "同值不证明可连接。可把此步放入 multi.sources@1 的 operations，input 用该源别名。"))
    if convertible:
        options.append(option("convert.types@1", {"conversions": [
            {"column": col, "target_type": "numeric", "on_error": "null"} for col in convertible[:4]]},
            scope="仅在列表示数量且坏值不计时选用。按需选列，数值执行记录直接给出合计和各类笔数，"
                  "换算可在对应项给 sum_divisor，仅换算合计，结果表和极值仍是原单位。"))
    if entity:
        args = {"entity": entity, "category": group}
        if len(times) == 1:
            args["time"] = times[0]
        options.append(option("aggregate.frequency@1", args, scope="按预览列举一种可执行组合，按业务含义选择实体、类别与时点。",
                              **({"time_options": times} if len(times) > 1 else {})))
    if group:
        measures = [{"name": "记录数", "op": "SIZE"}]
        if entity:
            measures.append({"name": "去重数", "op": "NUNIQUE", "column": entity})
        available = [column for column in numeric if column != entity]
        if len(available) == 1:
            measures.extend({"name": name, "column": available[0], "op": op}
                            for name, op in (("列合计", "SUM"), ("列均值", "MEAN")))
        if group not in {m["name"] for m in measures}:
            options.append(option("aggregate.groups@1", {"group_by": [group], "aggregations": measures},
                                  scope="按业务含义选择可相加或可平均的指标，输出名可改。"))
    if len(dimensions) == 2 and not times:
        (key, _), (category, values) = dimensions
        if "行数" not in (key, category):
            axes = {"kind": "bar", "x": key, "y": "行数", "group": category}
            options.append(option("aggregate.groups@1", {"group_by": [key, category],
                                  "aggregations": [{"name": "行数", "op": "SIZE"}], "chart": axes},
                                  chart_axes=axes, scope="同次交付分组表和分类构成图，仅含观测组合。只需表时省略 chart。"))
        if 1 < len(values) <= 4:
            # SIZE includes even new categories outside the preview. Give each predicate explicitly.
            counts = [{"name": f"匹配数{i}", "op": "COUNT_EQ", "column": category, "value": value}
                      for i, value in enumerate(values, 1)]
            measures = [{"name": "总行数", "op": "SIZE"}, *counts]
            if key not in {m["name"] for m in measures}:
                options.append(option("aggregate.groups@1", {"group_by": [key], "aggregations": measures},
                                      scope="条件来自本页示例；整表可能有其他类别。"))
    if len(times) == 1 and numeric:
        axis = times[0]
        measures = [{"op": "MEAN", "column": col, "name": f"MEAN({col})"} for col in numeric[:6]]
        options.append(option("aggregate.groups@1", {"group_by": [axis],
                              "calendar": {"column": axis, "period": "month"}, "aggregations": measures,
                              "chart": {"kind": "line", "x": axis, "y": measures[0]["name"]}},
                              scope="自然周期表与可选图。按目的选日/周/月 day/week/month，calendar 可加 last_days。仅比较完整周期用 coverage=complete，默认含部分周期。"
                                    "MEAN 为有效行等权，SUM 为合计，RATIO_OF_SUMS 另给 denominator 列。可换图的 y 或省 chart。"
                                    "日期可用 derive.features@1 的 date、part=weekday 派生星期。"
                                    "整表相关用 group_by=[] 和 pair_date 指定日期列，月相关另在汇总后的月表上计算。"))
        options.append(option("describe.numeric@2", {"columns": numeric[:8]},
                              scope="整张输入表的观测零、缺值和逐行分布；日期上限是记录日期，零值成因需其他依据。"))
    return options
