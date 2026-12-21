"""Plot specifications and backing rows built from the current statistical fit."""
from fractions import Fraction

import pandas as pd

from data_kratos.analysis import _families, _power
from data_kratos.contracts.errors import Invalid


def _curve(a, s, kind):
    n = s.get("n")
    paired = a["design"].startswith("paired")
    if not n or "delta" not in s:
        return None
    ratio = a.get("ratio", 1 if paired else Fraction(n[1], n[0]))
    scenario = "完整配对" if paired else f"人数比 B/A={float(ratio):.5g}"
    if not paired:
        s["curve_ratio"] = float(ratio)
        if a["solve"] != "size" and _power._sizes({**a, "ratio": ratio}, n[0]) != n:
            s["limits"].append(f"主结果按 A={n[0]}、B={n[1]}。曲线另按{scenario}规划，同一A人数下功效可能不同。")
            scenario += f"（主结果 A={n[0]}、B={n[1]}）"
    unit = "有效对数" if paired else "A组有效人数"
    if kind == "power":
        points = a.get("points", sorted({max(2, round(n[0]*i/4)) for i in range(1, 9)}))
        rows = []
        for point in points:
            sizes = _power._sizes({**a, "ratio": ratio}, point)
            if not a["design"].endswith("rate") and min(sizes) < 2:
                value = None
            else:
                value = _power.power(a, sizes, s["delta"])
            rows.append([point, value, sum(sizes), s["delta"], *sizes[1:]])
        title = f"预期差 {s['delta']:.5g} · " + scenario
        columns = [unit, "功效", "有效总数", "预期差"] + ([] if paired else ["B组有效人数"])
        return title, pd.DataFrame(rows, columns=columns), dict(
            kind="line", x=unit, y="功效", guides=[a["power"]] if "power" in a else [])
    if "power" not in a:
        raise Invalid("人数曲线需要目标功效", ["args", "power"])
    points = a.get("points", sorted({s["delta"]*i/4 for i in range(2, 7)}))
    rows = []
    for point in points:
        b = {**a, "solve": "size", "delta": point, "ratio": ratio}
        lo, hi = _power._domain(b)
        r = _power.solve(b) if lo <= point <= hi else {}
        counts = r.get("n", [None]*len(n))
        rows.append([point, counts[0], r.get("total"), r.get("power"), *counts[1:]])
    columns = ["预期差", unit, "有效总数", "实际功效"] + ([] if paired else ["B组有效人数"])
    return f"目标功效 {a['power']:.1%} · {s['method']} · {scenario}", pd.DataFrame(
        rows, columns=columns), dict(kind="line", x="预期差", y=unit)


def _intervals(result, a):
    s = result.stats
    rows = []
    guides = [0]
    confidence = "逐项95%区间"
    if result.name in ("multiple", "comparison"):
        multi = result.name == "multiple"
        items = s["contrasts"] if multi else [s]
        if not items or not any("difference" in item for item in items):
            return None
        rank = items[0]["target"] == "distribution"
        table = result.table
        if table is None:
            table = _families.comparison_table({**s, "overall": []} if multi else s)
            measure = "秩双列相关" if rank else "差值"
            table.insert(1, measure, table.pop(measure))
        axes = dict(kind="scatter", x="比较", guides=guides)
        if multi:
            axes["group"] = "指标"
        if rank:
            return "秩双列相关 · 未估区间", table, dict(**axes, y="秩双列相关", unit="秩双列相关")
        units = set(table["单位"])
        return confidence, table, dict(**axes, y="差值", low="逐项95%下界", high="逐项95%上界",
                                       unit=(next(iter(units)) or "原尺度") if len(units) == 1 else "见底表单位")
    elif result.name == "margins":
        guides.extend(s["improvement_bounds"])
        confidence = f"{s['confidence']:.1%}" + ("单侧下界" if len(s["bounds"]) == 1 else "区间")
        if "point_direction" in s:
            confidence += " · " + s["point_direction"]
        effects = [dict(outcome=a["outcome"], groups=a["groups"] if a["better"] == "higher" else a["groups"][::-1],
                        difference=s.get("improvement"), ci95=s.get("improvement_interval"), n=s["n"],
                        sample_groups=s["groups"])]
    elif result.name == "bootstrap":
        effects = [dict(outcome=key, groups=a.get("groups"), difference=s[key]["estimate"], ci95=s[key]["ci95"],
                        n=s["n"]) for key in (s["target"], "unit_ratio_mean") if key in s]
        confidence = "Bootstrap 95%区间"
    elif result.name == "regression":
        fit = s.get("adjusted", {})
        for model in fit.get("quantiles", [fit]):
            for c in model.get("coefficients", [])[1:]:
                prefix = f"Q{model['quantile']} " if model.get("quantile") else ""
                rows.append([prefix+c["term"], c["estimate"], *(c["ci95"] or [None, None]), str(s["n"])])
        effects = []
        confidence = "回归系数95%区间（链接尺度）" if s["model"] in ("logit", "poisson", "nb2") else "回归系数95%区间"
    else:
        effects = [s]
    for r in effects:
        g = r.get("groups")
        label = r["outcome"]+(f" · {g[1]}−{g[0]}" if g else "")
        if "difference" not in r:
            continue
        counts = ("、".join(f"{k}={v}" for k, v in zip(r["sample_groups"], r["n"], strict=True))
                  if "sample_groups" in r else "/".join(map(str, r["n"])))
        rows.append([label, r["difference"], *(r.get("ci95") or [None, None]), counts])
    if not rows:
        return None
    unit = ("比例差" if "rates" in s or "event" in a else
            s.get("outcome_units", {}).get(a.get("outcome")) or s.get("outcome_unit") or "原尺度")
    if result.name == "regression":
        unit = {"logit": "对数赔率系数", "poisson": "对数均值系数", "nb2": "对数均值系数",
                "factor": "标准化系数"}.get(s["model"], "回归系数")
        if s.get("exposure"):
            unit = "对数发生率系数"
    table = pd.DataFrame(rows, columns=["比较", "估计", "下界", "上界", "有效数"])
    table["单位"] = unit
    table["区间口径"] = confidence
    return confidence, table, dict(
        kind="scatter", x="比较", y="估计", low="下界", high="上界", guides=guides, unit=unit)


def prepare(result, a):
    kind = a["chart"]
    if kind in ("power", "size"):
        return _curve(a, result.stats, kind)
    if kind == "trend":
        s = result.stats
        rows = [[str(c["period"]), c["mean"], str(c["group"]), c["n"]] for c in s["cells"]]
        return f"{a['outcome']} · 两期组均值（未验证平行趋势）", pd.DataFrame(
            rows, columns=["时期", "均值", "组别", "有效数"]), dict(kind="line", x="时期", y="均值", group="组别",
                                                         unit=s.get("outcome_unit") or "原列单位")
    if kind == "residual":
        details = result.effects.get("adjusted", {})
        if "fitted" not in details:
            return None
        return "联合样本 · 残差与拟合值", pd.DataFrame({"拟合值": details["fitted"], "残差": details["residual"],
                                                  "原行号": result.effects["rows"]}), dict(
            kind="scatter", x="拟合值", y="残差", guides=[0])
    return _intervals(result, a)

