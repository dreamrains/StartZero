"""One-sample targets, independent group contrasts and shared Holm adjustment."""
from itertools import combinations
import math
from statistics import mean, variance

import pandas as pd
from scipy import stats

from data_kratos.analysis import _comparisons, _types
from data_kratos.analysis._table_args import column_id, column_ids, single_table
from data_kratos.contracts.errors import Invalid

ONE = "compare.target@1"
MULTI = "compare.multiple@1"
ONE_PARAMS = {
    "input": {"type": "string"},
    "outcome": {"type": "string", "required": True},
    "unit": {"type": "string", "required": True, "description": "一行一个独立单位，说明单位"},
    "reference": {"type": "number", "required": True, "description": "固定目标值，比例用0到1"},
    "event": {"description": "比例时填事件原值，省略即检验均值"},
    "alternative": {"enum": ["less", "greater", "two-sided"], "description": "实测相对目标，默认双侧"},
}
MULTI_PARAMS = {
    "chart": {"enum": ["interval"], "description": "按指定contrasts绘制组间差和逐项区间，Kruskal后续比较画秩双列相关点估计。交接图种 chart_kind=scatter"},
    "table": {"type": "boolean", "description": "要求交比较表时填true，登记逐项估计、区间与Holm校正p表，不自动出图"},
    "input": {"type": "string"}, "unit": ONE_PARAMS["unit"],
    "group": {"type": "string", "required": True},
    "groups": {"type": "array", "required": True, "description": "独立组原值，指定对照时首组为对照"},
    "outcomes": {"type": "array", "required": True, "description": "共用检验方法和比较集合的指标列"},
    "planned_shares": {"type": "array", "description": "按组序给随机分配概率，要求每行一个已分配独立单位，按原组全名单核SRM"},
    "test": {"enum": ["welch", "anova", "kruskal", "chi2"], "required": True,
             "description": "均值默认选Welch，方差齐用anova，分布用kruskal，类别或事件率用chi2"},
    "event": {"description": "二元率的事件原值，其他已知取值为非事件"},
    "contrasts": {"enum": ["control", "all", "none"], "description": "与首组比、全部两两、仅总体（默认）"},
}


def validate(args, frames, *, multi=False):
    params = MULTI_PARAMS if multi else ONE_PARAMS
    _, frame = single_table(args, frames, set(params))
    for k, desc in params.items():
        if k not in args and not desc.get("required"):
            continue
        if "enum" in desc and args.get(k) not in desc["enum"]:
            raise Invalid(f"可选 {desc['enum']}", ["args", k])
    if not isinstance(args.get("unit"), str) or not args["unit"].strip():
        raise Invalid("请说明每行观察单位", ["args", "unit"])
    if "event" in args and (not _types.scalar_kind(args["event"]) or args["event"] == ""):
        raise Invalid("请填事件原值", ["args", "event"])
    if multi:
        if not isinstance(args.get("table", False), bool):
            raise Invalid("请指定是否交表", ["args", "table"])
        column_id(args.get("group"), frame.columns, ["args", "group"])
        column_ids(args.get("outcomes"), frame.columns, ["args", "outcomes"])
        groups = args.get("groups")
        if (not isinstance(groups, list) or len(groups) < 2 or
                not all(_types.scalar_kind(g) and g != "" for g in groups) or
                len(set(map(_types.scalar_key, groups))) != len(groups)):
            raise Invalid("请按顺序给至少两个不同的组别原值", ["args", "groups"])
        if "event" in args and args["test"] != "chi2":
            raise Invalid("事件率用列联检验", ["args", "test"])
        if "planned_shares" in args:
            shares = args["planned_shares"]
            if (not isinstance(shares, list) or len(shares) != len(groups) or
                    not all(_types.finite_number(s) and s > 0 for s in shares) or not math.isclose(sum(shares), 1)):
                raise Invalid("请按组序给合计为1的正概率", ["args", "planned_shares"])
        return {**args, "contrasts": args.get("contrasts", "none")}
    column_id(args.get("outcome"), frame.columns, ["args", "outcome"])
    ref = args.get("reference")
    if not _types.finite_number(ref) or "event" in args and not 0 <= ref <= 1:
        raise Invalid("请明确固定目标，比例应介于0和1", ["args", "reference"])
    return {**args, "alternative": args.get("alternative", "two-sided")}


