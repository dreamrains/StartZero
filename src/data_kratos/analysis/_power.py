"""Prospective two-group and paired designs, with explicit planning inputs."""
import math
from fractions import Fraction

import numpy as np
from scipy import optimize, stats

from data_kratos.analysis import _margins
from data_kratos.analysis._types import finite_number
from data_kratos.contracts.errors import Invalid

ID = "design.power@1"
PARAMS = {
    "chart": {"enum": ["power", "size"], "description": "求人数同时画功效曲线可一次solve=size、chart=power、points给各A组人数，B按ratio向上取整。人数随差值用chart=size。n不是横轴范围。交接图种均为 chart_kind=line"},
    "points": {"type": "array", "description": "可指定横轴各点，功效曲线给有效A组人数或对数，人数曲线给预期差"},
    **_margins.OPTIONS,
    "daily": {"type": "array", "description": "按组每天预计可招募的新单位数，配对给一项，需明确loss"},
    "followup_days": {"type": "number", "description": "最后入组后还需随访的天数"},
    "design": {"enum": ["independent_mean", "paired_mean", "independent_rate", "paired_rate"]},
    "solve": {"enum": ["size", "power", "mde"]},
    "alternative": {"enum": ["two-sided", "greater", "less", "noninferiority", "equivalence"],
                    "description": "B−A或后减前。非劣或等效限独立两组，须给bounds和better"},
    "alpha": {"type": "number", "description": "显著性水平，小数"},
    "power": {"type": "number", "description": "size、mde 必填目标功效"},
    "n": {"type": "array", "description": "power、mde 必填有效人数[A,B]或[完整对数]"},
    "delta": {"type": "number", "description": "预期差B−A，率用小数。mde改给direction"},
    "direction": {"enum": ["increase", "decrease"], "description": "MDE目标方向"},
    "sd": {"type": "array", "description": "均值组内标准差[A,B]或[配对差标准差]"},
    "pooled": {"type": "boolean", "description": "仅独立均值共同方差假设"},
    "baseline": {"type": "number", "description": "独立率基准，配对率可选前期率"},
    "discordance": {"type": "number", "description": "配对二元转入率与转出率之和；delta为两者之差"},
    "ratio": {"type": "number", "description": "独立组求人数或指定曲线的B/A分配比。固定人数的主结果始终按n计算"},
    "loss": {"type": "array", "description": "各组流失率或[整对流失率]，未给不估招募"},
}


def validate(args, frames):
    if frames:
        raise Invalid("按明确假设规划请用 inputs=[]", ["inputs"])
    for k in args:
        if k not in PARAMS:
            raise Invalid(f"未知参数 {k}", ["args", k])
    for k in ("design", "solve", "alternative"):
        if args.get(k) not in PARAMS[k]["enum"]:
            raise Invalid(f"{k} 请选择 {PARAMS[k]['enum']}", ["args", k])
    paired = args["design"].startswith("paired")
    if not paired and "chart" in args and "ratio" in args and (
            not finite_number(args["ratio"]) or args["ratio"] <= 0):
        raise Invalid("人数曲线的分配比需为正", ["args", "ratio"])
    if "chart" in args and args["chart"] not in PARAMS["chart"]["enum"]:
        raise Invalid("请选择power或size", ["args", "chart"])
    if "points" in args:
        points = args["points"]
        if not isinstance(points, list) or not points or not all(
                finite_number(x) and (args.get("chart") == "size" or type(x) is int and x > 0) for x in points):
            raise Invalid("请给差值或正整数样本量序列", ["args", "points"])
    rate = args["design"].endswith("rate")
    size = args["solve"] == "size"
    mde = args["solve"] == "mde"

    def require(key, condition, message):
        if not condition:
            raise Invalid(message, ["args", key])

    def vector(key, check):
        v = args.get(key)
        length = 1 if paired else 2
        require(key, isinstance(v, list) and len(v) == length and all(finite_number(x) and check(x) for x in v),
                f"{key} 需 {length} 个合法值")

    for k in ("alpha", "power"):
        if k == "alpha" or args["solve"] != "power":
            require(k, finite_number(args.get(k)) and 0 < args[k] < 1, f"{k} 须在0与1之间")
    if size and not paired:
        require("ratio", finite_number(args.get("ratio")) and args["ratio"] > 0, "请给B/A分配比")
    if not size:
        vector("n", lambda x: type(x) is int and x >= (1 if rate else 2))
    if "loss" in args:
        vector("loss", lambda x: 0 <= x < 1)
    if "daily" in args:
        vector("daily", lambda x: x > 0)
        require("loss", "loss" in args, "估算招募时间需明确损耗率")
    if "followup_days" in args:
        require("followup_days", finite_number(args["followup_days"]) and args["followup_days"] >= 0,
                "随访天数须非负")
    if args["alternative"] in ("noninferiority", "equivalence"):
        require("design", not paired and not mde, "界限规划支持独立两组的样本量和功效")
        _margins.check(args, rate)
        require("bounds", len(args["bounds"]) == (2 if args["alternative"] == "equivalence" else 1),
                "等效给两个界限，非劣给一个不利界限")
    elif "bounds" in args or "better" in args:
        raise Invalid("界限检验请明确非劣或等效", ["args", "alternative"])
    if mde:
        require("direction", args.get("direction") in PARAMS["direction"]["enum"], "请给MDE方向")
    else:
        require("delta", finite_number(args.get("delta")), "请给预期差值")
    if not rate:
        vector("sd", lambda x: x > 0)
        if "pooled" in args:
            require("pooled", type(args["pooled"]) is bool and not paired, "仅独立均值可指定共同方差")
    else:
        if not paired or "baseline" in args:
            p = args.get("baseline")
            require("baseline", finite_number(p) and 0 <= p <= 1, "基准概率须在[0,1]")
        if paired:
            q = args.get("discordance")
            require("discordance", finite_number(q) and 0 <= q <= 1, "请给转入与转出概率之和")
        if not mde:
            lo, hi = _domain(args)
            require("delta", lo <= args["delta"] <= hi, "差异超出可行概率范围")
    return {**args, "input": None}


