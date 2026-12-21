"""Preference and information sets for finite joint scenarios."""

from time import perf_counter
import numpy as np
import pandas as pd
from scipy.optimize import Bounds, LinearConstraint
from data_kratos.analysis._planning import direction, identities, integrality, solve_linear
from data_kratos.analysis._prediction import check


def probability(x):
    p = np.asarray(x, float)
    return np.isfinite(p).all() and (p >= 0).all() and abs(p.sum() - 1) <= 1e-10


def pareto(f, a):
    ids = identities(f, a)
    v = f[a["objectives"]].to_numpy(float)
    signs = np.array(list(map(direction, a["directions"])))
    check(v.shape[1] == len(signs) == 2, "需要两个目标及方向")
    z = v * signs
    known = np.isfinite(z).all(axis=1)
    ok = known & ((f[a["feasible"]].to_numpy() == 1) if "feasible" in a else True)
    valid = z[ok]
    keep = np.array([not np.any((valid >= row).all(axis=1) & (valid > row).any(axis=1)) for row in z]) & ok
    status = np.select([~known, ~ok, keep], ["缺值", "不可行", "非支配"], default="被支配")
    table = pd.DataFrame(dict(identity=ids, first=v[:, 0], second=v[:, 1], status=status))
    stats = dict(frontier=ids[keep], limits=["仅已给候选，按未舍入值精确比较，点间未验证。"])
    scans = []

    def best(mask, idx):
        if not mask.any():
            return []
        return ids[mask & (z[:, idx] == z[mask, idx].max())]

    for t in a.get("thresholds", []):
        scans.append(dict(threshold=t, choices=best(keep & (z[:, 1] >= signs[1] * t), 0)))
    if ok.any() and "tolerance" in a:
        check(a["tolerance"] >= 0, "退让不能为负")
        stats["priority"] = best(keep & (z[:, 0] >= valid[:, 0].max() - a["tolerance"]), 1)
    if ok.any() and "weights" in a:
        w = np.array(a["weights"])
        span = np.ptp(valid, axis=0)
        check(len(w) == 2 and min(w) >= 0 and w.sum() > 0, "权重无效")
        if min(span) > 0:
            scores = (z - valid.min(axis=0)) / span @ w
            table["weighted"] = np.where(ok, scores, np.nan)
            stats.update(
                weighted=ids[ok & (scores == scores[ok].max())],
                reference=[valid.min(axis=0), valid.max(axis=0)],
            )
        else:
            stats["limits"].append("极差为零，未计算权重分数")
    return stats, dict(frontier=table, thresholds=pd.DataFrame(scans))


def alternatives(name, f, a):
    ids = identities(f, a)
    cols = a["scenarios"]
    v = f[cols].to_numpy(float)
    sign = direction(a.get("direction", "max"))
    z = v * sign
    ok = np.isfinite(z)
    if "feasible" in a:
        mask = f[a["feasible"]].to_numpy()
        check(mask.shape == v.shape, "每情景需有可行标记")
        ok &= mask == 1
    if "threshold" in a:
        ok &= z >= sign * a["threshold"]
    common = ok.all(axis=1)
    worst = np.min(z, axis=1)
    out = pd.DataFrame(dict(identity=ids, common=common, worst=worst * sign))
    stats = dict(limits=["仅已列方案与情景。逐情景预知最优不是共同策略。"], common=int(common.sum()))
    tables = dict(alternatives=out)
    if not np.isfinite(z).all() or ("feasible" in a and not np.isin(mask, [0, 1]).all()):
        stats.update(status="情景不完整，无法确定最优")
        return stats, tables
    if not common.any():
        stats.update(status="已列方案无共同可行")
        return stats, tables
    optimum = np.max(np.where(ok, z, -np.inf), axis=0)
    regret = optimum - z
    out["worst_scenario"] = [np.array(cols)[row == min(row)].tolist() for row in z]
    out["max_regret"] = np.where(common, regret.max(axis=1), np.nan)
    out["binding_regret"] = [np.array(cols)[row == max(row)].tolist() for row in regret]
    tables["regrets"] = pd.DataFrame(np.where(ok, regret, np.nan), columns=cols).assign(identity=ids)
    stats.update(benchmarks=optimum * sign)
    if name == "stochastic":
        pr = a.get("probabilities", [])
        if len(pr) != len(cols) or not probability(pr):
            stats.update(status="概率不完整，不计算期望")
            return stats, tables
        score = z @ pr
        stats["perfect_information"] = optimum @ pr * sign
        out["expected"] = score * sign
    elif name == "robust":
        score = worst
    else:
        score = -regret.max(axis=1)
    selected = common & (score == score[common].max())
    stats.update(selected=ids[selected], status="给定方案内最优", opportunity_loss=regret[selected])
    return stats, tables


