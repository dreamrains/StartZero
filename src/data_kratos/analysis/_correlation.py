"""Pairwise-complete matrices. Both axes follow the caller's column order."""
import numpy as np
import pandas as pd
from scipy import stats

from data_kratos.analysis import _types
from data_kratos.analysis._families import holm
from data_kratos.analysis._table_args import column_ids, single_table
from data_kratos.contracts.errors import Invalid

ID = "correlation.matrix@1"
PARAMS = {
    "input": {"type": "string"},
    "view": {"enum": ["pairs", "tables", "scan"], "description": "只交完整表用tables；分析默认pairs全列对，宽表开放探索用scan扫描两向。均登记完整双表"},
    "targets": {"type": "array", "description": "指定目标时列出列名，首包列出这些列与其余列的全部关系"},
    "holm": {"type": "boolean", "description": "要求显著性筛选时填true，全部非对角唯一列对一起校正"},
    "columns": {"type": "array", "items": {"type": "string"}, "required": True,
                "description": "按交付顺序列出指标列名"},
    "correlation_method": {"enum": ["pearson", "spearman", "kendall"], "required": True},
    "unit": {"type": "string", "required": True, "description": "每行代表的观察单位，如记录、门店"},
}


def validate(args, frames):
    _, frame = single_table(args, frames, set(PARAMS))
    if not isinstance(args.get("holm", False), bool):
        raise Invalid("请指定是否作 Holm 校正", ["args", "holm"])
    columns = column_ids(args.get("columns"), frame.columns, ["args", "columns"])
    if args.get("view", "pairs") not in PARAMS["view"]["enum"]:
        raise Invalid("请选择pairs、tables或scan", ["args", "view"])
    if "targets" in args:
        column_ids(args["targets"], columns, ["args", "targets"])
    if args.get("correlation_method") not in PARAMS["correlation_method"]["enum"]:
        raise Invalid("选择 pearson、spearman 或 kendall", ["args", "correlation_method"])
    if not isinstance(args.get("unit"), str) or not args["unit"].strip():
        raise Invalid("请说明观察单位", ["args", "unit"])
    for i, name in enumerate(columns):
        _types.require_number_format(frame[name], ["args", "columns", i])
    return args


def _finite(series):
    for value in series:
        number = _types.number(value)
        yield np.nan if number is _types.INVALID else number


def matrices(args, frame):
    columns = args["columns"]
    method = args["correlation_method"]
    estimate = {"pearson": stats.pearsonr, "spearman": stats.spearmanr, "kendall": stats.kendalltau}[method]
    label = "指标"
    while label in columns:
        label += "_"
    size = len(columns)
    vectors = [np.fromiter(_finite(frame[c]), dtype=float) for c in columns]
    valid = [np.isfinite(v) for v in vectors]
    counts = np.zeros((size, size), dtype=int)
    coefficients = np.full((size, size), np.nan)
    undefined = []
    tests = []
    for i, x in enumerate(vectors):
        for j in range(i, size):
            mask = valid[i] & valid[j]
            n = int(mask.sum())
            counts[i, j] = counts[j, i] = n
            a, b = x[mask], vectors[j][mask]
            reason = None
            p = None
            if n < 2:
                reason = "有效观察不足两条"
            elif a.min() == a.max() or b.min() == b.max():
                reason = "共同样本中至少一列为常量"
            else:
                value = 1.0
                if i != j:
                    test = estimate(a, b)
                    value = float(test.statistic)
                    p = float(test.pvalue) if np.isfinite(test.pvalue) else None
                if np.isfinite(value):
                    coefficients[i, j] = coefficients[j, i] = value
                else:
                    reason = "数值退化"
            if reason:
                undefined.append(dict(pair=[columns[i], columns[j]], n=n, reason=reason))
            if i != j and args.get("holm"):
                tests.append(dict(pair=[columns[i], columns[j]], n=n, p=p,
                                  reason=reason or ("检验退化" if p is None else None)))

    def table(values):
        df = pd.DataFrame(values, columns=columns)
        df.insert(0, label, columns)
        return df

    scope = f"{method.title()} · 按{args['unit']}逐对取共同有效观察。系数无量纲，不能证明因果。"
    excluded = {name: (np.flatnonzero(~mask)+1).tolist() for name, mask in zip(columns, valid)
                if not mask.all()}
    summary = dict(input_rows=len(frame), columns=columns, correlation_method=method, unit=args["unit"],
                   sample_range=[int(counts.min()), int(counts.max())],
                   excluded={name: dict(count=len(rows), first_rows_1based=rows[:10]) for name, rows in excluded.items()},
                   undefined_upper_triangle=len(undefined), limits=[scope, "共同样本不足两条或任一列为常量时系数未知。"])
    effects = dict(undefined=undefined, excluded_rows=excluded)
    summary["relations"] = _relations(args, coefficients, counts, undefined)
    summary["observed_zeros"] = {c: int((v == 0).sum()) for c, v in zip(columns, vectors)}
    if summary["relations"]["two_observations"]:
        summary["limits"].append("仅两条共同有效观察时非恒定列的相关系数必为±1，不能说明关系稳定。")
    if tests:
        holm(tests)
        summary.update(hypotheses=len(tests), tests=tests)
        summary["limits"].append("全部非对角唯一列对做双侧 Holm 校正，未估项占位。小样本秩相关近似检验需谨慎。")
    return summary, effects, (("coefficients", f"{method.title()} 相关系数", table(coefficients)),
                              ("sample_sizes", f"每对有效样本数（{args['unit']}）", table(counts)))