def holm(items):
    """Keep every planned hypothesis, including those with unknown p."""
    last = 0.
    for i, item in enumerate(sorted(items, key=lambda x: 2 if x["p"] is None else x["p"])):
        p = item["p"]
        if p is not None:
            last = max(last, min(1., (len(items)-i)*p))
        item["holm"] = None if p is None else last


def _values(args, frame, name, categorical):
    if not categorical:
        _types.require_number_format(frame[name], ["args", "outcomes" if "outcomes" in args else "outcome"])
    for row, x in enumerate(frame[name].tolist(), 1):
        if not pd.isna(x) and x != "":
            v = x if categorical else _comparisons._number(x)
            if v is not None:
                yield row, v


def one(args, frame):
    ref, alt = args["reference"], args["alternative"]
    rate = "event" in args
    valid = dict(_values(args, frame, args["outcome"], rate))
    n = len(valid)
    values = list(valid.values())
    limits = ["固定目标无抽样误差，要求行间独立。"]
    out = dict(input_rows=len(frame), n=n, excluded=len(frame)-n, reference=ref, alternative=alt,
               test="exact_binomial" if rate else "one_sample_t", estimate=None, difference=None,
               ci95=None, difference_ci95=None, p=None, limits=limits)
    if not n:
        limits.append("无有效观察。")
    else:
        if rate:
            k = values.count(args["event"])
            out.update(event=args["event"], events=k, estimate=k/n)
            test = stats.binomtest(k, n, ref, alternative=alt)
            ci = test.proportion_ci()
        else:
            out.update(estimate=mean(values), df=n-1)
            test = None
            if n > 1 and variance(values):
                test = stats.ttest_1samp(values, ref, alternative=alt)
                ci = test.confidence_interval()
            else:
                limits.append("样本不足或方差为零，t推断未知。")
        out["difference"] = out["estimate"]-ref
        if test is not None:
            out.update(statistic=float(test.statistic), p=float(test.pvalue),
                       ci95=[float(x) if _types.finite_number(float(x)) else None for x in ci])
            out["difference_ci95"] = [x-ref if x is not None else None for x in out["ci95"]]
            if alt != "two-sided":
                limits.append("单侧95%置信界，均值无界端用空值。")
    return out, {"valid_rows": list(valid)}


def _overall(test, groups):
    n = list(map(len, groups))
    out = dict(n=n, p=None, test=test, limits=[])
    if test == "chi2":
        out["requested"] = "chi2"
        if min(n):
            _comparisons._categories(out, groups, False)
        else:
            out["limits"].append("缺组，无法进行总体检验。")
        out["p"] = out.pop("p_two_sided", None)
        return out
    out["means"] = [mean(g) if g else None for g in groups]
    if not min(n):
        out["limits"].append("缺组，未缩减比较集合。")
        return out
    if test == "kruskal":
        if len(set().union(*groups)) == 1:
            out["limits"].append("所有值相同。")
            return out
        result = stats.kruskal(*groups)
        out.update(df=len(groups)-1, statistic=float(result.statistic), p=float(result.pvalue))
        out["limits"].append("秩检验不能直接解释为中位数差。")
        return out
    if min(n) < 2:
        out["limits"].append("每组至少需两条以估计方差。")
        return out
    v = list(map(variance, groups))
    k = len(n)
    if not max(v) or (test == "welch" and not min(v)):
        out["limits"].append("组内方差退化。")
        return out
    if test == "anova":
        f, p = stats.f_oneway(*groups)
        df2 = sum(n)-k
    else:
        weights = [m/s for m, s in zip(n, v)]
        total = sum(weights)
        center = sum(w*x for w, x in zip(weights, out["means"]))/total
        correction = sum((1-w/total)**2/(m-1) for w, m in zip(weights, n))/(k*k-1)
        df2 = 1/(3*correction)
        f = sum(w*(x-center)**2 for w, x in zip(weights, out["means"]))/(k-1)/(1+2*(k-2)*correction)
        p = stats.f.sf(f, k-1, df2)
    out.update(statistic=float(f), df=[k-1, df2], p=float(p))
    return out


