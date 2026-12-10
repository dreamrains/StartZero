"""标准方法登记。描述文字、校验与受信实现引用同一份定义；提示从这里生成或与其版本校验。"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable

import numpy as np
import pandas as pd
from scipy import stats as scipy_stats

from data_kratos.analysis import _aggregate, _cleaning, _derive, _explore, _join, _multi, _period_detail, _periods, _python, _transform, _types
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
    values = frames[name][column]
    if values.map(lambda value: isinstance(value, (dict, list))).any():
        raise Invalid(f"列 {column!r} 含结构值，请先显式取字段或转换", ["args", "column"])
    _types.require_number_format(values, ["args", "column"])
    numeric = pd.to_numeric(values, errors="coerce").dropna()
    if len(numeric) == 0 and values.notna().any():
        raise Invalid(f"列 {column!r} 不是数值列", ["args", "column"])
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


def _describe(args: dict, frame: pd.DataFrame, adopted: dict) -> MethodResult:
    column = args["column"]
    stats = describe_numeric(frame[column])
    sample = {key: stats[key] for key in ("rows_total", "valid", "missing", "non_numeric", "nonfinite_excluded", "zeros")}
    scope = (f"共 {stats['rows_total']} 行；有效 {stats['valid']}，缺失 {stats['missing']}，"
             f"非数值 {stats['non_numeric']}，非有限排除 {stats['nonfinite_excluded']}；"
             f"观测零计入有效值（本次 {stats['zeros']} 个）")
    return MethodResult(f"describe_{column}", f"{column} 的数值分布（describe.numeric@1）", scope, stats, sample)


def _compare(args: dict, frame: pd.DataFrame, adopted: dict) -> MethodResult:
    stats = _periods.compare(args, frame, adopted)
    a, b = stats["period_a"], stats["period_b"]
    unit = stats["unit"] or "单位未提供"
    scope = (f"基期 {a['start']} 至 {a['end']}，对比期 {b['start']} 至 {b['end']}，"
             f"均含首尾自然日。按有限有效值求和，{unit}。")
    return MethodResult("period_comparison", f"{args['metric_column']} 两期比较（{_periods.ID}）", scope, stats,
                        {key: stats[key] for key in ("period_a", "period_b", "coverage")})


def _diagnose_types(args: dict, frame: pd.DataFrame, adopted: dict) -> MethodResult:
    stats = _cleaning.diagnose(args, frame)
    return MethodResult("type_diagnostics", "类型诊断", f"{len(args['columns'])} 列，原表 {len(frame)} 行，按整列诊断",
                        stats, {"input_rows": len(frame), "output_rows": len(frame)})


def _convert_types(args: dict, frame: pd.DataFrame, adopted: dict) -> MethodResult:
    table, stats, effects = _cleaning.convert(args, frame)
    scope = f"原表 {len(frame)} 行，结果 {len(table)} 行，逐列记录实际转换、坏值和新增缺失"
    return MethodResult("converted", "类型转换结果", scope, stats,
                        {key: stats[key] for key in ("input_rows", "output_rows")}, table, effects)


def _handle_missing(args: dict, frame: pd.DataFrame, adopted: dict) -> MethodResult:
    table, stats, effects = _cleaning.missing(args, frame)
    scope = f"原表 {len(frame)} 行，结果 {len(table)} 行，填补 {stats['filled']} 个单元格，删除 {stats['deleted_rows']} 行"
    return MethodResult("missing_processed", "缺失处理结果", scope, stats,
                        {key: stats[key] for key in ("input_rows", "output_rows", "filled", "deleted_rows")}, table, effects)


def _transform_table(args: dict, frame: pd.DataFrame, adopted: dict) -> MethodResult:
    table, stats, effects = _transform.transform(args, frame, adopted)
    scope = f"原表 {len(frame)} 行，按要求依次变换后保留 {len(table)} 行、{len(table.columns)} 列"
    return MethodResult("transformed", "单源变换结果", scope, stats,
                        {key: stats[key] for key in ("input_rows", "output_rows", "excluded_rows")}, table, effects)


def _group_table(args: dict, frame: pd.DataFrame, adopted: dict) -> MethodResult:
    table, stats, effects = _aggregate.aggregate(args, frame, adopted)
    basis = f"按 {', '.join(args['group_by'])} 分组" if args["group_by"] else "整表汇总"
    scope = f"{basis}，输入 {len(frame)} 行，返回 {len(table)}／{stats['groups_total']} 组"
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
    stats = _explore.distribution(args, frame, _describe_finite)
    return MethodResult("distributions", "多列数值分布", f"{len(frame)} 行，逐列计算 {len(args['columns'])} 列有限值分布",
                        stats, {"rows_total": len(frame), "columns": args["columns"]})


def _top_rows(args: dict, frame: pd.DataFrame, adopted: dict) -> MethodResult:
    table, stats, effects = _explore.top(args, frame, adopted)
    scope = f"按 {args['sort_by']} 排序，输入 {len(frame)} 行，实际返回 {stats['output_rows']} 行，缺值置尾"
    return MethodResult("top_rows", args.get("save_as", "Top N 排名"), scope, stats,
                        {key: stats[key] for key in ("input_rows", "output_rows")}, table, effects)


def _compare_with_coverage(args: dict, frame: pd.DataFrame, adopted: dict) -> MethodResult:
    table, stats, effects = _period_detail.compare(args, frame, adopted)
    a, b = stats["period_a"], stats["period_b"]
    scope = (f"基期 {a['start']} 至 {a['end']}，对比期 {b['start']} 至 {b['end']}，均含首尾自然日。"
             f"对比期覆盖：{b['collection_note']}")
    return MethodResult("period_comparison", f"{args['metric_column']} 两期比较（{_period_detail.ID}）", scope, stats,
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
    inline_hint: bool = True
    example_inputs: tuple = (("orders", "source:orders:v1"),)
    independent_example: dict | None = None

    def signature(self) -> dict:
        example = {"mode": "method", "inputs": [{"name": name, "ref": ref} for name, ref in self.example_inputs],
                   "method": self.id, "args": self.example_args}
        return {"id": self.id, "title": self.title, "hint": self.hint, "aliases": list(self.aliases),
                "applicable": self.applicable, "not_applicable": self.not_applicable,
                "params": self.params, "result_shape": self.result_shape,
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
        validate=_cleaning.validate_diagnose, run=_diagnose_types, inline_hint=False),
    "convert.types@1": Method(
        id="convert.types@1", title="类型转换", hint="执行声明转换，或在明确要求时自动转换",
        aliases=("类型转换", "转换类型", "自动转换", "百分数转小数", "后缀换算"),
        applicable="一张表的显式类型转换，或用户明确要求的自动类型转换",
        not_applicable="仅做诊断、缺失值填补或多表转换",
        params={"input": _OP_INPUT, "auto": {"type": "boolean", "description": "仅用户要求自动转换时填 true"},
                "columns": _OP_COLUMNS,
                "conversions": {"type": "array", "description": "显式规则，与 auto 互斥",
                                "items": {"type": "object", "required": ["column", "target_type", "on_error"],
                                          "properties": {"column": {"type": "string"},
                                                         "target_type": {"type": "string", "enum": list(_types.TARGETS)},
                                                         "on_error": {"enum": list(_types.BAD_VALUES)},
                                                         "format": {"type": "string", "description": "datetime 须声明日期格式；数字、百分数和后缀数可声明 decimal_point 或 decimal_comma"}}}}},
        result_shape="table 及 summary：原行数、结果行数、逐列成功／失败／原缺失／新增缺失、自动跳过项",
        unknown_rule="显式坏值按 keep 或 null 处理。自动采用要求整列可校验，保留歧义或混杂列并记录原因。",
        example_args={"input": "orders", "conversions": [{"column": "amount", "target_type": "numeric", "on_error": "null"}]},
        validate=_cleaning.validate_convert, run=_convert_types, inline_hint=False),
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
        validate=_cleaning.validate_missing, run=_handle_missing, inline_hint=False),
    "transform.table@1": Method(
        id="transform.table@1", title="单源筛选、排序和选列", hint="在单表上按指定顺序筛选、排序、选列或重命名",
        aliases=("筛选", "排序", "选列", "重命名", "单源变换"),
        applicable="一张可读源表或登记结果表上的有序行列变换",
        not_applicable="多表连接、基础聚合或派生计算",
        params={"input": _OP_INPUT, "steps": {"type": "array", "required": True,
                "items": {"type": "object"},
                "description": "依次使用 {op:filter,where:{column,operator,value}}、{op:sort,keys:[{column,direction,nulls}]}、"
                               "{op:select,columns:[列 ID]}、{op:rename,columns:{旧列:新列}}。where 可用 all 或 any 组合。"
                               "operator 支持 eq/ne/lt/le/gt/ge、is_null/is_not_null；空判断省略 value。"
                               "排序方向 asc/desc，空值位置 first/last，默认 asc/last。"}},
        result_shape="table 及 summary：实际行列、每步变化、输出对应的输入行及重命名映射",
        unknown_rule="仅保留条件成立的行。不能比较的值按未知处理；空筛选登记为零行且保留列。",
        example_args={"input": "orders", "steps": [{"op": "filter", "where": {"column": "amount", "operator": "ge", "value": 0}},
                                                       {"op": "sort", "keys": [{"column": "amount", "direction": "desc"}]}]},
        validate=_transform.validate, run=_transform_table, inline_hint=False),
    "aggregate.groups@1": Method(
        id="aggregate.groups@1", title="基础分组聚合", hint="按实际分组键计算行数、非空数、唯一值数及有限数值聚合",
        aliases=("分组", "基础分组", "分组聚合", "分组统计", "按组求和", "按组汇总", "每组多少行", "非空计数", "唯一值数", "nunique"),
        applicable="一张表按一个或多个键计算 SIZE、COUNT、NUNIQUE、SUM、MEAN、MIN、MAX",
        not_applicable="跨表汇总或重采样",
        params={"input": _OP_INPUT, "group_by": {**_OP_COLUMNS, "required": True,
                "description": "分组列 ID；显式空数组表示整表汇总"},
                "aggregations": {"type": "array", "required": True,
                                 "items": {"type": "object"},
                                 "description": "每项为 {name,op,column}，op 使用 SIZE/COUNT/NUNIQUE/SUM/MEAN/MIN/MAX，"
                                                "SIZE 只用 name、op，其余必须给出 column。"},
                "order_by": {"type": "array", "items": {"type": "object"},
                             "description": "按输出列给出 [{column,direction,nulls}]，省略沿分组首次出现次序"},
                "limit": {"type": "integer", "minimum": 1, "description": "可选，按实际顺序保留前若干组，省略交全部"}},
        result_shape="table 及 summary：实际分组、排序、组数、逐组有效／缺失／排除口径",
        unknown_rule="保留空分组键，数值聚合仅用有限数值，无有效值时未知。",
        example_args={"input": "orders", "group_by": ["order_date"],
                      "aggregations": [{"name": "rows", "op": "SIZE"}, {"name": "amount_total", "op": "SUM", "column": "amount"}]},
        validate=_aggregate.validate, run=_group_table),
    "derive.columns@1": Method(
        id="derive.columns@1", title="一层派生列", hint="用同一表的两个已绑定原列登记差、比、百分比、百分点、和或积",
        aliases=("派生列", "派生", "百分点", "相对增幅", "两列相乘", "两列差值"),
        applicable="一张表的两列一次算术，保留原列和行数，新增列可续用",
        not_applicable="跨表、公式链或隐含分母",
        params={"input": _OP_INPUT, "formulas": {"type": "array", "required": True,
                "items": {"type": "object"}, "description": "每项为 {name,op,left,right}。op 支持 "
                "difference/ratio/percentage/relative_change/percentage_points/sum/product。left 和 right 均为原列 ID。"
                "percentage_points 以比例小数作差后乘 100；relative_change 以 right 绝对值为基准后乘 100。"}},
        result_shape="table 及 summary：实际父表、公式、分母、单位、窗口及逐列缺项",
        unknown_rule="缺失、非数值、零分母或不相容的已确认单位给出准确缺口，未实算的值保持未知。",
        example_args={"input": "orders", "formulas": [{"name": "change_pp", "op": "percentage_points", "left": "after", "right": "before"}]},
        validate=_derive.validate, run=_derive_columns, inline_hint=False),
    _explore.PROFILE: Method(
        id=_explore.PROFILE, title="基础画像和质量诊断", hint="按列核对原类型、说明、常量和 IQR。非常量列仍可有重复值",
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
        id=_explore.TOP, title="Top N 原记录排行", hint="稳定排名，按原精度返回前 N 行；明确要求另存时登记子表",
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
    _period_detail.ID: Method(
        id=_period_detail.ID, title="两期比较与观测覆盖", hint="比较闭自然日窗口的合计或分子合计／分母合计，保留时间戳和采集覆盖",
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
        applicable="显式指定各输入单独的分析，或对全部输入按自然日并列、求和或作差",
        not_applicable="无共同单位、度量、粒度和观测窗口的联合量，换汇或按键连接",
        params=_multi.PARAMS,
        result_shape="独立项按确切输入分别登记结果、范围或失败。联合表保各源真实值、联合所求和分源范围。",
        unknown_rule="无观测保留空，真实零保留。缺任一必要来源时联合计算不登记。并列表可交而所求联合量缺少依据时，"
                     "交接须各列一项，分别引用实际并列表和说明所求联合量的缺项。",
        example_args=_multi.EXAMPLE, example_inputs=_multi.EXAMPLE_INPUTS, independent_example=_multi.INDEPENDENT_EXAMPLE,
        validate=_multi.validate, run=_multi.align),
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


def get(method_id: str) -> Method | None:
    return METHODS.get(method_id)


def catalog(python: bool = True, *, include_all: bool = False) -> list[dict]:
    """从登记表取会话短提示或完整目录。"""
    entries = [{"id": method.id, "title": method.title, "hint": method.hint}
               for method in METHODS.values() if include_all or method.inline_hint]
    if python:
        entries.append(_python.hint())
    if not include_all:
        grouping = next(item for item in entries if item["id"] == "aggregate.groups@1")
        grouping["hint"] += "。需要先剔除行再分组时，可先执行 transform.table@1，再用其登记表的 result: 引用作本方法的输入。"
        cleaning = METHODS["clean.missing@1"]
        entries.append({"id": cleaning.id, "title": cleaning.title, "hint": cleaning.hint})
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
                         "matched_by": matched or (["登记目录"] if not text else ["没有匹配的标准方法，可用默认入口"]),
                         "not_applicable": _python.NOT_APPLICABLE})
    return results
