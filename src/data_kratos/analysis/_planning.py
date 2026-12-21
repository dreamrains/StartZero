"""Conditional recomputation, fixed-plan risk and resource allocation."""

import itertools
from time import perf_counter
import numpy as np
import pandas as pd
from scipy.optimize import Bounds, LinearConstraint, milp, minimize
from data_kratos.analysis import _highs
from data_kratos.analysis._prediction import check, predict, unknown


def direction(d):
    check(d in ("max", "min"), "目标方向为 max/min")
    return 1 if d == "max" else -1


def identities(f, a):
    ids = f[a["id"]] if "id" in a else f.index + 1
    check(ids.is_unique and not ids.isna().any(), "方案或变量身份缺失或重复")
    return np.asarray(ids)


def condition(a, s):
    from data_kratos.analysis._forecasting import parse_origin, recursive, visible_until

    changes = a["changes"]
    original = {}
    if s.get("kind") == "calendar":
        check("ids" not in a, "日历按组和起点复算，不支持对象ID筛选")
        requested = parse_origin(a["origin"]) if "origin" in a else None

        def matches_origin(model):
            if requested is None:
                return True
            if "as_of" in model:
                return visible_until(requested) == pd.Timestamp(model["as_of"])
            # Older saved forecasts used midnight for date-only labels.
            return pd.Timestamp(requested) == pd.Timestamp(model["origin"])

        opts = [
            r
            for r in s["models"]
            if all(r[k] == a[k] for k in ("window", "group") if k in a)
            and matches_origin(r)
        ]
        check(len(opts) == 1, "请指定唯一预测起点、组和窗口")
        m = opts[0]
        dates = pd.to_datetime(m["dates"])
        n = len(m["history"])
        x = pd.DataFrame(m["external"], index=dates)
        check(set(changes) <= set(x), "只能更改原排期输入")
        for c, v in changes.items():
            prior = x.loc[dates[n:], c]
            if len(prior) and prior.notna().all() and prior.nunique() == 1:
                original[c] = prior.iloc[0]
            x[c] = x[c].astype(float)
            x.loc[dates[n:], c] = v
        check(np.isfinite(x.to_numpy(float)).all(), "变更后外部量须完整")
        ids = dates[n:]
        base = np.array(m["base"])
        actual = m.get("actual")
        new = np.array(recursive(m, x))
        limits = ["沿用原截止，仅改变未来排期"]
    else:
        check("model" in s, "需要已有监督模型或日历预测")
        check(not {"origin", "window", "group"}.intersection(a), "监督模型复用原预测成员与时点")
        x = pd.DataFrame(s["observations"])
        ids = np.array(s["identities"])
        check(set(changes) <= set(x), "只能更改原始特征")
        mask = np.isin(ids, a.get("ids", ids))
        check(set(a.get("ids", [])) <= set(ids), "原预测中无该对象")
        actual = s.get("truth") or None

        def evaluate(x):
            pred, prob = predict(s, x)
            if prob is None:
                return pred
            check(len(s["classes"]) == 2, "条件概率仅支持二分类")
            return prob[:, s["classes"].index(s["positive"])]

        base = evaluate(x)
        limits = []
        for c, v in changes.items():
            x[c] = x[c].astype(object)
            x.loc[mask, c] = v
            b = pd.Series([r[c] for r in s["background"]]).dropna()
            if pd.api.types.is_numeric_dtype(b) and not pd.to_numeric(x[c]).between(b.min(), b.max()).all():
                limits.append(c + " 超训练范围")
        if any(t.any() for t in unknown(x, s["space"]).values()):
            limits.append("新类别按原参照")
        new = evaluate(x)
        if s["classes"]:
            limits.append(f"正类 {s['positive']} 的概率小数")
    table = pd.DataFrame(dict(identity=ids, actual=actual, base=base, conditional=new, delta=new - base))
    return dict(
        version=s["version"],
        **({"original_schedule": original} if original else {}),
        output=s.get("output"),
        mean_change=np.mean(new - base),
        limits=limits + ["同模型条件差不证明干预收益"],
    ), dict(conditions=table)