def order(d, p, signal, cap, a, fixed=None):
    # Columns are initial quantity, one recourse quantity per signal and sales per scenario.
    codes, levels = pd.factorize(np.asarray(signal))
    n = len(d)
    k = len(levels)
    check(min(codes) >= 0, "信息组缺失")
    base = np.ones((n, 1))
    extra = np.eye(k)[codes]
    sold = np.eye(n)
    flow = np.column_stack([-base, -extra, sold])
    c = np.r_[
        a["cost"] - a["salvage"], (a["extra"] - a["salvage"]) * (p @ extra), (a["salvage"] - a["price"]) * p
    ]
    lo = np.zeros(len(c))
    hi = np.r_[np.ceil(max(d)), np.repeat(cap, k), d]
    if fixed is not None:
        lo[0] = hi[0] = fixed
    start = perf_counter()
    result, x = solve_linear(
        -c, np.ones(len(c)), Bounds(lo, hi), [LinearConstraint(flow, -np.inf, 0)], a
    )
    result["seconds"] = perf_counter() - start
    if x is None or not result["feasible"]:
        return result, None
    q = x[0]
    y = extra @ x[1 : 1 + k]
    sales = np.minimum(d, q + y)
    left = q + y - sales
    net = a["price"] * sales + a["salvage"] * left - a["cost"] * q - a["extra"] * y
    if abs(net @ p - result["objective"]) > 1e-8:
        result.update(proven=False, status="候选销售量与实际履约不符")
        return result, None
    result.update(first=q, expected=net @ p)
    return result, pd.DataFrame(
        dict(
            demand=d,
            p=p,
            signal=signal,
            first=q,
            extra=y,
            sales=sales,
            left=left,
            shortage=d - sales,
            net=net,
        )
    )


def recourse(f, a, cancelled):
    d = f[a["demand"]].to_numpy(float)
    p = f[a["probability"]].to_numpy(float)
    check(probability(p), "需要完整有效概率")
    check(
        np.isfinite(d).all() and (d >= 0).all() and (np.floor(d) == d).all() and a["capacity"] >= 0,
        "整件非负需求和容量",
    )
    check(min(a["cost"], a["extra"], a["price"]) > a["salvage"], "残值须低于购入成本和售价")
    sig = f[a["signal"]] if "signal" in a else d
    stats = dict(
        information=a.get("signal", a["demand"]),
        distinct_signals=len(pd.unique(sig)),
        limits=["同一信息组共享补货量，预知上界不可执行。"],
    )
    if len(pd.unique(sig)) < len(pd.unique(d)):
        stats["limits"].append("补货时无法区分全部需求，不能按各情景真实缺口分别下单。")
    tables = {}
    perfect = 0
    for label, cap, fixed in [("no_recourse", 0, None), ("recourse", a["capacity"], a.get("fixed"))]:
        result, t = order(d, p, sig, cap, a, fixed)
        stats[label] = result
        if t is not None:
            tables[label] = t
    if stats["no_recourse"]["proven"] and "fixed" not in a:
        result, t = order(d, p, sig, a["capacity"], a, stats["no_recourse"]["first"])
        stats["fixed_first"] = result
        if t is not None:
            tables["fixed_first"] = t
    oracle = []
    for i, v in enumerate(d):
        if cancelled and cancelled():
            raise InterruptedError("已取消")
        r, t = order(d[i : i + 1], np.ones(1), [v], a["capacity"], a)
        oracle.append(r)
        if not r["proven"]:
            perfect = None
        elif perfect is not None:
            perfect += r["expected"] * p[i]
    stats.update(perfect_information=perfect, solves=2 + int("fixed_first" in stats) + len(oracle))
    tables["oracle"] = pd.DataFrame(oracle)
    return stats, tables