def _domain(a):
    if a["design"] == "paired_rate":
        q = a["discordance"]
        if "baseline" not in a:
            return -q, q
        base, discord = Fraction(str(a["baseline"])), Fraction(str(q))
        return max(-q, float(discord-2*base)), min(q, float(2*(1-base)-discord))
    if a["design"] == "independent_rate":
        return -a["baseline"], float(1-Fraction(str(a["baseline"])))
    return -math.inf, math.inf


def _conditional(d, q, delta, alpha, left, right):
    cut = stats.binom.ppf(alpha, d, .5)
    cut -= stats.binom.cdf(cut, d, .5) > alpha
    p = (1+delta/q)/2
    return (stats.binom.cdf(cut, d, p) if left else 0) + (stats.binom.sf(d-cut-1, d, p) if right else 0)


def _support(n, q):
    # Truncate only tails whose combined probability is at most 2e-14.
    first = max(1, int(stats.binom.ppf(1e-14, n, q)))
    last = int(stats.binom.isf(1e-14, n, q))
    return np.arange(first, last+1)


def _exact(n, q, delta, alpha, left, right):
    if not q:
        return 0.
    d = _support(n, q)
    return float(stats.binom.pmf(d, n, q) @ _conditional(d, q, delta, alpha, left, right))


def _paired_size(a, target):
    # Conditional power oscillates with the number of discordant pairs D.
    # Under a common sequence of Bernoulli trials D only increases with n.
    # E[max_{k<=D} power(k)] therefore bounds every earlier sample size.
    q = a["discordance"]
    left, right = a["alternative"] != "greater", a["alternative"] != "less"
    conditional = np.zeros(1)
    envelope = conditional

    def evaluate(n, upper):
        nonlocal conditional, envelope
        d = _support(n, q)
        if not d.size:
            return 2e-14 if upper else 0.
        if d[-1] >= len(conditional):
            new = np.arange(len(conditional), d[-1]+1)
            values = _conditional(new, q, a["delta"], a["alpha"]/(left+right), left, right)
            conditional = np.concatenate((conditional, values))
            envelope = np.maximum.accumulate(conditional)
        weights = stats.binom.pmf(d, n, q)
        return float(weights @ envelope[d])+2e-14 if upper else float(weights @ conditional[d])

    low, high = 0, 1
    while evaluate(high, True) < target:
        low, high = high, high*2
    while high-low > 1:
        middle = (low+high)//2
        if evaluate(middle, True) < target:
            low = middle
        else:
            high = middle
    while evaluate(high, False) < target:
        high += 1
    return high


def power(a, n, delta):
    if "bounds" in a:
        return _margins.planning_power(a, n, delta)
    left, right = a["alternative"] != "greater", a["alternative"] != "less"
    alpha = a["alpha"]/(left+right)
    if a["design"] == "paired_rate":
        return _exact(n[0], a["discordance"], delta, alpha, left, right)
    if a["design"] == "independent_rate":
        x, y = a["baseline"], a["baseline"]+delta
        pooled = (n[0]*x+n[1]*y)/sum(n)
        critical = stats.norm.isf(alpha)*math.sqrt(pooled*(1-pooled)*(1/n[0]+1/n[1]))
        se = math.sqrt(x*(1-x)/n[0]+y*(1-y)/n[1])
        if not se:
            return float((left and delta < -critical) or (right and delta > critical))
        return float((stats.norm.cdf((-critical-delta)/se) if left else 0)
                     + (stats.norm.sf((critical-delta)/se) if right else 0))
    terms = [s*s/m for s, m in zip(a["sd"], n)]
    if a.get("pooled"):
        df = sum(n)-2
        var = sum((m-1)*s*s for s, m in zip(a["sd"], n))/df
        se = math.sqrt(var*(1/n[0]+1/n[1]))
    else:
        df = sum(terms)**2/sum(t*t/(m-1) for t, m in zip(terms, n))
        se = math.sqrt(sum(terms))
    critical = stats.t.isf(alpha, df)
    return float((stats.nct.cdf(-critical, df, delta/se) if left else 0)
                 + (stats.nct.sf(critical, df, delta/se) if right else 0))