def sensitivity(f, a):
    v = f[a["value"]].to_numpy(float)
    r = f[a["rate"]].to_numpy(float) if "rate" in a else np.ones(len(v))
    check(np.isfinite(v * r).all(), "基数或乘数缺失")
    ids = identities(f, a)
    b = v * r
    total = b.sum()
    goal = a.get("goal", total)
    gap = goal - total
    summary = dict(
        baseline=total,
        goal=goal,
        gap=gap,
        relative=gap / total if total else None,
        limits=["算术情景无概率或因果依据"],
    )
    rows = []
    cases = list(a.get("changes", []))
    grid = a.get("grid", {})
    if grid:
        cases.extend(dict(zip(grid, vals)) for vals in itertools.product(*grid.values()))
    for i, c in enumerate(cases):
        mask = ids == c["group"] if "group" in c else np.ones(len(v), bool)
        check(mask.any(), "指定组不存在")
        rate = c.get("rate", r) + c.get("points", 0) / 100
        val = v * (1 + c.get("relative", 0)) * rate
        projected = np.where(mask, val, b)
        delta = projected.sum() - total
        cost = c.get("cost", 0)
        rows.append(
            dict(
                case=i,
                inputs=c,
                baseline=total,
                projected=projected.sum(),
                delta=delta,
                gap=goal - projected.sum(),
                break_even=cost / delta if delta else None,
                net=delta * c["margin"] - cost if "margin" in c else None,
                by_group=list(zip(ids, projected)),
            )
        )
    change = b * gap / total if total else np.full(len(b), np.nan)
    if "bounds" in a:
        bounds = a["bounds"]
        keys = list(map(str, ids))
        check(
            min(b) > 0 and set(bounds) <= set(keys) and len(keys) == len(set(keys)),
            "原份额法需正基数和唯一对应组",
        )
        lo, hi = np.array([bounds.get(k, [-100, 100]) for k in keys]).T
        check((lo <= hi).all(), "上下界颠倒")
        for i in np.argsort(-b, kind="stable"):
            pct = np.clip(change[i] * 100 / b[i], lo[i], hi[i])
            overflow = change[i] - b[i] * pct / 100
            change[i] -= overflow
            if abs(overflow) > 0.001:
                now = change / b * 100
                allowed = (
                    np.array([k not in bounds for k in keys])
                    | ((pct > 0) & (now < hi))
                    | ((pct < 0) & (now > lo))
                )
                if allowed.any():
                    change[allowed] += overflow / allowed.sum()
        pct = change / b * 100
        ok = ((pct >= lo - 1e-9) & (pct <= hi + 1e-9)).all() and np.isclose(
            change.sum(), gap, rtol=1e-10, atol=1e-8
        )
        summary.update(status="已核候选" if ok else "未找到候选，未证无解", remaining=gap - change.sum())
    return summary, dict(
        sensitivity=pd.DataFrame(rows),
        allocation=pd.DataFrame(dict(identity=ids, base=b, trial_change=change, trial_total=b + change)),
    )


def integrality(f, a, default=False):
    value = a.get("integer", default)
    flags = np.full(len(f), int(value)) if type(value) is bool else f[value].to_numpy(float)
    check(np.isin(flags, [0, 1]).all(), "整数标记为0或1")
    return flags


def solve_linear(profit, integer, bounds, constraints, a, sign=1):
    """Maximize signed profit and report the incumbent and dual bound in original units."""
    options = {"mip_rel_gap": 0.0}
    if "time_limit" in a:
        options["time_limit"] = a["time_limit"]
    r = _highs.solve(milp, -profit, integrality=integer, bounds=bounds, constraints=constraints, options=options)
    gap = getattr(r, "mip_gap", None)
    dual = getattr(r, "mip_dual_bound", None)
    stats = dict(termination=r.status, stop=str(r.message), gap=gap, proven=False,
                 bound=None if dual is None else -sign * dual, tolerance=1e-8)
    if dual is not None:
        stats["bound_kind"] = "最大化的对偶上界" if sign == 1 else "最小化的对偶下界"
    if r.x is None:
        stats["status"] = {1: "达到限制，无候选", 2: "不可行", 3: "无界"}.get(r.status, "求解未确定")
        return stats, None
    x = np.where(integer, np.rint(r.x), r.x)
    value = profit @ x
    slack = []
    for row in constraints:
        used = row.A @ x
        slack.extend(np.minimum(used - row.lb, row.ub - used))
    feasible = bool(
        np.isfinite(x).all() and (abs(r.x - x) < 1e-7).all()
        and (x >= bounds.lb - 1e-8).all() and (x <= bounds.ub + 1e-8).all()
        and np.all(np.asarray(slack) >= -1e-8)
    )
    stats.update(feasible=feasible, objective=sign * value, min_slack=min(slack, default=None))
    if not feasible:
        stats["status"] = "候选未通过独算"
    elif r.status == 1:
        stats["status"] = "达到限制，有可行候选"
    elif r.status != 0 or not r.success or r.fun is None or not abs(value + r.fun) <= 1e-8:
        stats["status"] = "可行，最优性未证"
    elif np.any(integer) and (gap != 0 or dual is None or not abs(value + dual) <= 1e-8):
        stats["status"] = "近似可行，最优性未证" if gap is not None and gap > 0 else "可行，最优性未证"
    else:
        stats.update(status="模型内最优", proven=True)
    return stats, x


