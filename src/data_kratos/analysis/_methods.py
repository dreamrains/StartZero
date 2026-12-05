"""标准方法登记。描述文字、校验与受信实现引用同一份定义；提示从这里生成或与其版本校验。"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Callable

import numpy as np
import pandas as pd
from scipy import stats as scipy_stats

from data_kratos.analysis import _python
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
    count = len(array)
    out = {"rows_total": total, "missing": missing, "non_numeric": total - missing - int(len(numeric)),
           "nonfinite_excluded": int(len(numeric) - count), "valid": count,
           "zeros": int((array == 0).sum()) if count else 0,
           "mean": None, "std": None, "skew": None, "kurtosis": None,
           "min": None, "q25": None, "median": None, "q75": None, "max": None,
           "shapiro": None, "limits": []}
    if count == 0:
        out["limits"].append("没有有效观测，全部统计量未知")
        return out
    mean = float(array.mean())
    variance = float(((array - mean) ** 2).mean())
    q25, median, q75 = np.quantile(array, [0.25, 0.5, 0.75])
    out.update(mean=_round(mean), std=_round(math.sqrt(variance)), min=_round(array.min()),
               q25=_round(q25), median=_round(median), q75=_round(q75), max=_round(array.max()))
    if count >= 3 and variance > 0:
        centered = array - mean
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


def _validate_describe(args: dict, frames: dict[str, pd.DataFrame]) -> tuple[str, str]:
    unknown = sorted(set(args) - {"input", "column"})
    if unknown:
        raise Invalid(f"未知的参数：{', '.join(unknown)}", ["args", unknown[0]])
    name, column = args.get("input"), args.get("column")
    if not isinstance(name, str) or name not in frames:
        raise Invalid("input 须为本次 inputs 中的别名", ["args", "input"])
    if not isinstance(column, str) or column not in frames[name].columns:
        raise Invalid(f"列不存在：{column!r}", ["args", "column"])
    values = frames[name][column]
    numeric = pd.to_numeric(values, errors="coerce").dropna()
    if len(numeric) == 0 and values.notna().any():
        raise Invalid(f"列 {column!r} 不是数值列", ["args", "column"])
    return name, column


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
    validate: Callable
    run: Callable
    member: str = "summary"

    def signature(self) -> dict:
        return {"id": self.id, "title": self.title, "hint": self.hint, "aliases": list(self.aliases),
                "applicable": self.applicable, "not_applicable": self.not_applicable,
                "params": self.params, "result_shape": self.result_shape,
                "unknown_rule": self.unknown_rule,
                "example": {"mode": "method", "inputs": [{"name": "orders", "ref": "source:orders:v1"}],
                            "method": self.id, "args": {"input": "orders", "column": "amount"}}}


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
        validate=_validate_describe, run=describe_numeric),
}


def get(method_id: str) -> Method | None:
    return METHODS.get(method_id)


def catalog(python: bool = True) -> list[dict]:
    """工具定义里的方法短提示：业务名、精确版本 ID 和一条使用条件；默认入口的短提示排在后面。"""
    entries = [{"id": method.id, "title": method.title, "hint": method.hint} for method in METHODS.values()]
    return entries + [_python.hint()] if python else entries


def signature(method_id: str, python: bool = True) -> dict | None:
    if method_id == _python.CONTRACT_ID:
        return _python.contract() if python else None
    method = METHODS.get(method_id)
    return method.signature() if method else None


def search(query: str, python: bool = True) -> list[dict]:
    """按精确版本 ID、明确别名和适用场景短描述找候选；无匹配时返回空列表。"""
    text = (query or "").strip().lower()
    words = [word for word in re.findall(r"[\w\u4e00-\u9fff]+", text) if len(word) >= 2]
    hits = []
    for method in METHODS.values():
        if text in (method.id.lower(), method.id.split("@")[0].lower()):
            matched = ["精确 ID"]
        else:
            matched = [f"同义名「{alias}」" for alias in method.aliases
                       if alias.lower() in text or (len(text) >= 2 and text in alias.lower())]
            if any(word in method.hint or word in method.applicable or word in method.title for word in words):
                matched.append("适用场景")
        if matched:
            hits.append({"id": method.id, "title": method.title, "hint": method.hint,
                         "matched_by": matched, "not_applicable": method.not_applicable})
    if python:
        matched = _python.matched(text)
        if matched or not hits:
            hits.append({"id": _python.CONTRACT_ID, "title": _python.TITLE, "hint": _python.HINT,
                         "matched_by": matched or ["没有匹配的标准方法，可用默认入口"],
                         "not_applicable": _python.NOT_APPLICABLE})
    return hits[:5]
