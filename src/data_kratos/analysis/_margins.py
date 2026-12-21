"""Prespecified absolute margins. Internally positive differences mean improvement."""
import math

from scipy import optimize, stats

from data_kratos.analysis import _comparisons, _types
from data_kratos.analysis._table_args import single_table
from data_kratos.contracts.errors import Invalid

ID = "compare.margins@1"
OPTIONS = {
    "better": {"enum": ["higher", "lower"], "description": "越高或越低越好"},
    "bounds": {"type": "array", "description": "始终按第二组减第一组填事前界限。非劣时越低越好且最多增加3填[3]，"
               "越高越好且最多减少3填[-3]。等效填[下界,上界]。率用绝对差小数"},
}
PARAMS = {**_comparisons.BASE, **OPTIONS,
          "chart": _comparisons.AB_PARAMS["chart"],
          "unit": {"type": "string", "description": "独立单位ID列，一行一个独立单位可省略"},
          "aggregation": _comparisons.AB_PARAMS["aggregation"],
          "assignment": _comparisons.AB_PARAMS["assignment"],
          "alpha": {"type": "number", "required": True, "description": "单侧显著性水平"},
          "event": {"description": "率差给事件原值，不填按均值差"}}


def oriented(a):
    bounds = a["bounds"]
    return bounds if a["better"] == "higher" else [-x for x in reversed(bounds)]


def check(a, rate):
    if a.get("better") not in OPTIONS["better"]["enum"]:
        raise Invalid("请注明改善方向", ["args", "better"])
    b = a.get("bounds")
    if (not isinstance(b, list) or len(b) not in (1, 2) or
            not all(_types.finite_number(x) and (not rate or abs(x) < 1) for x in b) or
            (len(b) == 2 and b[0] >= b[1])):
        raise Invalid("请给事前非劣界限或有序等效上下界，率差用小数", ["args", "bounds"])
    if not _types.finite_number(a.get("alpha")) or not 0 < a["alpha"] < .5:
        raise Invalid("请给小于0.5的正单侧显著性水平", ["args", "alpha"])


def validate(args, frames):
    _, frame = single_table(args, frames, set(PARAMS))
    check(args, "event" in args)
    if "assignment" in args and "unit" not in args:
        raise Invalid("按原分配归组需要独立单位键", ["args", "unit"])
    fields = {k: v for k, v in args.items() if k in _comparisons.AB_PARAMS}
    fields.update(design="independent", unit=args.get("unit", args["group"] if "group" in args else None))
    _comparisons.validate(fields, frames)
    return args


def _score_se(n, observed, null):
    # p_B = p_A + null. Concavity puts the optimum at a boundary or the unique score root.
    lower, upper = max(0., -null), min(1., 1-null)

    def score(p):
        total = 0.
        for m, q, x in zip(n, observed, (p, p+null)):
            if x <= 0:
                if q:
                    return math.inf
                total -= m
            elif x >= 1:
                if q < 1:
                    return -math.inf
                total += m
            else:
                total += m*(q-x)/(x*(1-x))
        return total

    if lower == upper or score(lower) <= 0:
        p = lower
    elif score(upper) >= 0:
        p = upper
    else:
        p = optimize.brentq(score, lower, upper, xtol=1e-15)
    fitted = [p, min(1., max(0., p+null))]
    var = sum(x*(1-x)/m for x, m in zip(fitted, n))*sum(n)/(sum(n)-1)
    return math.sqrt(var), fitted


def _rate_interval(n, rates, d, critical):
    def limit(sign):
        edge = -1. if sign < 0 else 1.
        if edge == d:
            return edge
        def residual(bound):
            se, _ = _score_se(n, rates, bound)
            return abs(d-bound)-critical*se
        # Constant samples can have zero variance exactly at the point estimate.
        inner = d+sign*1e-12
        if sign*(edge-inner) <= 0 or residual(inner) >= 0:
            return d
        return optimize.brentq(residual, min(inner, edge), max(inner, edge), xtol=1e-14)
    return [limit(-1), limit(1)]