def optimize(name, f, a):
    ids = identities(f, a)

    def col(k, default):
        return f[a[k]].to_numpy(float) if k in a else np.full(len(f), default, float)

    c = col("objective", 0)
    lo = col("lower", 0)
    hi = col("upper", np.inf)
    integral = integrality(f, a, name == "mip")
    check(name == "mip" or not integral.any(), "离散变量请用混合规划，标记0/1")
    check((lo <= hi).all() and np.isfinite(c).all(), "变量界或目标无效")
    constraints = a.get("constraints", [])
    M = np.array(
        [f[r["column"]] if isinstance(r["column"], str) else r["column"] for r in constraints], float
    ).reshape(len(constraints), len(f))
    L = np.array([r.get("min", -np.inf) for r in constraints])
    U = np.array([r.get("max", np.inf) for r in constraints])
    bounds = Bounds(lo, hi)
    con = [LinearConstraint(M, L, U)] if len(M) else []
    sign = direction(a.get("direction", "max"))
    limits = []
    trials = []
    objective = lambda x: c @ x
    if name == "nonlinear":
        A = f[a["A"]].to_numpy(float)
        B = f[a["B"]].to_numpy(float)
        check(
            (lo >= 0).all() and np.isfinite(hi).all() and (B > 0).all(), "非线性需非负有限范围、正半饱和参数"
        )
        objective = lambda x: c @ x + np.sum(A * x / (x + B))
        options = []
        for start in a.get("starts", []) + [lo, hi, (lo + hi) / 2]:
            result = minimize(
                lambda x: -sign * objective(x),
                start,
                bounds=bounds,
                constraints=con,
                method="SLSQP",
                options=dict(ftol=1e-11),
            )
            trials.append(dict(start=start, stop=result.message, x=result.x, value=objective(result.x)))
            if result.success:
                options.append(result)
        if not options:
            return dict(status="未收敛", limits=["未证明无解"]), dict(trials=pd.DataFrame(trials))
        r = min(options, key=lambda r: r.fun)
        limits.append("多初值，不证明全局最优")
        x = r.x
        stats = dict(status="局部候选", stop=str(r.message), limits=limits, gap=None, proven=False)
    else:
        stats, x = solve_linear(sign * c, integral, bounds, con, a, sign)
        stats["limits"] = limits
        if x is None:
            return stats, {}
        if "objective" not in a and stats["proven"]:
            stats["status"] = "可行"
    used = np.array([sum(v * w for v, w in zip(row, x, strict=True)) for row in M])
    slack = np.minimum(used - L, U - used)
    ok = bool(
        np.isfinite(x).all()
        and stats.get("feasible", True)
        and (x >= lo - 1e-8).all()
        and (x <= hi + 1e-8).all()
        and (slack >= -1e-8).all()
    )
    stats.update(feasible=ok, objective=objective(x), min_slack=min(slack, default=None), tolerance=1e-8)
    if not ok:
        stats.update(status="候选未通过独算", proven=False)
    return stats, dict(
        solution=pd.DataFrame(
            dict(identity=ids, quantity=x, lower=lo, upper=hi, integer=integral, coefficient=c)
        ),
        constraints=pd.DataFrame(dict(used=used, lower=L, upper=U, slack=slack)),
        trials=pd.DataFrame(trials),
    )