def decide(name, f, a, cancelled):
    if name == "pareto":
        if a.get("linear"):
            return linear_frontier(f, a, cancelled)
        check(
            not {"constraints", "integer", "lower", "upper", "time_limit"}.intersection(a),
            "固定候选按可行列筛选，求新分配时请指定 linear",
        )
        return pareto(f, a)
    if name == "recourse":
        return recourse(f, a, cancelled)
    if a.get("linear"):
        check("feasible" not in a, "线性模式请用变量约束")
        return joint_linear(name, f, a, cancelled)
    check(
        not {"constraints", "integer", "lower", "upper", "time_limit"}.intersection(a),
        "变量约束需使用 linear=true，固定方案可用逐情景可行列",
    )
    return alternatives(name, f, a)


def joint_linear(name, f, a, cancelled):
    """A column per scenario, a row per common decision variable."""
    cols = a["scenarios"]
    ids = identities(f, a)
    sign = direction(a.get("direction", "max"))
    benefit = sign * f[cols].to_numpy(float).T
    m, n = benefit.shape
    check(np.isfinite(benefit).all(), "情景目标不完整")
    bounds = np.column_stack(
        [
            f[a["lower"]] if "lower" in a else np.zeros(n),
            f[a["upper"]] if "upper" in a else np.full(n, np.inf),
        ]
    )
    integer = integrality(f, a)
    constraints = []
    for row in a.get("constraints", []):
        key = row.get("scenario")
        check(key is None or key in cols, "未知约束情景")
        vector = (
            f[row["column"]].to_numpy(float)
            if isinstance(row["column"], str)
            else np.asarray(row["column"], float)
        )
        constraints.append((key, vector, row.get("min", -np.inf), row.get("max", np.inf)))
    if "threshold" in a:
        constraints.extend((k, v, sign * a["threshold"], np.inf) for k, v in zip(cols, benefit, strict=True))
    log = []

    def solve(label, profit, which=None, guarantees=None):
        if cancelled and cancelled():
            raise InterruptedError("已取消")
        start = perf_counter()
        rows = [(x, lo, hi) for k, x, lo, hi in constraints if which is None or k is None or k == which]
        B = bounds
        ints = integer
        if guarantees is not None:
            B = np.vstack([bounds, [-np.inf, np.inf]])
            ints = np.r_[integer, 0]
            rows = [(np.r_[x, 0], lo, hi) for x, lo, hi in rows]
            rows.extend((np.r_[v, -1], floor, np.inf) for v, floor in zip(benefit, guarantees, strict=True))
        cons = [LinearConstraint(x, lo, hi) for x, lo, hi in rows]
        scale = -1 if which is None and name == "regret" else sign
        run, x = solve_linear(profit, ints, Bounds(*B.T), cons, a, scale)
        run.update(problem=label, seconds=perf_counter() - start)
        log.append(run)
        if x is None:
            return None
        slack = [min(v @ x - lo, hi - v @ x) for v, lo, hi in rows]
        run.update(x=x[:n], slack=slack, value=run["objective"])
        return x[:n] if run["proven"] else None

    stats = dict(limits=["基准按各情景自身约束独立求解，预知方案不可执行。数值复核容差1e-8。"])
    tables = {}
    baselines = []
    for j, k in enumerate(cols):
        x = solve(k, benefit[j], k)
        baselines.append(benefit[j] @ x if x is not None else None)
    stats["benchmarks"] = [None if v is None else sign * v for v in baselines]
    if name == "regret" and None in baselines:
        stats.update(status="基准未解，未计算精确后悔值")
    elif name == "stochastic" and (
        not probability(a.get("probabilities", [])) or len(a["probabilities"]) != m
    ):
        stats.update(status="概率不完整，未优化期望")
    else:
        if name == "stochastic":
            pr = np.array(a["probabilities"])
            decision = solve("common", pr @ benefit)
            if None not in baselines:
                stats.update(perfect_information=sign * (pr @ baselines))
        else:
            decision = solve(
                "common", np.r_[np.zeros(n), 1], guarantees=baselines if name == "regret" else np.zeros(m)
            )
        stats["common_solve"] = {
            k: log[-1].get(k) for k in ("status", "objective", "bound", "bound_kind", "gap")
        }
        if decision is None:
            stats.update(status="无共同可行解" if log[-1]["termination"] == 2 else log[-1]["status"])
            if log[-1].get("feasible"):
                tables["solution"] = pd.DataFrame(dict(identity=ids, quantity=log[-1]["x"]))
        else:
            values = np.array([v @ decision for v in benefit])
            regret = np.array(
                [np.nan if b is None else b - v for b, v in zip(baselines, values, strict=True)]
            )
            inconsistent = (regret < 0).any() or (
                name == "regret" and abs(max(regret) - log[-1]["objective"]) > 1e-8
            )
            if inconsistent:
                stats["limits"].append("情景基准与共同方案复核冲突，未给出精确后悔值")
                stats.pop("perfect_information", None)
                regret[:] = np.nan
            stats.update(status="基准冲突，最优性未证" if inconsistent else "模型内最优",
                         worst=sign * min(values),
                         max_regret=None if inconsistent or None in baselines else max(regret))
            if name == "stochastic":
                stats["expected"] = sign * (pr @ values)
            tables["solution"] = pd.DataFrame(dict(identity=ids, quantity=decision))
            tables["scenarios"] = pd.DataFrame(
                dict(scenario=cols, value=values * sign, benchmark=stats["benchmarks"], regret=regret)
            )
    stats["solves"] = len(log)
    stats["unproven"] = [
        {k: row.get(k) for k in ("problem", "status", "objective", "bound", "bound_kind", "gap")}
        for row in log if not row["proven"]
    ]
    tables["solves"] = pd.DataFrame(log)
    return stats, tables