def _sizes(a, first):
    if a["design"].startswith("paired"):
        return [first]
    return [first, math.ceil(first*Fraction(str(a["ratio"])))]


def solve(a):
    design = a["design"]
    out = dict(assumptions={k: v for k, v in a.items() if k != "input"},
               limits=["事前假设下的规划，不能用来证明实际效果。"],
               method={"independent_mean": "合并方差非中心t" if a.get("pooled") else "Welch非中心t近似",
                       "paired_mean": "配对差非中心t", "independent_rate": "合并零假设两比例z近似",
                       "paired_rate": "精确McNemar，二项加权尾部误差≤2e-14"}[design])
    n, delta = a.get("n"), a.get("delta")
    target = a.get("power")
    if "bounds" in a:
        bounds = _margins.oriented(a)
        d = delta if a["better"] == "higher" else -delta
        out.update(method="按预期方差和Welch临界值作正态近似" if design.endswith("mean") else
                   "按预期两率与修正约束得分临界值作正态近似", improvement=d, improvement_bounds=bounds)
        out["limits"].append("按单侧条件或两侧共同拒绝域估算，未积分方差波动，小样本或稀疏率误差未量化。")
        if a["solve"] == "size" and not (d > bounds[0] and (len(bounds) == 1 or d < bounds[1])):
            out["limits"].append("预期真实差未落入要求的界内，不作达标人数保证。")
            return out
    if a["solve"] == "size":
        if (not delta and "bounds" not in a or a["alternative"] == "less" and delta > 0
                or a["alternative"] == "greater" and delta < 0):
            out["limits"].append("没有指定检验方向上的有效差异。")
            return out
        first = 1 if design.endswith("rate") else 2
        if design == "independent_mean":
            first = max(first, math.floor(1/Fraction(str(a["ratio"])))+1)
        lo, hi = first-1, first
        if design == "paired_rate":
            hi = _paired_size(a, target)
        else:
            while power(a, _sizes(a, hi), delta) < target:
                lo, hi = hi, hi*2
            while hi-lo > 1:
                mid = (hi+lo)//2
                if power(a, _sizes(a, mid), delta) >= target:
                    hi = mid
                else:
                    lo = mid
        n = _sizes(a, hi)
        if hi > first:
            previous = _sizes(a, hi-1)
            out.update(previous_n=previous, previous_power=power(a, previous, delta))
    elif a["solve"] == "mde":
        sign = 1 if a["direction"] == "increase" else -1
        lo, hi = _domain(a)
        begin, end = (max(0, lo), hi) if sign == 1 else (max(0, -hi), -lo)
        out["domain"] = [lo, hi] if math.isfinite(hi) else "按方向无上界"

        def residual(value):
            return power(a, n, sign*value)-target

        if math.isinf(end):
            end = max(a["sd"])
            if (sign == 1 and a["alternative"] == "less") or (sign == -1 and a["alternative"] == "greater"):
                out["limits"].append("方向与单侧检验相反。")
                return out
            while residual(end) < 0:
                end *= 2
        if begin > end or residual(end) < 0:
            out["limits"].append("可行域内无法达到目标功效。")
            return out
        delta = sign*(begin if residual(begin) >= 0 else optimize.brentq(residual, begin, end, xtol=1e-12))
        out["mde"] = delta
    out.update(n=n, total=sum(n), power=power(a, n, delta), delta=delta)
    if design.startswith("paired"):
        out["observations"] = 2*n[0]
    if design == "paired_rate":
        out.update(enter=(a["discordance"]+delta)/2, leave=(a["discordance"]-delta)/2)
    if "loss" in a:
        out["recruit"] = [math.ceil(m/(1-Fraction(str(loss)))) for m, loss in zip(n, a["loss"])]
        out["recruit_total"] = sum(out["recruit"])
        if "daily" in a:
            out["recruit_days"] = max(math.ceil(m/Fraction(str(f))) for m, f in zip(out["recruit"], a["daily"]))
            if "followup_days" in a:
                out["observation_days"] = out["recruit_days"]+a["followup_days"]
    return out