def discrete_scenarios(distributions, plans):
    """Without a probability law, keep only conditional payoffs or single-factor contributions."""
    missing = {}
    for key, spec in distributions.items():
        if spec["kind"] != "discrete":
            continue
        p = spec.get("probabilities")
        values = spec.get("values")
        if not isinstance(values, (list, tuple)) or not values:
            reason = "需在离散分布中并列给出 values 和 probabilities 数组"
        elif "probabilities" not in spec:
            reason = "未给概率"
        elif p is None or (isinstance(p, (list, tuple)) and not p):
            reason = "概率为空"
        elif not isinstance(p, (list, tuple)) or len(p) != len(values):
            reason = "概率与取值未完整配对"
        elif (not all(type(v) in (int, float) and np.isfinite(v) and 0 <= v <= 1 for v in p)
              or abs(sum(p) - 1) > 1e-10):
            reason = "概率无效或合计不为1"
        else:
            continue
        missing[key] = reason
    if not missing:
        return None
    rows = []
    for key, spec in distributions.items():
        if spec["kind"] != "discrete" or not isinstance(spec.get("values"), (list, tuple)):
            continue
        for value in spec["values"]:
            for name, plan in plans.items():
                weights = plan["weights"]
                if key not in weights:
                    continue
                effect = value * weights[key]
                net = plan.get("base", 0) + effect if len(weights) == 1 else None
                rows.append(dict(plan=name, factor=key, value=value, contribution=effect, net=net))
    return dict(status="仅列非概率情景" if rows else "未抽样", draws=0, missing=missing,
                limits=["缺少完整取值与概率配对，不估计频率或期望。多因素仅列单项贡献。"]), dict(
        scenarios=pd.DataFrame(rows)
    )


