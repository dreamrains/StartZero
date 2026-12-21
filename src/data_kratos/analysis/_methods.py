"""标准方法登记。描述文字、校验与受信实现引用同一份定义；提示从这里生成或与其版本校验。"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable

import numpy as np
import pandas as pd
from scipy import stats as scipy_stats

from data_kratos.analysis import (_aggregate, _cleaning, _comparisons, _contribution, _correlation, _derive, _events, _explore,
                                  _families, _features, _followup, _group_periods, _illustrations, _join, _margins, _model_methods, _multi,
                                  _ordered_columns, _period_detail, _periods, _power, _product, _python, _quality, _reconcile,
                                  _regression, _resampling, _reshape, _series, _source_totals, _transform, _types)
from data_kratos.contracts.errors import Invalid

SHAPIRO_MAX = 5000


def _round(value: float) -> float:
    return float(round(float(value), 6))


def describe_numeric(values: pd.Series) -> dict:
    """现行分布合同：有限范围、缺失／排除及有效计数；均值、ddof=0 标准差、偏置矩偏度／峰度、线性插值分位数。

    缺有效观测或退化统计量记未知；只有 3≤n<5000 且样本非退化时做 Shapiro 检验。观测零是有效零。
    """
    total = int(len(values))
    missing = int(values.isna().sum())
    numeric = pd.to_numeric(values, errors="coerce").dropna()
    array = numeric[np.isfinite(numeric)].to_numpy(dtype=float)
    counts = {"rows_total": total, "missing": missing, "non_numeric": total - missing - int(len(numeric)),
              "nonfinite_excluded": int(len(numeric) - len(array)), "valid": len(array),
              "zeros": int((array == 0).sum())}
    return _describe_finite(array, counts)


def _describe_finite(array, counts, *, stable=False):
    count = len(array)
    out = {**counts,
           "mean": None, "std": None, "skew": None, "kurtosis": None,
           "min": None, "q25": None, "median": None, "q75": None, "max": None,
           "shapiro": None, "limits": []}
    if count == 0:
        out["limits"].append("没有有效观测，全部统计量未知")
        return out
    scale = (float(np.abs(array).max()) or 1.0) if stable else 1.0
    array = array / scale if stable else array
    mean = float(array.mean())
    variance = float(((array - mean) ** 2).mean())
    q25, median, q75 = np.quantile(array, [0.25, 0.5, 0.75])
    def output(value):
        value = float(value) * scale
        return (value if math.isfinite(value) else None) if stable else _round(value)

    out.update(mean=output(mean), std=output(math.sqrt(variance)), min=output(array.min()),
               q25=output(q25), median=output(median), q75=output(q75), max=output(array.max()))
    if count >= 3 and variance > 0:
        centered = array - mean
        if stable:
            standardized = centered / math.sqrt(variance)
            out["skew"] = float((standardized ** 3).mean())
            out["kurtosis"] = float((standardized ** 4).mean() - 3)
        else:
            out["skew"] = _round((centered ** 3).mean() / variance ** 1.5)
            out["kurtosis"] = _round((centered ** 4).mean() / variance ** 2 - 3)
    else:
        out["limits"].append("有效观测不足 3 个或为退化样本，偏度与峰度未知")
    if 3 <= count < SHAPIRO_MAX and variance > 0:
        statistic, p_value = scipy_stats.shapiro(array)
        out["shapiro"] = {"statistic": _round(statistic), "p_value": _round(p_value), "n": count}
        out["limits"].append("Shapiro-Wilk 只说明本检验结果；样本小时功效低，未拒绝不代表正态")
    else:
        out["limits"].append("Shapiro-Wilk 仅在 3≤n<5000 且非退化样本上执行，本次未做")
    out["limits"].append("标准差为 ddof=0 总体口径；偏度、峰度为偏置矩估计（峰度为超额峰度）")
    return out


def _validate_describe(args: dict, frames: dict[str, pd.DataFrame]) -> dict:
    unknown = sorted(set(args) - {"input", "column"})
    if unknown:
        raise Invalid(f"未知的参数：{', '.join(unknown)}", ["args", unknown[0]])
    name, column = args.get("input"), args.get("column")
    if not isinstance(name, str) or name not in frames:
        raise Invalid("input 须为本次 inputs 中的别名", ["args", "input"])
    if not isinstance(column, str) or column not in frames[name].columns:
        raise Invalid(f"列不存在：{column!r}", ["args", "column"])
    return {"input": name, "column": column}


@dataclass(frozen=True)
class MethodResult:
    name: str
    title: str
    scope: str
    stats: dict
    sample: dict
    table: pd.DataFrame | None = None
    effects: dict | None = None
    tables: tuple[tuple[str, str, pd.DataFrame], ...] = ()


def _comparison(args, frame, adopted):
    did = "period" in args
    stats, effects = (_comparisons.did if did else _comparisons.compare)(args, frame)
    stats["outcome_unit"] = _transform.units_for(frame, adopted).get(args["outcome"])
    if not stats["outcome_unit"]:
        stats["limits"].append("结局计量单位未确认，按原列数值表达。观察单位不代表计量单位。")
    name, title = ("did", "两期差中差") if did else ("comparison", "两组比较")
    table = _families.comparison_table(stats) if not did and args.get("table") else None
    return MethodResult(name, title, f"{args['outcome']} · 观察单位 {args['unit']} · {args['groups']}",
                        stats, {k: stats[k] for k in ("input_rows", "excluded", "n", "cells") if k in stats},
                        effects=effects, table=table)


def _plan(args, frame, adopted):
    stats = _power.solve(args)
    return MethodResult("planning", "样本量与功效规划", "事前假设 · " + stats["method"],
                        stats, {"effective": stats.get("n")})


def _inference(name, title, calculate):
    def run(args, frame, adopted):
        stats, effects = calculate(args, frame)
        unit = args.get("unit", "行")
        outcomes = [args["outcome"]] if "outcome" in args else args.get("outcomes", [])
        if outcomes:
            units = _transform.units_for(frame, adopted)
            stats["outcome_units"] = {k: units.get(k) for k in outcomes}
            if any(not units.get(k) for k in outcomes):
                stats["limits"].append("未标计量单位的指标按原列数值表达，观察单位不代表计量单位。")
        table = _families.comparison_table(stats) if name == "multiple" and args.get("table") else None
        return MethodResult(name, title, f"{title} · 观察单位 {unit}", stats,
                            {"input_rows": len(frame), "unit": unit}, table=table, effects=effects)
    return run


def _matrices(args, frame, adopted):
    stats, effects, tables = _correlation.matrices(args, frame)
    return MethodResult("correlation", "相关矩阵", stats["limits"][0], stats,
                        {"input_rows": len(frame), "unit": args["unit"]}, effects=effects, tables=tables)


def _describe(args: dict, frame: pd.DataFrame, adopted: dict) -> MethodResult:
    column = args["column"]
    values = frame[column]
    if values.map(lambda value: isinstance(value, (dict, list))).any():
        raise Invalid(f"列 {column!r} 含结构值，请先显式取字段或转换", ["args", "column"])
    _types.require_number_format(values, ["args", "column"])
    stats = describe_numeric(values)
    if stats["non_numeric"] and not stats["valid"] and not stats["nonfinite_excluded"]:
        raise Invalid(f"列 {column!r} 不是数值列", ["args", "column"])
    sample = {key: stats[key] for key in ("rows_total", "valid", "missing", "non_numeric", "nonfinite_excluded", "zeros")}
    scope = (f"共 {stats['rows_total']} 行；有效 {stats['valid']}，缺失 {stats['missing']}，"
             f"非数值 {stats['non_numeric']}，非有限排除 {stats['nonfinite_excluded']}；"
             f"观测零计入有效值（本次 {stats['zeros']} 个）")
    return MethodResult(f"describe_{column}", f"{column} 的数值分布（describe.numeric@1）", scope, stats, sample)


def _count_basis(adopted):
    grain = (adopted.get("description") or {}).get("grain")
    return (f"原表行粒度：{grain}。" if grain else "原表行粒度未确认。") + (
        "记录数和观测天数只说明覆盖。事件次数须有对应计数列或一行一事件的依据，缺失时次数及次均值未知。")


def _compare(args: dict, frame: pd.DataFrame, adopted: dict) -> MethodResult:
    stats = _periods.compare(args, frame, adopted)
    a, b = stats["period_a"], stats["period_b"]
    unit = stats["unit"] or "单位未提供"
    scope = (f"基期 {a['start']} 至 {a['end']}，对比期 {b['start']} 至 {b['end']}，"
             f"均含首尾自然日。按有限有效值求和，{unit}。")
    scope += _count_basis(adopted)
    return MethodResult("period_comparison", f"{args['metric_column']} 两期比较（{_periods.ID}）", scope, stats,
                        {key: stats[key] for key in ("period_a", "period_b", "coverage")})


def _diagnose_types(args: dict, frame: pd.DataFrame, adopted: dict) -> MethodResult:
    stats = _cleaning.diagnose(args, frame)
    return MethodResult("type_diagnostics", "类型诊断", f"{len(args['columns'])} 列，原表 {len(frame)} 行，按整列诊断",
                        stats, {"input_rows": len(frame), "output_rows": len(frame)})


def _convert_types(args: dict, frame: pd.DataFrame, adopted: dict) -> MethodResult:
    table, stats, effects = _cleaning.convert(args, frame)
    units = _transform.units_for(frame, adopted)
    scales = dict(frame.attrs.get("rate_scales", {}))
    exclusions = dict(frame.attrs.get("rate_exclusions", {}))
    for col in stats["columns"]:
        if col["target_type"] != "percentage_to_float":
            continue
        name = col["column"]
        rows = effects["columns"][name]
        missing = set(rows["new_missing_rows"])
        retained = [i for i in rows["failed_rows"] if i not in missing]
        if col["converted"]:
            scales[name] = 1
        if retained:
            # Keep the original cells for inspection, never use them as fractions.
            exclusions[name] = retained
            units.pop(name, None)
        else:
            exclusions.pop(name, None)
            if col["converted"]:
                units[name] = "比例小数"
    table.attrs["rate_exclusions"] = exclusions
    table.attrs.update(column_units=units, rate_scales=scales)
    scope = f"原表 {len(frame)} 行，结果 {len(table)} 行，逐列记录实际转换、坏值和新增缺失"
    for column in stats["columns"]:
        if column.get("format_choices"):
            separator = "点号" if column["format"] == "decimal_point" else "逗号"
            scope += (f"。{column['column']} 有 {column['format_choices']} 行原文可读成不同数值，"
                      f"本次按{separator}作小数点")
        if "sum_divisor" in column:
            scope += (f"。{column['column']} 明细、下载表和极值保留原单位，"
                      f"仅有效值合计除以 {column['sum_divisor']} 换算，缺失时仅为已知小计")
    return MethodResult("converted", "类型转换结果", scope, stats,
                        {key: stats[key] for key in ("input_rows", "output_rows")}, table, effects)


def _handle_missing(args: dict, frame: pd.DataFrame, adopted: dict) -> MethodResult:
    table, stats, effects = _cleaning.missing(args, frame)
    table.attrs["column_units"] = _transform.units_for(frame, adopted)
    scope = f"原表 {len(frame)} 行，结果 {len(table)} 行，填补 {stats['filled']} 个单元格，删除 {stats['deleted_rows']} 行"
    return MethodResult("missing_processed", "缺失处理结果", scope, stats,
                        {key: stats[key] for key in ("input_rows", "output_rows", "filled", "deleted_rows")}, table, effects)


def _illustrate(args, frame, adopted):
    mechanism = "path" in args
    build = _illustrations.mechanism if mechanism else _illustrations.example
    table, title, scope, chart, effects = build(args, frame)
    sample = {"input_rows": len(frame) if frame is not None else 0, "output_rows": len(table)}
    stats = {**sample, "illustration": chart, "limits": [scope]}
    return MethodResult("mechanism" if mechanism else "example", title, scope, stats, sample, table, effects)


def _compare_followup(args, frame, adopted):
    table, stats, effects = _followup.compare(args, frame)
    scope = (f"按 {args['period']} 比较 {args['periods'][0]} 与 {args['periods'][1]}。"
             f"按 {args['entity']} 核实两期人员不重复，{args['outcome']} 为事件标记。"
             f"全体按期计入，满窗另限 {args['days']} ≥ {args['window']} 天。" + "".join(stats["limits"]))
    return MethodResult("followup", "两期满窗与已观察结果", scope, stats,
                        {"input_rows": len(frame), "output_rows": len(table)}, table, effects)


def _prepare_layout(args, frame, adopted):
    table, stats, effects = _quality.layout(args, frame, adopted)
    scope = f"原表 {len(frame)} 行，整理后 {len(table)} 行。" + "".join(stats["limits"])
    return MethodResult("layout", "整理表头与明细范围", scope, stats,
                        {"input_rows": len(frame), "output_rows": len(table)}, table, effects)


def _check_records(args, frame, adopted):
    _, stats, effects = _quality.records(args, frame, adopted)
    return MethodResult("records", "重复与时间覆盖检查", "".join(stats["limits"]), stats,
                        {"input_rows": len(frame)}, effects=effects)


def _bound_values(args, frame, adopted):
    table, stats, effects = _quality.bounds(args, frame, adopted)
    scope = f"{stats['column']} 命中 {stats['matched']} 行，处理前后 {len(frame)}、{stats['output_rows']} 行。"
    return MethodResult("bounds", "按界值检查与处理", scope + "".join(stats["limits"]), stats,
                        {k: stats[k] for k in ("input_rows", "output_rows", "matched")}, table, effects)


def _transform_table(args: dict, frame: pd.DataFrame, adopted: dict) -> MethodResult:
    table, stats, effects = _transform.transform(args, frame, adopted)
    scope = f"原表 {len(frame)} 行，按要求依次变换后保留 {len(table)} 行、{len(table.columns)} 列"
    if stats["limits"]:
        scope += "。" + "".join(stats["limits"])
    return MethodResult("transformed", "单源变换结果", scope, stats,
                        {key: stats[key] for key in ("input_rows", "output_rows", "excluded_rows")}, table, effects)


def _frequency(args, frame, adopted):
    table, stats = _aggregate.entity_frequency(args, frame, adopted)
    return MethodResult("frequency", "实体频次分布", "按实体的记录笔数分组，计该组实体数",
                        stats, {"input_rows": len(frame), "missing_entity_rows": stats["missing_entity_rows"]}, table)


def _sequence(args, frame, adopted):
    table, stats, effects = _aggregate.entity_sequence(args, frame, adopted)
    return MethodResult("sequence", "实体事件序列", "".join(stats["limits"]),
                        stats, {"input_rows": len(frame), "entities": stats["entities"]}, table, effects)


def _shaped_result(name, title, output):
    table, stats, effects = output
    return MethodResult(name, title, stats["limits"][0], stats,
                        {k: stats[k] for k in ("input_rows", "output_rows")}, table, effects)


def _resample_table(args, frame, adopted):
    return _shaped_result("resampled", "日历重采样", _reshape.resample(args, frame, adopted))


def _reshape_table(args, frame, adopted):
    return _shaped_result("reshaped", "透视与逆透视", _reshape.reshape(args, frame, adopted))


def _compare_columns(args, frame, adopted):
    table, stats, effects = _ordered_columns.compare(args, frame, adopted)
    sample = {"input_rows": len(frame), "common_rows": stats["common_rows"]}
    return MethodResult("ordered_columns", "有序多列比较", "".join(stats["limits"]), stats, sample, table, effects)


def _group_table(args: dict, frame: pd.DataFrame, adopted: dict) -> MethodResult:
    table, stats, effects = _aggregate.aggregate(args, frame, adopted)
    basis = f"按 {', '.join(args['group_by'])} 分组" if args["group_by"] else "整表汇总"
    if window := args.get("calendar"):
        period = {"day": "日", "week": "周（周一至周日）", "month": "月"}[window["period"]]
        tail = f"末 {window['last_days']} 个自然日（限本周期）" if "last_days" in window else ""
        basis += (f"，按自然{period}{tail}，{window['column']} 和 window_end 为闭区间起止，"
                  f"窗口外 {stats['excluded_rows']} 行。observed_days 为实有日期数，MEAN 按有效行等权")
        if window.get("coverage") == "complete":
            basis += "，仅保留每天均有记录的窗口"
        if stats["limits"]:
            basis += "，" + "，".join(stats["limits"])
    scope = f"{basis}，输入 {len(frame)} 行，返回 {len(table)}／{stats['groups_total']} 组"
    definitions = []
    for measure in args["aggregations"]:
        arguments = [str(measure[key]) for key in ("column", "value", "denominator", "other") if key in measure]
        scale = f" / {measure['divisor']}" if "divisor" in measure else ""
        if measure["op"] == "RATIO_OF_SUMS":
            scope_label = {"full": "全范围", "paired": "仅共同有效行", "columns": "两列分别取有效行"}
            scale += f"（{scope_label[measure.get('ratio_scope', 'full')]}）"
        definitions.append(f"{measure['name']} = {measure['op']}({', '.join(arguments)}){scale}")
    scope += "。列口径：" + "，".join(definitions)
    if "share" in args and "calendar" not in args:
        scope += "。" + stats["limits"][-1]
    return MethodResult("grouped", "基础分组结果", scope, stats,
                        {key: stats[key] for key in ("input_rows", "output_rows", "groups_total", "groups_omitted")}, table, effects)


def _derive_columns(args: dict, frame: pd.DataFrame, adopted: dict) -> MethodResult:
    table, stats, effects = _derive.derive(args, frame, adopted)
    scope = f"保留原表 {len(frame)} 行及原列，新增 {len(args['formulas'])} 个派生列"
    return MethodResult("derived", "单源派生结果", scope, stats,
                        {key: stats[key] for key in ("input_rows", "output_rows")}, table, effects)


def _profile_table(args: dict, frame: pd.DataFrame, adopted: dict) -> MethodResult:
    stats = _explore.profile(args, frame, adopted)
    return MethodResult("profile", "基础画像和质量诊断", f"{len(frame)} 行、{len(args['columns'])} 列，逐列统计实际覆盖",
                        stats, {"rows_total": len(frame), "columns": args["columns"]})


def _describe_multiple(args: dict, frame: pd.DataFrame, adopted: dict) -> MethodResult:
    stats = _explore.distribution(args, frame, _describe_finite, adopted.get("prepared_columns"))
    return MethodResult("distributions", "多列数值分布", f"{len(frame)} 行，逐列计算 {len(args['columns'])} 列有限值分布",
                        stats, {"rows_total": len(frame), "columns": args["columns"]})


def _top_rows(args: dict, frame: pd.DataFrame, adopted: dict) -> MethodResult:
    table, stats, effects = _explore.top(args, frame, adopted)
    scope = f"按 {args['sort_by']} 排序，输入 {len(frame)} 行，实际返回 {stats['output_rows']} 行，缺值置尾"
    if stats.get("column_units"):
        scope += "。结果列单位为 " + "、".join(f"{col}（{unit}）" for col, unit in stats["column_units"].items())
    return MethodResult("top_rows", args.get("save_as", "Top N 排名"), scope, stats,
                        {key: stats[key] for key in ("input_rows", "output_rows")}, table, effects)


def _compare_with_coverage(args: dict, frame: pd.DataFrame, adopted: dict) -> MethodResult:
    table, stats, effects = _period_detail.compare(args, frame, adopted)
    a, b = stats["period_a"], stats["period_b"]
    scope = (f"基期 {a['start']} 至 {a['end']}，对比期 {b['start']} 至 {b['end']}，均含首尾自然日。"
             f"对比期覆盖：{b['collection_note']}")
    scope += _count_basis(adopted)
    label = args.get("metric_column", "同窗多指标")
    return MethodResult("period_comparison", f"{label} 两期比较（{_period_detail.ID}）", scope, stats,
                        {key: stats[key] for key in ("period_a", "period_b", "coverage")}, table, effects)


@dataclass(frozen=True)
class Method:
    id: str
    title: str
    hint: str
    aliases: tuple[str, ...]
    applicable: str
    not_applicable: str
    params: dict
    result_shape: str
    unknown_rule: str
    example_args: dict
    validate: Callable[[dict, dict[str, pd.DataFrame]], dict]
    run: Callable
    example_inputs: tuple = (("orders", "source:orders:v1"),)
    independent_example: dict | None = None

    def signature(self) -> dict:
        example = {"mode": "method", "inputs": [{"name": name, "ref": ref} for name, ref in self.example_inputs],
                   "method": self.id, "args": self.example_args}
        return {"id": self.id, "title": self.title, "hint": self.hint, "aliases": list(self.aliases),
                "applicable": self.applicable, "not_applicable": self.not_applicable,
                "params": {k: ({**v, "required": False, "description": "唯一表输入可省略，填写时须与输入别名一致"}
                               if k == "input" else v) for k, v in self.params.items()},
                "result_shape": self.result_shape,
                "unknown_rule": self.unknown_rule,
                "example": example,
                **({"independent_example": {**example, "args": self.independent_example}}
                   if self.independent_example is not None else {})}


_OP_INPUT = {"type": "string", "required": True, "description": "本次唯一的表输入别名"}
_OP_COLUMNS = {"type": "array", "items": {"type": "string"}, "description": "精确列 ID"}


METHODS: dict[str, Method] = {
    "describe.numeric@1": Method(
        id="describe.numeric@1", title="描述数值分布",
        hint="按项目口径汇报数值分布、有效数、缺失及分位数",
        aliases=("分布", "数值分布", "描述统计", "描述性统计", "分位数", "中位数", "四分位", "标准差", "正态性",
                 "describe", "distribution", "quantile"),
        applicable="单一数值列：行数、缺失、非数值与非有限排除、有效数、零值数、均值、总体标准差、偏度、"
                   "峰度、五数概要（线性插值的 25%／50%／75% 分位数），以及适用时的 Shapiro-Wilk 检验。",
        not_applicable="分组分布、多列同时描述、时期比较或类别列",
        params={"input": {"type": "string", "required": True, "description": "run_analysis.inputs 里的输入别名"},
                "column": {"type": "string", "required": True, "description": "要描述的数值列名"}},
        result_shape="summary：rows_total, missing, non_numeric, nonfinite_excluded, valid, zeros, mean, std, "
                     "skew, kurtosis, min, q25, median, q75, max, shapiro, limits",
        unknown_rule="没有有效观测时统计量未知；有效数不足 3 个或样本退化时偏度、峰度未知；"
                     "Shapiro-Wilk 只在 3≤n<5000 且非退化样本上执行",
        example_args={"input": "orders", "column": "amount"}, validate=_validate_describe, run=_describe),
    _periods.ID: Method(
        id=_periods.ID, title="两期合计比较",
        hint="比较同一表两个闭自然日窗口的可加指标合计、差和相对变化",
        aliases=("两期比较", "两期", "前后两期", "两个时期", "两段", "实付合计和变化", "时期比较", "period comparison"),
        applicable="同一表的明确自然日起止日，对金额或其他可加指标按有限有效值求和，给出两期样本、差和相对变化。",
        not_applicable="单列分布、逐日计数、跨来源、非可加指标、缺少真实分母的转化率",
        params=_periods.PARAMS,
        result_shape="summary：period_a、period_b（窗口、观测范围、有效／缺失／排除和 sum）、coverage、"
                     "difference、relative_change、relative_denominator、formula、unit、description_revision、limits",
        unknown_rule="窗口内无有效观测时合计未知。任一期合计未知则差未知；基期为零则相对变化未知。"
                     "只有来源说明确认了指标单位才带单位。日期按表中写出的自然日确定。",
        example_args=_periods.EXAMPLE, validate=_periods.validate, run=_compare),
    "diagnose.types@1": Method(
        id="diagnose.types@1", title="类型诊断", hint="按整列诊断类型与转换建议",
        aliases=("类型诊断", "判断列类型", "类型建议"), applicable="一张表的整列类型、样本和可用建议",
        not_applicable="实际转换或填补", params={"input": _OP_INPUT, "columns": _OP_COLUMNS},
        result_shape="summary：逐列样本、建议类型、可否自动采用、原因及匹配情况",
        unknown_rule="缺少样本、编码或日期有歧义时给出原因。诊断不执行转换。",
        example_args={"input": "orders", "columns": ["amount"]},
        validate=_cleaning.validate_diagnose, run=_diagnose_types),
    "convert.types@1": Method(
        id="convert.types@1", title="类型转换", hint="保行转换，数值文本用 numeric，带 % 文本用 percentage_to_float 转比例小数。sum_divisor 只换算合计",
        aliases=("类型转换", "转换类型", "自动转换", "百分数转小数", "后缀换算"),
        applicable="一张表的显式类型转换，或用户明确要求的自动类型转换",
        not_applicable="仅做诊断、缺失值填补或多表转换",
        params={"input": _OP_INPUT, "auto": {"type": "boolean", "description": "仅用户要求自动转换时填 true"},
                "columns": {**_OP_COLUMNS, "description": "仅 auto=true 时选列"},
                "conversions": {"type": "array", "description": "逐列显式规则，省略 auto 和 columns",
                                "items": {"type": "object", "required": ["column", "target_type", "on_error"],
                                          "properties": {"column": {"type": "string"},
                                                         "target_type": {"type": "string", "enum": list(_types.TARGETS)},
                                                         "on_error": {"enum": list(_types.BAD_VALUES)},
                                                         "sum_divisor": {"type": "number", "description": "可选正数，仅合计按已知单位除以它，源列不缩放"},
                                                         "format": {"type": "string", "description": "datetime 须声明日期格式。" + _cleaning.NUMBER_FORMAT_HINT}}}}},
        result_shape="保行副本和执行记录：成功、失败、原缺失、新增缺失、跳过项，数值成功项的零数、范围、合计与指定除数的换算合计",
        unknown_rule="显式坏值按 keep 或 null 处理。自动采用要求整列可校验，保留歧义或混杂列并记录原因。",
        example_args={"input": "orders", "conversions": [{"column": "amount", "target_type": "numeric", "on_error": "null"}]},
        validate=_cleaning.validate_convert, run=_convert_types),
    "prepare.layout@1": Method(
        id="prepare.layout@1", title="整理非标准表头与合计行", hint="选定表头、合并多层列名、显式排除合计及注释",
        aliases=("多层表头", "合并表头", "非标准表", "标题行", "脚注", "总计行", "小计行"),
        applicable="单表已核实表头和排除位置", not_applicable="猜测颜色或自动删除可能的合计行",
        params={"input": _OP_INPUT, **_quality.LAYOUT}, result_shape="登记明细表与原行对应，保留表头标明的单位",
        unknown_rule="新表头缺名或重名时不执行。上层横向填充须显式启用。",
        example_args={"input": "orders", "header_rows": [1], "exclude_rows": [4]},
        validate=_quality.validate_layout, run=_prepare_layout),
    "profile.records@1": Method(
        id="profile.records@1", title="重复记录与时间完整性", hint="只检查整行和业务键重复、事件日覆盖、补录延迟和随访",
        aliases=("补录", "迟报", "时间完整性", "重复记录", "重复键", "业务键", "缺期", "漏日", "随访长度"),
        applicable="单表按实际记录诊断，可给事件、登记列和明确观察截止日",
        not_applicable="自动删行或判断延迟的业务成因", params={"input": _OP_INPUT, **_quality.RECORDS},
        result_shape="summary，逐行延迟、距截止天数和重复对应行见执行记录",
        unknown_rule="缺键不并组，按表内自然日读取，未声明截止日不推断成熟",
        example_args={"input": "orders", "keys": ["order_id"], "event_column": "event", "reported_column": "posted"},
        validate=_quality.validate_records, run=_check_records),
    "clean.outliers@1": Method(
        id="clean.outliers@1", title="按界值检查与处理异常值", hint="按明确下界或上界检查、标记、截尾或删除，默认只检查",
        aliases=("异常值", "截尾", "异常标记", "标记异常", "界值", "删除异常", "超出上限", "outliers"),
        applicable="已明确规则的单列越界检查或处理", not_applicable="猜测业务界值、删除缺失或推断违规",
        params={"input": _OP_INPUT, **_quality.BOUNDS}, result_shape="检查摘要，处理另给登记表、前后金额与命中行号",
        unknown_rule="严格小于下界或大于上界才命中，空值和坏值保留且标记未知",
        example_args={"input": "orders", "column": "amount", "upper": 100, "action": "flag"},
        validate=_quality.validate_bounds, run=_bound_values),
    "clean.missing@1": Method(
        id="clean.missing@1", title="缺失值处理", hint="保留缺失、按列删行或填补",
        aliases=("缺失处理", "缺失值处理", "空值处理", "保留缺失", "缺失填补", "空值填补", "删空行", "填补缺失"),
        applicable="一张表上对声明列的缺失策略", not_applicable="将坏文本直接当作缺失、类型转换或多表处理",
        params={"input": _OP_INPUT, "columns": {**_OP_COLUMNS, "required": True},
                "strategy": {"type": "string", "required": True, "enum": list(_cleaning.STRATEGIES)},
                "value": {"description": "fill_constant 的有限数值、布尔值或文本"}},
        result_shape="table 及 summary：原行数、结果行数、实际填补、删行及逐列剩余缺失",
        unknown_rule="没有有限数值时均值和中位数保持未知；模式并列取原列首次出现；常量须匹配列类型。",
        example_args={"input": "orders", "columns": ["amount"], "strategy": "fill_median"},
        validate=_cleaning.validate_missing, run=_handle_missing),
    "transform.table@1": Method(
        id="transform.table@1", title="单源筛选、排序和选列", hint="筛选、排序、选列或重命名。sort 加 limit 可取前 N 行独立表，无需另存",
        aliases=("筛选", "过滤", "剔除", "排除", "排序", "选列", "重命名", "单源变换", "整行去重", "完全相同的行"),
        applicable="一张可读源表或登记结果表上的有序行列变换",
        not_applicable="多表连接、基础聚合或派生计算",
        params={"input": _OP_INPUT, "steps": {"type": "array", "required": True,
                "items": {"type": "object"},
                "description": "依次使用 {op:filter,where:{column,operator,value}}、{op:sort,keys:[{column,direction,nulls}]}（可加 limit 取前 N 行独立表，ties=true 保留首键边界全部并列）、"
                               "用户明确要求整行去重时用 {op:distinct_rows}，不可按客户代替，不可先删列。"
                               "{op:select,columns:[列 ID]}、{op:rename,columns:{旧列:新列}}。where 可用 all 或 any 组合。"
                               "operator 支持 eq/ne/lt/le/gt/ge、is_null/is_not_null；空判断省略 value。"
                               "排序方向 asc/desc，空值位置 first/last，默认 asc/last。"}},
        result_shape="table 及 summary：实际行列、每步变化、输出对应的输入行及重命名映射",
        unknown_rule="仅保留条件成立的行。不能比较的值按未知处理；空筛选登记为零行且保留列。",
        example_args={"input": "orders", "steps": [{"op": "filter", "where": {"column": "amount", "operator": "ge", "value": 0}},
                                                       {"op": "sort", "keys": [{"column": "amount", "direction": "desc"}]}]},
        validate=_transform.validate, run=_transform_table),
    "aggregate.frequency@1": Method(
        id="aggregate.frequency@1", title="实体频次分布", hint="按 entity 统计记录频次与重复实体；可给 category、time 核跨类与先后",
        aliases=("实体频次", "重复购买", "购买路径", "重复出现", "复购", "跨类"),
        applicable="单表中实体标识的出现频次、跨类和可判定的时间顺序", not_applicable="推断缺失类别或并列记录的先后",
        params={"input": _OP_INPUT, **{key: {"type": "string", "required": key == "entity"}
                                      for key in ("entity", "category", "time")}},
        result_shape="频次表、实体数及可选的跨类与路径摘要", unknown_rule="实体缺失时排除，时间不明或并列时顺序未知",
        example_args={"input": "orders", "entity": "customer", "category": "product", "time": "purchased_at"},
        validate=_aggregate.validate_frequency, run=_frequency),
    _illustrations.EXAMPLE: Method(
        id=_illustrations.EXAMPLE, title="假设数据示例图", hint="按明确假设对观测值乘倍数，或用合成点列画示例图",
        aliases=("假设数据", "示例图", "假设图", "hypothetical chart"), applicable="演示概念或假设变化",
        not_applicable="真实预测、拟合或估计政策效果", params=_illustrations.EXAMPLE_PARAMS,
        result_shape="示例底表、登记摘要、标识假设与用途的图。合成点列用 inputs=[]。",
        unknown_rule="缺失不补，假设值不能当作实测值",
        example_args={"input": "orders", "x": "day", "y": "visits", "factor": 1.1, "purpose": "演示假设变化"},
        validate=_illustrations.validate_example, run=_illustrate),
    _illustrations.MECHANISM: Method(
        id=_illustrations.MECHANISM, title="机制示意图", hint="按观测值登记验证路径与所需数据",
        aliases=("机制图", "机制示意图", "验证路径", "mechanism"), applicable="一张有序表的首末有效观察及待验证机制",
        not_applicable="证实因果关系", params=_illustrations.PATH_PARAMS,
        result_shape="观测底表、摘要、区分实测和待验证的机制图，chart_kind=mechanism",
        unknown_rule="只按已观察记录，箭头均为待检验关系",
        example_args={"input": "orders", "x": "day", "y": "visits", "path": ["策略", "到达率"],
                      "needs": "分渠道曝光和访问", "purpose": "检查流量变化"},
        validate=_illustrations.validate_mechanism, run=_illustrate),
    "compare.followup@1": Method(
        id="compare.followup@1", title="两期等观察窗口比较", hint="每人一行、已观察天数和 0/1 事件。一次比较两期全体与跟踪满指定天数的事件率，给出未决人数、最终范围、达到基期所需新增人数，可按 group 定位差额",
        aliases=("满窗", "未满窗", "观察窗口", "复购率下降", "复购下降", "随访天数"),
        applicable="每人只出现一行，给定两期、已观察的天数和窗口内事件标记 0/1",
        not_applicable="逐单事件明细、重复实体、未知观察天数或未知结果标记、因果判断",
        params={"input": _OP_INPUT, **_followup.PARAMS},
        result_shape="按期展示 observed/all、mature_events/mature、未决数、最终可能人数范围。率为小数，变化为百分点。",
        unknown_rule="未满窗的 0 不是最终未发生。无满窗样本时满窗率和变化未知。仅按明示窗口解释。",
        example_args={"input": "orders", "entity": "customer", "period": "cohort", "periods": ["before", "after"],
                      "days": "observed_days", "outcome": "event_in_window", "window": 30},
        validate=_followup.validate, run=_compare_followup),
    "entity.sequence@1": Method(
        id="entity.sequence@1", title="实体事件序列", hint="按实体和时间登记首笔、后续、序号、间隔及所选金额",
        aliases=("复购", "第二笔", "首笔后金额", "复购路径", "事件顺序", "相邻事件间隔"),
        applicable="输入每行代表一个已观测事件，实体使用实际标识，时间按列证据确定",
        not_applicable="补造首个已观测事件以前的历史，或推定并列事件的顺序",
        params={"input": _OP_INPUT, **{key: {"type": "string", "required": key in ("entity", "time")}
                                      for key in ("entity", "time", "category", "amount")}},
        result_shape="表按实体列出事件序号、与首笔和上笔的秒差；摘要保存频次、金额、路径和不确定范围",
        unknown_rule="时间不完整、并列或混用时间基准的实体只交可确定的成员和频次，序号及间隔未知",
        example_args={"input": "orders", "entity": "customer", "time": "purchased_at", "amount": "amount"},
        validate=_aggregate.validate_sequence, run=_sequence),
    "aggregate.groups@1": Method(
        id="aggregate.groups@1", title="基础分组聚合", hint="整表或分组含缺失键，SIZE 数行、COUNT 非空、NUNIQUE 去重、MEAN 有效均值、SUM_PER_ROW 有效合计除全部行数、两列合计之比及 Pearson。预筛选绑定 transform.table@1 返回的 result: 引用",
        aliases=("分组", "组内占比", "分区排名", "share", "基础分组", "分组聚合", "分组统计", "按组求和", "按组汇总", "每组多少行",
                 "笔数", "几笔", "多少笔", "计行", "非空计数", "唯一值数", "nunique"),
        applicable="按分组键或自然日历周期计算 SIZE、COUNT、COUNT_EQ、NUNIQUE、SUM、SUM_PER_ROW、MEAN、MIN、MAX、RATIO_OF_SUMS、PEARSON",
        not_applicable="跨表汇总或缺日插值",
        params={"input": _OP_INPUT, "group_by": {**_OP_COLUMNS, "required": False,
                "description": "分组列 ID。有 calendar 时自动含日期列，可省略。无 calendar 时 [] 表示整表汇总"},
                "pair_date": {"type": "string", "description": "整表 PEARSON 可给实际日期列核对有效日期数和起止，不改变配对。跨月相关须先按月聚合，再对月表两列求整表相关。"},
                "calendar": {"type": "object", "description": "{column:日期分组键,period:day/week/month}，可加 coverage=complete 仅选每天有记录的窗口，默认保留部分窗口。可加 last_days 取每周期最后 N 个自然日，周一开始，输出起日、window_end 和覆盖"},
                "share": {"type": "object", "description": "{measure:可加聚合输出名,within:分区键数组或全体[]}，截取前计算 share_base、share 小数和降序并列 rank"},
                "chart": {"type": "object", "description": "单键图 {kind:line或bar,x:分组键,y:聚合列}，双键 bar 另给 group"},
                "aggregations": {"type": "array", "required": True,
                                 "items": {"type": "object"},
                                 "description": "每项为 {op,column}，可选 name 指定别名，op 使用 SIZE/COUNT/COUNT_EQ/NUNIQUE/SUM/SUM_PER_ROW/MEAN/MIN/MAX，"
                                                "SUM_PER_ROW 为有效合计除以组内全部行数，全空未知，MEAN 只除有效数。"
                                                "SIZE 只需 op，其余必须给 column。MIN/MAX 仅限数值，日期范围用 resample.calendar@1 摘要。SUM 可传正数 divisor 换算合计。COUNT 计非空，COUNT_EQ 另给 value。"
                                                "RATIO_OF_SUMS 的 column 和 denominator 都是输入列名，不能用嵌套聚合或本步别名。默认 ratio_scope=full，部分缺失时全范围未知并另列共同有效比率和覆盖。"
                                                "明确要求时可选 paired（共同有效行）或 columns（按列独立合计）。分母为零时比率未知。"
                                                "PEARSON 另给 other，每组至少两对有限值且两列均有变化。全表相关单独用 group_by=[]，不设 calendar。"},
                "order_by": {"type": "array", "items": {"type": "object"},
                             "description": "按输出列给出 [{column,direction,nulls}]，省略沿分组首次出现次序"},
                "limit": {"type": "integer", "minimum": 1, "description": "可选，按实际顺序保留前若干组，省略交全部"}},
        result_shape="table 及 summary：实际分组、排序、组数、逐组有效／缺失／排除口径",
        unknown_rule="保留空分组键，数值聚合仅用有限数值，无有效值时未知。",
        example_args={"input": "orders", "group_by": ["order_date"],
                      "aggregations": [{"name": "rows", "op": "SIZE"}, {"name": "amount_total", "op": "SUM", "column": "amount"}]},
        validate=_aggregate.validate, run=_group_table),
    "derive.columns@1": Method(
        id="derive.columns@1", title="一层派生列", hint="同表逐行求差、比、百分比、百分点、和或积。ratio 用 left 除以 right，均为本次输入表列。分组后用结果表 ref 再派生",
        aliases=("派生列", "派生", "百分点", "相对增幅", "两列相乘", "两列差值", "两列相加", "列间求和"),
        applicable="一张表的两列一次算术，保留原列和行数，新增列可续用",
        not_applicable="跨表、公式链或隐含分母",
        params={"input": _OP_INPUT, "formulas": {"type": "array", "required": True,
                "items": {"type": "object"}, "description": "每项为 {name,op,left,right}。op 支持 "
                "difference/ratio/percentage/relative_change/percentage_points/sum/product。left 和 right 取本次输入表已有列，求差时 right 是减数，求比时 right 是分母。中间列按已完成的运算命名。"
                "带 % 的文本先用 convert.types@1 转比例小数。仅有 % 单位的数字须明确尺度。已知比例按小数运算，原列不变。ratio 为商，percentage 为商乘 100。difference 给差，percentage_points 给百分点差。relative_change 以 right 绝对值为基准后乘 100。"}},
        result_shape="table 及 summary：实际父表、公式、分母、单位、窗口及逐列缺项",
        unknown_rule="缺失、非数值、零分母或不相容的已确认单位给出准确缺口，未实算的值保持未知。",
        example_args={"input": "orders", "formulas": [{"name": "change_pp", "op": "percentage_points", "left": "after", "right": "before"}]},
        validate=_derive.validate, run=_derive_columns),
    _explore.PROFILE: Method(
        id=_explore.PROFILE, title="基础画像和质量诊断", hint="核原类型、说明、常量和 IQR，不作样本外评价",
        aliases=("基础画像", "质量诊断", "常量列", "IQR"), applicable="单表的逐列实际覆盖和质量",
        not_applicable="自动清洗和类型转换",
        params={"input": _OP_INPUT, "columns": _OP_COLUMNS},
        result_shape="summary：逐列类型、已确认说明、有效／缺失／排除、常量及有限样本 IQR 边界",
        unknown_rule="没有有限值或 IQR 为零时异常值未判定；无非缺失样本的列不判为常量。",
        example_args={"input": "orders"}, validate=_explore.validate_profile, run=_profile_table),
    _explore.DISTRIBUTION: Method(
        id=_explore.DISTRIBUTION, title="多列数值分布", hint="在一个结果中描述全部明确选中的数值列",
        aliases=("多列分布", "多列数值分布", "多列描述统计", "各列的分布", "各自的分布", "分别描述分布"),
        applicable="同一表的一个或多个明确定义的数值列",
        not_applicable="类别列、分组分布", params={"input": _OP_INPUT, "columns": {**_OP_COLUMNS, "required": True}},
        result_shape="summary：所选各列独立的样本计数、五数概要、均值、总体标准差、偏度、超额峰度与 Shapiro",
        unknown_rule="无有效样本或统计量退化则相应统计未知；Shapiro 只在 3≤n<5000 且非退化时执行。",
        example_args={"input": "orders", "columns": ["amount", "quantity"]},
        validate=_explore.validate_distribution, run=_describe_multiple),
    _explore.TOP: Method(
        id=_explore.TOP, title="Top N 原记录排行", hint="按原精度取前 N 行摘要，非表。仅明确另存才登记子表；独立表可用 transform.table@1 筛选",
        aliases=("Top N", "前 N 条", "排名", "排行", "前几名", "排在最前", "最高的几条", "最低的几条"),
        applicable="单一表格内原记录排名",
        not_applicable="分组贡献或独立用户排行",
        params={"input": _OP_INPUT, "sort_by": {"type": "string", "description": "省略取原第一数值列"},
                "n": {"type": "integer", "minimum": 1, "default": 10},
                "direction": {"enum": ["asc", "desc"], "default": "desc"},
                "columns": _OP_COLUMNS, "save_as": {"type": "string", "description": "只有用户明确要求另存时填写名称"}},
        result_shape="summary：实际行列、输入行号、排序及返回行数；明确另存时交付有父依赖的 table",
        unknown_rule="缺值置尾；并列维持输入顺序；可用行少于 n 时保实际行数。",
        example_args={"input": "orders", "sort_by": "amount", "n": 5},
        validate=_explore.validate_top, run=_top_rows),
    _group_periods.ID: Method(
        id=_group_periods.ID, title="分组两期比较", hint="多维分组两期合计或分子合计除以分母合计，可指定单位列",
        aliases=("分组比较", "分组两期", "各组变化", "group comparison"), applicable="同表同口径的分组变化",
        not_applicable="行比率均值、换汇或跨表换算", params=_group_periods.PARAMS, result_shape="逐组分子分母、差和相对变化小数",
        unknown_rule="缺席组、零基期比率或单位冲突为未知，保计数",
        example_args={**_periods.EXAMPLE, "group_by": ["store"]},
        validate=_group_periods.validate, run=lambda *a: _shaped_result("group_periods", "分组两期比较", _group_periods.compare(*a))),
    _product.ID: Method(
        id=_product.ID, title="乘积因素贡献分摊", hint="两期乘积总差按因素拆分，默认 Shapley，可指定顺序或单列交互，无表 inputs=[]",
        aliases=("贡献", "分摊", "量价", "交互项", "因素分解", "shapley", "product"),
        applicable="两期同口径总量为多因素乘积，由用户明示两期分量或从同表两条汇总行读列",
        not_applicable="按组分解、模型特征重要性、因果推断", params=_product.PARAMS,
        result_shape="两期分量、总量与单位、贡献表及未舍入合计，ordered 按替换顺序，interactions 含联合项",
        unknown_rule="未知不能补零，口径不可比或与报告总量不符不强行分摊，零总差不算贡献率",
        example_args=dict(periods=["前期", "本期"], unit="元", factors=[
            dict(name="件数", before=3, after=4, unit="件"), dict(name="单价", before=6, after=5, unit="元/件")]),
        example_inputs=(), validate=_product.validate,
        run=lambda *a: _shaped_result("product", "乘积因素贡献分摊", _product.decompose(*a))),
    _contribution.ID: Method(
        id=_contribution.ID, title="分组贡献分解", hint="两类或两期的总量差、两期的观测等权均值差，按成员并集分解贡献",
        aliases=("贡献", "分解", "构成变化", "decomposition", "contribution"), applicable="日期列与两闭区间支持 sum、mean 观测加权中心化；分类列与 A、B 原值只支持 sum",
        not_applicable="乘积交互分配、因果推断", params=_contribution.PARAMS,
        result_shape="总体、总差、分母、分组两期数值、权重和贡献，日期窗 sum 另列日均",
        unknown_rule="缺席组均值未知、权重零。总差零时贡献百分比未知。",
        example_args={**_periods.EXAMPLE, "dimension": "store"},
        validate=_contribution.validate, run=lambda *a: _shaped_result("contribution", "贡献分解", _contribution.decompose(*a))),
    _events.FUNNEL: Method(
        id=_events.FUNNEL, title="漏斗分析", hint="事件用 entity+event+steps，次数用 event+count，累计率用 rates。可分组",
        aliases=("转化漏斗", "漏斗", "funnel", "步骤转化", "累计率"), applicable="逐步转化及从首步到各步的比率",
        not_applicable="无时间时不能推断先后", params=_events.FUNNEL_PARAMS, result_shape="总体和逐组各步值、有效数、前步值及比值",
        unknown_rule="缺步骤、分母零为未知。无时间不要给窗口。",
        example_args={"input": "orders", "entity": "user", "event": "action", "time": "date",
                      "steps": ["浏览", "购买"], "window_hours": 24},
        validate=_events.validate_funnel, run=lambda *a: _shaped_result("funnel", "漏斗分析", _events.funnel(*a))),
    _events.COHORT: Method(
        id=_events.COHORT, title="首次观测月同期群", hint="按实体首次观测月份分群，按月龄去重计数与留存",
        aliases=("同期群", "cohort", "月龄", "首次观测月"), applicable="有实体和时间的事件表",
        not_applicable="仅有比率或汇总数", params=_events.COHORT_PARAMS, result_shape="每群每月龄一行，首月分母、活跃数和比例",
        unknown_rule="已到达无观测为0，未到达未知",
        example_args={"input": "orders", "entity": "user", "time": "date"},
        validate=_events.validate_cohort, run=lambda *a: _shaped_result("cohort", "同期群", _events.cohort(*a))),
    _series.ID: Method(
        id=_series.ID, title="趋势、滑动窗口与滞后", hint="逐观测回归斜率、自相关及可复用滞后、前后窗、移动均值列",
        aliases=("滑动", "滚动", "滑窗", "移动平均", "趋势", "滞后", "自相关", "lag", "rolling", "trend"),
        applicable="观测序列、实体内时间排序，按天多条先重采样", not_applicable="预测或因果",
        params=_series.PARAMS, result_shape="summary.series 逐实体含 slope、statistics、autocorrelation，表按观测给出两窗均值和差",
        unknown_rule="缺值不补零，斜率至少3条，自相关至少14条，零前均值百分比未知",
        example_args={"input": "orders", "date_column": "date", "value_column": "amount", "window": 3, "lag": 1},
        validate=_series.validate, run=lambda *a: _shaped_result("series", "趋势与滑窗", _series.analyze(*a))),
    _features.ID: Method(
        id=_features.ID, title="条件、日期与分箱派生", hint="按条件选择列或常量，提取日期、相对事件天数与标签核对、按切点分箱，保留原表",
        aliases=("条件公式", "条件列", "分箱", "提取日期", "if", "case when", "bin"),
        applicable="逐行业务指标和分组键，算术和比率另用 derive.columns@1",
        not_applicable="跨行汇总", params=_features.PARAMS, result_shape="保留原列和顺序的可复用表",
        unknown_rule="条件无法判定时不给任一分支，分箱左闭右开。",
        example_args={"input": "orders", "formulas": [{"name": "month", "op": "date", "column": "date", "part": "month"}]},
        validate=_features.validate, run=lambda *a: _shaped_result("features", "业务派生列", _features.derive(*a))),
    _reshape.RESAMPLE: Method(
        id=_reshape.RESAMPLE, title="日历重采样", hint="按日、周、月末、季末或年末分桶，保留中间空桶",
        aliases=("重采样", "频率转换", "空桶", "按季", "resample"),
        applicable="对实际日期范围连续分桶，计行、非空、去重或求和。周一至周日。",
        not_applicable="不插值，不把无观测当真零。不用于同期群或滑窗。",
        params=_reshape.CALENDAR, result_shape="起止日、行数、有效、缺失、排除及结果。执行记录保留原行位置。",
        unknown_rule="缺失和错误日期单列。无有限值的 SUM 未知。只有明确另存时提供 save_as。",
        example_args=dict(input="orders", date_column="day", frequency="month", op="SUM", value="amount"),
        validate=_reshape.validate_calendar, run=_resample_table),
    _reshape.RESHAPE: Method(
        id=_reshape.RESHAPE, title="透视与逆透视", hint="pivot 长表转宽表，melt 宽表展开为长表，保留空值",
        aliases=("透视", "宽长", "宽表", "长表", "交叉表", "pivot", "melt", "unpivot"),
        applicable="同表按行标识、列键和值生成交叉表，或将指定列展开成键值行。",
        not_applicable="不直接连接多表，不自动选择重复键的聚合口径。",
        params=_reshape.SHAPE, result_shape="派生表、原行与列键映射、碰撞和信息损失说明",
        unknown_rule="空格未知。重复格须明确 op。仅明确另存时提供 save_as。",
        example_args=dict(input="orders", operation="pivot", index=["shop"], key="month", value="amount", op="SUM"),
        validate=_reshape.validate_shape, run=_reshape_table),
    _ordered_columns.ID: Method(
        id=_ordered_columns.ID, title="有序多列比较", hint="按指定列序比较等权或加权均值、相邻差和绝对差排名",
        aliases=("多列比较", "留存曲线", "相邻降幅", "按权重比较", "等权与加权"),
        applicable="同一输入上有明确顺序和可比口径的数值列",
        not_applicable="用零值推断未成熟，或用不同单位的列直接相减",
        params=_ordered_columns.PARAMS, result_shape="每列均值、权重和实际覆盖，相邻差和名次；回执保实际行号",
        unknown_rule="无有效观测或有效权重总和为零时均值未知；保留可算的列与差值",
        example_args={"input": "retention", "metrics": [{"column": "D1"}, {"column": "D2"}]},
        validate=_ordered_columns.validate, run=_compare_columns),
    _period_detail.ID: Method(
        id=_period_detail.ID, title="两期比较与观测覆盖", hint="比较同一闭自然日窗口的一个或多个合计及比率，各指标保留有效数与分母",
        aliases=("两期覆盖", "末期不完整", "两期每单成本", "两期比率", "两期比较"),
        applicable="一张表的两段自然日窗口，使用选定时区或一致时间基准",
        not_applicable="跨表比较或对原行比率取平均",
        params=_period_detail.PARAMS,
        result_shape="table 及 summary：各期覆盖、指标、公式、差和相对变化；原时间戳及行号在执行记录",
        unknown_rule="无有限样本、分母为零或覆盖没有依据时保留未知及原因；基期为零时仍交可算绝对差。",
        example_args=_periods.EXAMPLE, validate=_period_detail.validate, run=_compare_with_coverage),
    _multi.ID: Method(
        id=_multi.ID, title="多源独立分析与自然日联合", hint="逐源同批执行，或按自然日对齐全部必要来源",
        aliases=("逐源", "独立分析", "多源", "自然日对齐", "联合计算", "单位对齐", "各来源"),
        applicable="逐源独立计算。仅各自汇总可 group_by=[]。若还需跨表合计，保留实际共有的期间与单位键，"
                   "各源指标命名互异，唯一对齐后连接再派生。joint 只做自然日并列、求和或作差，不能把月份冒充日期。",
        not_applicable="无共同单位、度量、粒度和观测窗口的联合量，换汇或按键连接",
        params=_multi.PARAMS,
        result_shape="独立项按确切输入分别登记结果、范围或失败。联合表保各源真实值、联合所求和分源范围。",
        unknown_rule="无观测保留空，真实零保留。缺任一必要来源时联合计算不登记。并列表可交而所求联合量缺少依据时，"
                     "交接须各列一项，分别引用实际并列表和说明所求联合量的缺项。",
        example_args=_multi.EXAMPLE, example_inputs=_multi.EXAMPLE_INPUTS, independent_example=_multi.INDEPENDENT_EXAMPLE,
        validate=_multi.validate, run=_multi.align),
    _source_totals.ID: Method(
        id=_source_totals.ID, title="按来源汇总实收与笔数", hint="先核全局业务键 global_key，用户声明互斥也要核。无键再看声明。互斥与可加分别判断，未决选 ask",
        aliases=("跨来源合计", "多源合计", "各店实收", "门店合计"),
        applicable="每行粒度、金额定义、月份、实际币种均已核清的原始表；每个来源独立登记。",
        not_applicable="求去重用户数、跨币种加和、推断来源之间没有重叠",
        params=_source_totals.PARAMS, result_shape="独立逐源小计；条件齐备时另登记总计行数与原精度总额",
        unknown_rule="缺源、冲突或缺少独立性依据时保留成立的逐源小计，指出缺口，总计保持未知",
        example_args={"sources": ["source:A:v1", "source:B:v1"], "amount_column": "paid",
                      "unit_column": "currency", "month_column": "month", "additive_measure": "实收"},
        example_inputs=(("A", "source:A:v1"), ("B", "source:B:v1")),
        validate=_source_totals.validate, run=_source_totals.combine),
    _reconcile.ID: Method(
        id=_reconcile.ID, title="同会话两表对账", hint="获准的源表或已登记表按共同键查两边金额、抵消、重复、已定位和未解释差额",
        aliases=("对账", "勾稽", "核账", "未解释", "reconcile", "reconciliation"), applicable="两侧同口径可加金额，按键汇总后核差",
        not_applicable="币种或期间不同、比率、均值和跨组去重数不得直接相减或相加",
        params=_reconcile.PARAMS, result_shape="两侧原数、比较数、差额与未解释余额，逐键表，执行记录保各自原行",
        unknown_rule="重复或缺键只计一次，保留未解释余额。合计相同仍核成员，不推断业务归属。",
        example_args=_reconcile.EXAMPLE, example_inputs=_join.EXAMPLE_INPUTS, validate=_reconcile.validate,
        run=lambda *a: _shaped_result("reconciliation", "两表对账", _reconcile.reconcile(*a))),
    _regression.ID: Method(
        id=_regression.ID, title="调整关联与统计回归",
        hint="OLS与标准化因素、logit事件、Poisson或NB2次数及率、条件分位回归；同样本对照、交互及诊断图",
        aliases=("因素", "逻辑回归", "OLS", "分位数回归", "logit", "Poisson", "负二项", "NB2", "回归"),
        applicable="按结局选模型，估计已观测样本下的调整关联，类别需指定参照。控制变量一并放入features",
        not_applicable="新对象预测、因果识别或自动删除指定控制项", params=_regression.PARAMS,
        result_shape="summary 同一样本的未调整与调整估计、区间、诊断及适用对比，effects按行回查",
        unknown_rule="不满秩、分离、协方差或收敛异常分别给限制",
        example_args=dict(model="logit", unit="会员", features=["参与", "活跃"], outcome="续费", event=1,
                          references={"参与": 0, "活跃": 0}),
        validate=_regression.validate, run=_inference("regression", "统计回归", _regression.estimate)),
    _resampling.ID: Method(
        id=_resampling.ID, title="比率与单位重抽样", hint="合计之比与人均比率、Delta、均值或中位数差的独立或配对Bootstrap",
        aliases=("重抽", "Bootstrap", "比率", "中位数差", "Delta"), applicable="按单位归并，分子分母共同重抽，配对抽完整对",
        not_applicable="未确定独立单位、仅有组汇总无单位记录", params=_resampling.PARAMS,
        result_shape="summary 单位数、分量、点估计、Delta区间和重抽百分位区间、有效与无效次数",
        unknown_rule="分母为零、重抽退化或独立性不足时给限制", validate=_resampling.validate,
        example_args=dict(unit="用户", target="ratio", numerator="点击", denominator="曝光", seed=42),
        run=_inference("bootstrap", "单位重抽样", _resampling.estimate)),
    _families.ONE: Method(
        id=_families.ONE, title="单样本与固定目标", hint="均值用单样本t，事件率用精确二项，支持单侧",
        aliases=("单样本", "达标", "目标值", "二项"), applicable="一行一个独立单位，与事先固定常数比较",
        not_applicable="基线来自抽样时用两组或配对比较", params=_families.ONE_PARAMS,
        result_shape="summary 有效数、估计、相对目标差值、95%区间和p", unknown_rule="无样本或t退化时推断未知",
        example_args=dict(unit="人", outcome="金额", reference=10), validate=_families.validate,
        run=_inference("one_sample", "固定目标检验", _families.one)),
    _families.MULTI: Method(
        id=_families.MULTI, title="独立多组与多指标比较", hint="ANOVA、Welch、Kruskal或列联，指定对照或两两比较及Holm，可交比较表和区间图",
        aliases=("多组", "多版本", "ANOVA", "Holm", "两两"), applicable="一行一个独立单位，多组总体或指定比较",
        not_applicable="重复测量、未按单位聚合的明细", params=_families.MULTI_PARAMS,
        result_shape="summary overall总体及contrasts逐项结果、原始与Holm校正p", unknown_rule="缺组或方差退化时单列",
        example_args=dict(unit="人", group="版本", groups=["A", "B", "C"], outcomes=["金额"], test="welch", contrasts="control"),
        validate=lambda args, frames: _families.validate(args, frames, multi=True),
        run=_inference("multiple", "多组比较", _families.multiple)),
    _correlation.ID: Method(
        id=_correlation.ID, title="相关矩阵与有效样本数", hint="Pearson、Spearman 或 Kendall 系数与样本量双表，可作Holm筛选",
        aliases=("相关矩阵", "相关系数", "Pearson", "Spearman", "Kendall"),
        applicable="同表按指定列序，两列共同有效的行参与该对计算，Spearman 并列平均秩，Kendall tau-b",
        not_applicable="因果、控制其他因素后的回归、时间错位关联", params=_correlation.PARAMS,
        result_shape="同序两张完整表，coefficients 和 sample_sizes，分别引用。摘要附未定义范围。",
        unknown_rule="共同样本不足两条或任一列常量，含对角线，系数未知，保留实际样本量。",
        example_args=dict(columns=["X", "Y"], correlation_method="spearman", unit="记录"),
        validate=_correlation.validate, run=_matrices),
    _margins.ID: Method(
        id=_margins.ID, title="非劣效与等效检验", hint="独立均值差或率差与事前界限比较，单侧非劣或TOST",
        aliases=("非劣", "等效", "TOST"), applicable="独立两组，原方向绝对差及事前容忍界限",
        not_applicable="配对、相对界限或事后定界。规划走design.power@1", params=_margins.PARAMS,
        result_shape="summary 原差 difference 和 bounds 按 difference_direction。改善值 improvement、"
                     "改善区间 improvement_interval 和检验按 improvement_direction 与 improvement_bounds，正值为改善。",
        unknown_rule="缺界限不作达标判断",
        example_args=dict(group="组", groups=["A", "B"], outcome="时长", better="lower", bounds=[-3, 3], alpha=.05),
        validate=_margins.validate, run=_inference("margins", "界限检验", _margins.estimate)),
    _power.ID: Method(
        id=_power.ID, title="实验样本量、功效与MDE", hint="独立或配对均值和率，含功效和人数曲线、独立非劣等效规划，无文件 inputs=[]",
        aliases=("样本量", "功效", "最小可检出差异", "MDE", "power"),
        applicable="事前规划。明确设计、方向、显著性水平和变异或概率。按有效人数或完整对数计算。",
        not_applicable="实测效果、仅有前后边际率的配对设计", params=_power.PARAMS,
        result_shape="summary，假设、有效数、实际功效、可选招募人数或MDE。独立组按A递增，B向上取整。",
        unknown_rule="不可行方向或达不到目标时列明限制。缺失的重要假设不自动填值。",
        example_args=dict(design="independent_rate", solve="size", alternative="two-sided", alpha=.05,
                          power=.8, ratio=1, baseline=.1, delta=.02, loss=[.1, .1]),
        example_inputs=(), validate=_power.validate, run=_plan),
    _comparisons.AB: Method(
        id=_comparisons.AB, title="两组比较与检验",
        hint="独立或配对的均值、秩、转化率差及列联检验。一次核单位去重、原分配、串组、总体及分层分流、满窗结局与停试限制",
        aliases=("配对", "独立样本", "A/B", "两组比较", "串组", "Welch", "卡方", "Mann-Whitney", "t检验",
                 "转化率差", "McNemar", "Fisher", "两比例"),
        applicable="直接绑定原始明细的单位键和组序。原分配与实际接触分列时，assignment 给原组，group 给接触。"
                   "同一结局有多行用 unique，自动核去重、两版重叠人数与分母，按原组比较。设计未知只描述。",
        not_applicable="单期总量、多组、处理和对照的两期差中差",
        params=_comparisons.AB_PARAMS, result_shape="summary，组序、单位覆盖、差值、95%区间或列联表、实际检验及限制。effects 逐人回查。",
        unknown_rule="缺原分配的串组只描述，配对不足或标准误为零不估t推断。显式检验不适用时不替换。",
        example_args=dict(group="阶段", groups=["前", "后"], unit="用户", outcome="金额",
                          design="paired", aggregation="sum", target="mean"),
        independent_example=dict(group="接触", groups=["A", "B"], assignment="原组", unit="用户",
                                 outcome="转化", design="independent", aggregation="unique", target="rate", event=1),
        validate=_comparisons.validate, run=_comparison),
    _comparisons.DID: Method(
        id=_comparisons.DID, title="两期差中差 DID", hint="双重差分，四格、变化及不确定性和趋势图，缺格仍给已有格和可算变化",
        aliases=("双重差分", "差中差", "DID", "difference in differences"),
        applicable="每行一个观察，分组和时期各有两个指定值，结局为数值",
        not_applicable="单组前后变化、配对检验、验证平行趋势",
        params=_comparisons.DID_PARAMS, result_shape="summary，四格n、均值和方差，两组变化、点估计、独立四格近似SE、95%区间和双侧p",
        unknown_rule="缺格不估差中差，各格不足两条或标准误为零不估区间和p。",
        example_args=dict(group="组", groups=["对照", "处理"], period="时期", periods=["前", "后"],
                          outcome="销量", unit="门店"),
        validate=lambda args, frames: _comparisons.validate(args, frames, did=True), run=_comparison),
    _join.ID: Method(
        id=_join.ID, title="两表连接", hint="按真实键连接两份确切表，明确要求时另存并生成指定格式",
        aliases=("显式连接", "两表连接", "多父连接", "连接", "合并两张表", "join", "merge"),
        applicable="两个确切源表或已登记表，用共同列或左右键做 inner、left、right、outer",
        not_applicable="自然日汇总、按行追加或用相似名称自动猜键",
        params=_join.PARAMS,
        result_shape="table 与 summary，回执保实际行对、双方覆盖、输出列来源和重复键扩展。",
        unknown_rule="键的对应空值可以匹配；缺侧保为空。类型不一致时要求先明确转换。"
                     "只有用户要求另存时填写 save_as，明确替换另给当前确切结果引用。",
        example_args=_join.EXAMPLE, example_inputs=_join.EXAMPLE_INPUTS, validate=_join.validate, run=_join.join),
}


METHODS.update(_model_methods.methods(Method))


def get(method_id: str) -> Method | None:
    return METHODS.get(method_id)


def catalog(python: bool = True, *, include_all: bool = False) -> list[dict]:
    """从登记表取会话短提示或完整目录。"""
    entries = [{"id": method.id, "title": method.title, "hint": method.hint}
               for method in METHODS.values()]
    if python:
        entries.append(_python.hint())
    if not include_all:
        multi = next(item for item in entries if item["id"] == _multi.ID)
        multi["hint"] += "。联合按日并列、求和或作差，业务键连接用 join.tables@1"
    return entries


def signature(method_id: str, python: bool = True) -> dict | None:
    if method_id == _python.CONTRACT_ID:
        return _python.contract() if python else None
    method = METHODS.get(method_id)
    return method.signature() if method else None


def search(query: str, python: bool = True) -> list[dict]:
    """按登记身份和业务词排序，不匹配时给已有的 Python 入口。"""
    text = " ".join((query or "").casefold().split())
    words = [word for word in text.split() if len(word) >= 2]
    hits = []
    for method in METHODS.values():
        if text in (method.id.lower(), method.id.split("@")[0].lower()):
            priority, matched = (0, 0), ["精确 ID"]
        elif not text:
            priority, matched = (4, 0), ["登记目录"]
        else:
            contained = [alias for alias in method.aliases if alias.lower() in text]
            matched = [f"同义名「{alias}」" for alias in method.aliases
                       if alias in contained or (len(text) >= 2 and text in alias.lower())]
            if text == method.title.lower() or any(alias.lower() == text for alias in contained):
                priority = (1, 0)
                if text == method.title.lower():
                    matched.append("精确业务名")
            else:
                priority = (2, -max(map(len, contained))) if contained else (3, 0)
            if any(word in method.hint or word in method.applicable or word in method.title for word in words):
                matched.append("适用场景")
        if matched:
            hits.append((priority, {"id": method.id, "title": method.title, "hint": method.hint,
                                   "matched_by": matched, "not_applicable": method.not_applicable}))
    results = [item for _, item in sorted(hits, key=lambda hit: hit[0])]
    if python:
        matched = _python.matched(text)
        if matched or not results or not text:
            results.append({"id": _python.CONTRACT_ID, "title": _python.TITLE, "hint": _python.HINT,
                         "matched_by": matched or (["登记目录"] if not text else ["本次检索未命中，先按步骤查目录确认能力缺口"]),
                         "not_applicable": _python.NOT_APPLICABLE})
    return results