def estimate(a, frame):
    reverse = a["better"] == "lower"
    rate = "event" in a
    fields = {k: v for k, v in a.items() if k in _comparisons.AB_PARAMS}
    fields.update(design="independent", target="rate" if rate else "mean", test="auto")
    if "unit" not in fields:
        key = "原始行号"
        while key in frame:
            key += "_"
        fields["unit"] = key
        frame = frame.assign(**{key: range(1, len(frame)+1)})
    result, effects = _comparisons.compare(fields, frame)
    bounds, alpha = oriented(a), a["alpha"]
    both = len(bounds) == 2
    out = {k: result[k] for k in ("input_rows", "unit_key", "groups", "n", "assigned", "basis", "outcome",
                                  "aggregation", "means", "events", "event", "rates", "difference", "excluded",
                                  "missing_outcomes", "unresolved_assignment", "exposed", "exposed_union",
                                  "no_exposure", "other_group_only", "crossed_by_assignment", "overlap", "limits")
           if k in result}
    first, second = a["groups"]
    out.update(alpha=alpha, bounds=a["bounds"], improvement_bounds=bounds,
               difference_direction=f"{second}−{first}", better=a["better"],
               improvement_direction=f"{first}−{second}" if reverse else f"{second}−{first}",
               hypothesis="TOST" if both else "非劣效", method="约束得分 N/(N−1)" if rate else "Welch t",
               confidence=1-(2 if both else 1)*alpha, supported=None)
    if not result.get("ci95"):
        out["limits"].append("缺少可用的独立差异推断，无法检验界限。")
        return out, effects
    d = result["difference"]*(-1 if reverse else 1)
    out["improvement"] = d
    relation = "高于" if result["difference"] > 0 else "低于" if result["difference"] < 0 else "等于"
    metric = "事件率" if rate else "均值"
    out["point_direction"] = (f"样本{metric} {second}{relation}{first}，"
                              f"改善值为正表示{second}优于{first}")
    if rate:
        n = result["n"][::-1] if reverse else result["n"]
        rates = result["rates"][::-1] if reverse else result["rates"]
        interval = _rate_interval(n, rates, d, float(stats.norm.isf(alpha)))
        dist = stats.norm
    else:
        out.update(se=result["se"], df=result["df"])
        dist = stats.t(result["df"])
        radius = float(dist.isf(alpha))*result["se"]
        interval = [d-radius, d+radius]
    out["improvement_interval"] = interval if both else [interval[0], None]
    out["tests"] = []
    for i, bound in enumerate(bounds):
        test = dict(side="upper" if i else "lower", bound=bound, p=None, passed=None)
        if rate:
            se, fitted = _score_se(n, rates, bound)
            test.update(constrained_rates_AB=fitted[::-1] if reverse else fitted, se=se)
            if min(fitted) == 0 or max(fitted) == 1:
                out["limits"].append(f"{bound}处受约束概率在边界，近似需谨慎。")
        else:
            se = result["se"]
        if se:
            statistic = (d-bound)/se
            p = float(dist.cdf(statistic) if i else dist.sf(statistic))
            inside = interval[i] < bound if i else interval[i] > bound
            test.update(statistic=statistic, p=p, passed=bool(inside and p < alpha))
        else:
            out["limits"].append(f"{bound}处标准误退化。")
        out["tests"].append(test)
    if all(t["p"] is not None for t in out["tests"]):
        out.update(p=max(t["p"] for t in out["tests"]), supported=all(t["passed"] for t in out["tests"]))
    out["limits"].append("按改善方向严格比较，触界或未通过不能证明达标，也不能直接证明相反结论。")
    return out, effects


def planning_power(a, n, delta):
    """Normal approximation to the joint interval acceptance region at planned variances."""
    bounds = oriented(a)
    reverse = a["better"] == "lower"
    d = -delta if reverse else delta
    if a["design"] == "independent_mean":
        v = [s*s/m for s, m in zip(a["sd"], n)]
        se = math.sqrt(sum(v))
        df = sum(v)**2/sum(x*x/(m-1) for x, m in zip(v, n))
        radii = [float(stats.t.isf(a["alpha"], df))*se]*len(bounds)
    else:
        rates = [a["baseline"], a["baseline"]+delta]
        if reverse:
            n, rates = n[::-1], rates[::-1]
        se = math.sqrt(sum(p*(1-p)/m for p, m in zip(rates, n)))
        z = float(stats.norm.isf(a["alpha"]))
        radii = [z*_score_se(n, rates, b)[0] for b in bounds]
    lower = bounds[0]+radii[0]
    upper = bounds[1]-radii[1] if len(bounds) == 2 else math.inf
    if not se:
        return float(lower < d < upper)
    return max(0., float(stats.norm.cdf((upper-d)/se)-stats.norm.cdf((lower-d)/se)))

