"""Two-sided tests and Wilson-based intervals for two proportions."""
import math

from scipy import stats


def _wilson(events, n):
    interval = stats.binomtest(events, n).proportion_ci(method="wilson")
    return float(interval.low), float(interval.high)


def _newcombe(rates, intervals, phi):
    a, b = rates
    (la, ua), (lb, ub) = intervals

    def radius(x, y):
        return math.sqrt(max(0., x*x + y*y - 2*phi*x*y))

    return [b-a-radius(b-lb, ua-a), b-a+radius(ub-b, a-la)]


def binary(result, data, paired, event):
    samples = [[int(x == event) for x in values] for values in data]
    n = result["n"]
    events = list(map(sum, samples))
    rates = [count/size if size else None for count, size in zip(events, n)]
    diff = rates[1]-rates[0] if all(n) else None
    result.update(event=event, events=events, rates=rates, difference=diff,
                  difference_pp=None if diff is None else 100*diff, direction="第二组减第一组", ci95=None)
    limits = result["limits"]
    requested = result["requested"]
    if paired:
        cells = [[0, 0], [0, 0]]
        for x, y in zip(*samples, strict=True):
            cells[x][y] += 1
        (neither, enter), (leave, both) = cells
        result.update(transitions=cells, enter=enter, leave=leave, discordant=enter+leave)
    if requested not in (("auto", "mcnemar") if paired else ("auto", "z", "fisher", "chi2")):
        limits.append("所选检验与二元结局的设计不符。")
    if limits:
        return
    intervals = [_wilson(count, size) for count, size in zip(events, n)]
    result["wilson95"] = intervals
    if paired:
        if not enter+leave:
            limits.append("没有不一致对，净差可核，未计算变化检验及配对差区间。")
            return
        # Newcombe (1998), method 10. Correct positive phi for continuity.
        v = math.prod(k*(n[0]-k) for k in events)
        cross = both*neither-enter*leave
        phi = (max(cross-n[0]/2, 0) if cross > 0 else cross)/math.sqrt(v) if v else 0.
        result.update(test="mcnemar_exact", p_two_sided=float(stats.binomtest(enter, enter+leave).pvalue),
                      interval="Newcombe paired 10", phi=phi, ci95=_newcombe(rates, intervals, phi))
        if not v:
            limits.append("至少一侧边际恒定，区间按方法10取相关系数0。")
        return
    result.update(interval="Newcombe independent", ci95=_newcombe(rates, intervals, 0))
    counts = [[k, m-k] for k, m in zip(events, n)]
    pooled = sum(events)/sum(n)
    expected = [[m*pooled, m*(1-pooled)] for m in n]
    result.update(counts=counts, expected=expected)
    sparse = min(map(min, expected)) < 5
    if requested == "fisher" or requested == "auto" and sparse:
        result.update(test="fisher", p_two_sided=float(stats.fisher_exact(counts).pvalue))
        limits.append("Fisher 精确检验与率差的近似区间分别计算。")
    else:
        se = math.sqrt(pooled*(1-pooled)*sum(1/m for m in n))
        if not se:
            limits.append("合并率方差为零，检验不可估。")
            return
        z = diff/se
        result.update(test="z", statistic=z, null_se=se, p_two_sided=float(2*stats.norm.sf(abs(z))))
        if requested == "chi2":
            result.update(test="chi2", statistic=z*z, df=1, correction=False)
        if sparse:
            limits.append("存在期望频数低于5的格，大样本近似可能不可靠。")