def simulate(f, a, cancelled):
    seed = a.get("seed", 42)
    n = a.get("draws", 10000)
    rng = np.random.default_rng(seed)
    dist = a.get("distributions", {})
    scenarios = discrete_scenarios(dist, a["plans"])
    if scenarios is not None:
        return scenarios
    check(n > 0 and (len(dist) <= 1 or a.get("independent")), "需要正抽样量和独立假设或联合历史")
    if dist:
        draws = {}
        for k, d in dist.items():
            kind = d["kind"]
            if kind == "discrete":
                draws[k] = rng.choice(d["values"], n, p=d["probabilities"])
            else:
                check(
                    kind in ("normal", "lognormal", "uniform", "triangular", "beta", "binomial", "poisson"),
                    "不支持的分布",
                )
                if kind == "binomial":
                    check(type(d["args"][0]) is int, "试验次数必须为整数")
                draws[k] = getattr(rng, kind)(*d["args"], size=n)
        shocks = pd.DataFrame(draws)
    else:
        block = a.get("block", 1)
        check(0 < block <= len(f), "块长不适用")
        offsets = rng.integers(len(f) - block + 1, size=(n + block - 1) // block)
        shocks = f.iloc[(offsets[:, None] + np.arange(block)).ravel()[:n]].reset_index(drop=True)
    valid = (shocks[a.get("nonnegative", [])] >= 0).all(axis=1)
    rows = []
    out = {}
    target = a.get("target", 0)
    plans = a["plans"]
    baseline = a.get("baseline", next(iter(plans), None))
    check(baseline in plans, "基准方案须在所给方案中")
    for key in [baseline, *(k for k in plans if k != baseline)]:
        plan = plans[key]
        if cancelled and cancelled():
            raise InterruptedError("已取消")
        weights = plan["weights"]
        vals = shocks[list(weights)].to_numpy(float) @ np.array(list(weights.values())) + plan.get("base", 0)
        nonfinite = int((valid & ~np.isfinite(vals)).sum())
        vals[~valid | ~np.isfinite(vals)] = np.nan
        if not out:
            base = vals
        out[key] = vals
        good = vals[np.isfinite(vals)]
        diff = vals - base
        diff = diff[np.isfinite(diff)]
        row = dict(
            plan=key,
            compared_to=baseline,
            valid=len(good),
            invalid=n - len(good),
            invalid_support=int((~valid).sum()),
            nonfinite=nonfinite,
            paired=len(diff),
            behind=int((diff < 0).sum()),
            ahead=int((diff > 0).sum()),
            loss=int((good < 0).sum()),
            miss=int((good < target).sum()),
        )
        if len(good):
            row.update(
                mean=good.mean(),
                sd=good.std(ddof=1) if len(good) > 1 else None,
                q05=np.quantile(good, 0.05),
                median=np.median(good),
                q95=np.quantile(good, 0.95),
                loss_rate=row["loss"] / len(good),
                miss_rate=row["miss"] / len(good),
                first_half=np.nanmean(vals[: n // 2]) if n > 1 else None,
            )
        if len(diff):
            row.update(
                behind_rate=row["behind"] / len(diff),
                ahead_rate=row["ahead"] / len(diff),
                mean_delta=diff.mean(),
            )
        rows.append(row)
    draw_id = "draw_id"
    while draw_id in shocks or draw_id in out:
        draw_id = "_" + draw_id
    index = np.arange(1, n + 1)
    paired = pd.DataFrame(out)
    paired.insert(0, draw_id, index)
    shocks.insert(0, draw_id, index)
    return dict(
        seed=seed,
        draw_id=draw_id,
        baseline=baseline,
        basis="指定分布" if dist else "同期联合重抽",
        numpy=np.__version__,
        draws=n,
        target=target,
        summary=rows[:5],
        limits=["同批配对，等于目标算达标。无效值可能改变总体，少量或零次尾部事件不代表真实概率为零。"],
    ), dict(risk=pd.DataFrame(rows), shocks=shocks, draws=paired)


def plan(f, a, audit, name, prior, cancelled):
    start = perf_counter()
    if name == "condition":
        stats, tables = condition(a, prior)
    elif name == "sensitivity":
        stats, tables = sensitivity(f, a)
    elif name == "simulate":
        stats, tables = simulate(f, a, cancelled)
    elif name in ("lp", "mip", "nonlinear"):
        stats, tables = optimize(name, f, a)
    else:
        from data_kratos.analysis._decisions import decide

        stats, tables = decide(name, f, a, cancelled)
    if cancelled and cancelled():
        raise InterruptedError("已取消")
    audit[name + "_seconds"] = perf_counter() - start
    stats["units"] = a.get("units", {})

    if a.get("chart") and "risk" in tables:
        rates = []
        for r in tables["risk"].to_dict("records"):
            for metric, label in (("loss", "亏损"), ("miss", "未达标"), ("behind", "落后基准")):
                if metric == "miss" and "target" not in a:
                    continue
                denominator = r["paired"] if metric == "behind" else r["valid"]
                if denominator:
                    rates.append(dict(plan=r["plan"], event=label, count=r[metric], denominator=denominator,
                                      rate=r[metric] / denominator))
        if rates:
            tables["rates"] = pd.DataFrame(rates)
            stats["_charts"] = [
                ("rates", f"模拟频率（小数） · 基准 {stats['baseline']}",
                 dict(kind="bar", x="plan", y="rate", group="event", x_title="方案", y_title="频率"))
            ]
    elif a.get("chart"):
        # 轴标题写业务上的名字；底表的列名是内部的，只留在可下载的表里。
        named = {
            "solution": {"x": "变量", "y": {"quantity": "取值"}},
            "sensitivity": {"x": "情形", "y": {"delta": "变化量"}},
            "conditions": {"x": "条件", "y": {"delta": "变化量"}},
            "alternatives": {"x": "方案", "y": {
                "max_regret": "最大后悔值", "expected": "期望得分", "worst": "最差得分"}},
            "frontier": {"x": a.get("objectives", ["第一目标"])[0], "y": {
                "first": a.get("objectives", ["", "第二目标"])[1], "second": a.get("objectives", ["", "第二目标"])[1]}},
            "recourse": {"x": "需求", "y": {"extra": "补货量"}},
        }
        for role, x, y in [
            ("solution", "identity", "quantity"),
            ("sensitivity", "case", "delta"),
            ("conditions", "identity", "delta"),
            (
                "alternatives",
                "identity",
                "max_regret"
                if name == "regret" and "max_regret" in tables.get("alternatives", {})
                else "expected"
                if name == "stochastic" and "expected" in tables.get("alternatives", {})
                else "worst",
            ),
            ("frontier", "first", "second"),
            ("recourse", "demand", "extra"),
        ]:
            if role in tables and len(tables[role]):
                x_title, y_title = named[role]["x"], named[role]["y"][y]
                stats["_charts"] = [
                    (
                        role,
                        "方案比较 · " + (f"{x_title} × {y_title}" if role == "frontier" else y_title),
                        dict(
                            kind="scatter" if role == "frontier" else "bar",
                            x=x,
                            y=y,
                            x_title=x_title,
                            y_title=y_title,
                            **({"group": "status", "labels": "problem" if "problem" in tables[role] else "identity"}
                               if role == "frontier" else {}),
                        ),
                    )
                ]
                break
    return None, stats, tables