def _relations(args, coefficients, counts, undefined):
    """Describe the same upper triangle that was registered, including undefined cells."""
    names = args["columns"]
    targets = set(args.get("targets", ()))
    view = "targets" if targets else args.get("view", "pairs")
    reasons = {tuple(item["pair"]): item["reason"] for item in undefined}
    i, j = np.triu_indices(len(names), k=1)
    r, n = coefficients[i, j], counts[i, j]
    finite = np.isfinite(r)
    result = dict(view=view, scanned=len(r), undefined=int((~finite).sum()),
                  zero=int((r == 0).sum()), positive=int((finite & (r > 0)).sum()),
                  negative=int((finite & (r < 0)).sum()), two_observations=int(((n == 2) & finite).sum()),
                  n_range=[int(n.min()), int(n.max())] if len(n) else None,
                  scope="扫描及展示数只计不同指标，每对一次。正负按严格大于或小于零，零另计。对角线另列。未展示项按两表ref及行号补读。")

    def cell(a, b):
        value = coefficients[a, b]
        item = dict(n=int(counts[a, b]), r=float(value) if np.isfinite(value) else None)
        if item["r"] is None:
            item["reason"] = reasons[names[min(a, b)], names[max(a, b)]]
        return item

    result["diagonal"] = {name: cell(a, a) for a, name in enumerate(names)}
    visible = np.zeros(len(r), dtype=bool)
    if view == "pairs":
        visible[:] = True
    elif view == "targets":
        selected = np.array([name in targets for name in names])
        visible = selected[i] | selected[j]
    elif view == "scan":
        # Cover each sample size, so perfect correlations on two points cannot hide broader support.
        extremes = []
        for size in np.unique(n):
            part = n == size
            row = dict(n=int(size), pairs=int(part.sum()), undefined=int((part & ~finite).sum()))
            for direction, select, best in [("positive", r > 0, max), ("negative", r < 0, min)]:
                subset = r[part & select]
                if subset.size:
                    value = float(best(subset))
                    ties = part & (r == value)
                    visible |= ties
                    row[direction] = dict(r=value, tied=int(ties.sum()), count=len(subset))
            extremes.append(row)
        result["by_common_n"] = extremes
        result["scope"] += "展示各样本量下正负极值及全部并列，省略其他列对。"
    pairs = {}
    for a, b in zip(i[visible], j[visible]):
        if names[b] in targets and names[a] not in targets:
            a, b = b, a
        pairs.setdefault(names[a], {})[names[b]] = cell(a, b)
    result.update(pairs=pairs, shown=int(visible.sum()), omitted=int((~visible).sum()))
    return result