def multiple(args, frame):
    labels, test = args["groups"], args["test"]
    sides = [_comparisons._index(v, labels) for v in frame[args["group"]]]
    overall, contrasts, members = [], [], {}
    for name in args["outcomes"]:
        groups = [dict() for _ in labels]
        for row, value in _values(args, frame, name, test == "chi2"):
            if (i := sides[row-1]) is not None:
                groups[i][row] = int(value == args["event"]) if "event" in args else value
        members[name] = [list(g) for g in groups]
        data = [list(g.values()) for g in groups]
        overall.append(dict(outcome=name, **_overall(test, data)))
        for i, j in combinations(range(len(labels)), 2):
            if args["contrasts"] == "none" or i and args["contrasts"] == "control":
                continue
            pair = [data[i], data[j]]
            item = dict(outcome=name, groups=[labels[i], labels[j]], n=list(map(len, pair)),
                        requested={"anova": "pooled_t", "welch": "welch"}.get(test, "auto"),
                        target="distribution" if test == "kruskal" else "mean", limits=[] if all(pair) else ["缺组"])
            if test != "chi2":
                _comparisons._continuous(item, pair, False)
            elif "event" in args:
                item.update(target="rate")
                _comparisons.binary(item, pair, False, 1)
                item["event"] = args["event"]
            else:
                item.update(target="category")
                _comparisons._categories(item, pair, False)
            item["p"] = item.pop("p_two_sided", None)
            contrasts.append(item)
    holm(overall)
    holm(contrasts)
    result = dict(input_rows=len(frame), groups=labels, unit=args["unit"], overall=overall,
                contrasts=contrasts, event=args.get("event"),
                limits=["按指标取有效独立行。总体与指定组间比较各跨指标做Holm，未估项占位。区间为逐项区间。",
                        "差值为后组减前组，总体显著不能定位具体差异。"])
    if "planned_shares" in args:
        counts = [sides.count(i) for i in range(len(labels))]
        expected = [sum(counts)*p for p in args["planned_shares"]]
        result["srm"] = dict(allocated=counts, expected=expected, outside=sides.count(None), p=None)
        if sum(counts):
            test = stats.chisquare(counts, expected)
            result["srm"].update(statistic=float(test.statistic), df=len(labels)-1, p=float(test.pvalue))
        if min(expected) < 5:
            result["limits"].append("分流有期望人数小于5的组，拟合优度近似需谨慎。")
    return result, {"rows": members}


def comparison_table(summary):
    rows = []
    multiple = "overall" in summary
    items = [*summary["overall"], *summary["contrasts"]] if multiple else [summary]
    rank = any(item.get("target") == "distribution" or item.get("test") == "kruskal" for item in items)
    for item in items:
        levels = item.get("groups")
        label = f"{levels[1]}−{levels[0]}" if levels else "总体"
        interval = item.get("ci95") or [None, None]
        sizes = "、".join(f"{g}={n}" for g, n in zip(levels or summary["groups"], item["n"], strict=True))
        unit = summary.get("outcome_unit") or summary.get("outcome_units", {}).get(item["outcome"])
        if rank:
            label = f"{levels[1]} 相对 {levels[0]}" if levels else "总体（无组间效应）"
            effect = [item.get("rank_biserial"), item.get("superiority"), item.get("difference"),
                      unit, item.get("interval_reason", "不适用")]
        else:
            effect = [item.get("difference"), *interval, "比例差" if "rates" in item else unit]
        method = item.get("test")
        if item.get("p_method"):
            method = f"{method} · {item['p_method']}"
        rows.append([item["outcome"], label, sizes, method, *effect,
                     item.get("statistic"), item.get("p", item.get("p_two_sided")),
                     *([item["holm"]] if multiple else [])])
    measures = (["秩双列相关", "优势概率（平局计半）", "描述性均值差", "均值差单位", "区间"] if rank else
                ["差值", "逐项95%下界", "逐项95%上界", "单位"])
    table = pd.DataFrame(rows, columns=["指标", "比较", "各组有效数", "方法", *measures,
                                        "统计量", "原始p", *(["Holm校正p"] if multiple else [])])
    if rank and summary.get("design") == "paired":
        return table.drop(columns=["优势概率（平局计半）"])
    return table