def linear_frontier(f, a, cancelled):
    """Evaluate only requested epsilon constraints, never interpolate decisions."""
    from data_kratos.analysis._planning import optimize

    names = a["objectives"]
    signs = list(map(direction, a["directions"]))
    check(len(names) == len(signs) == 2, "两项目标需要各自方向")
    check("feasible" not in a, "待求方案请按变量约束建模")
    coefficients = f[names].to_numpy(float).T * np.array(signs)[:, None]
    identity = identities(f, a)
    runs = []
    decisions = []

    def solve(label, profit, extra=()):
        if cancelled and cancelled():
            raise InterruptedError("已取消")
        name = "mip" if "integer" in a else "lp"
        opts = {k: a[k] for k in ("integer", "lower", "upper", "time_limit", "id") if k in a}
        column = "_objective"
        while column in f:
            column += "_"
        start = perf_counter()
        stats, tables = optimize(
            name,
            f.assign(**{column: profit}),
            dict(**opts, objective=column, constraints=[*a.get("constraints", []), *extra]),
        )
        runs.append(dict(problem=label, seconds=perf_counter() - start, **stats))
        if not stats["proven"]:
            if stats.get("feasible"):
                runs[-1]["candidate"] = list(zip(identity, tables["solution"].quantity))
            return None
        x = tables["solution"].quantity.to_numpy()
        values = coefficients @ x
        decisions.append(
            dict(
                problem=label,
                first=signs[0] * values[0],
                second=signs[1] * values[1],
                decision=list(zip(identity, x)),
            )
        )
        return values

    first, second = coefficients
    p = solve("first", first)
    q = solve("second", second)
    for floor in a.get("thresholds", []):
        solve(f"floor={floor}", first, [dict(column=second, min=floor * signs[1])])
    if p is not None and "tolerance" in a:
        check(a["tolerance"] >= 0, "退让不能为负")
        solve("priority", second, [dict(column=first, min=p[0] - a["tolerance"])])
    stats = dict(limits=["仅本次求解档位，端点或档间未搜索部分不代表完整前沿。"])
    if "weights" in a and p is not None and q is not None:
        w = np.asarray(a["weights"])
        check(len(w) == 2 and min(w) >= 0 and sum(w) > 0, "无效权重")
        span = np.array([p[0] - q[0], q[1] - p[1]])
        if min(span) > 0:
            stats.update(reference=[p, q])
            solve("weighted", (w / span) @ coefficients)
        else:
            stats["limits"].append("端点极差为零，未按权重选择")
    frontier = pd.DataFrame(decisions)
    if len(frontier):
        _, out = pareto(frontier, dict(objectives=["first", "second"], directions=a["directions"]))
        frontier["status"] = out["frontier"].status
    stats.update(solves=len(runs), incomplete=sum(r["status"] != "模型内最优" for r in runs))
    return stats, dict(frontier=frontier, solves=pd.DataFrame(runs))
