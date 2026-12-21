"""One-dimensional fits. Comparisons always use original response units."""

from time import perf_counter
import numpy as np
import pandas as pd
from scipy.optimize import least_squares
from scipy.special import expit
from data_kratos.analysis import _ordered_columns
from data_kratos.analysis._prediction import check

DEFAULT = ["power", "exponential", "log"]


def response(name, x, p):
    if name == "platform":
        return p[0] + p[1] * np.exp(-p[2] * x)
    if name == "saturation":
        return p[0] * x / (p[1] + x)
    u = p[1] * (x - p[2])
    if name == "logistic":
        return p[0] * expit(u)
    check(name == "gompertz", "未知曲线")
    return p[0] * np.exp(-np.exp(np.minimum(700, -u)))


def solve(name, x, y, w):
    root = np.sqrt(w)
    limits = []
    logy = name in ("power", "mixed", "exponential")
    if name in DEFAULT + ["mixed", "linear"]:

        def matrix(z):
            cols = [np.ones_like(z)]
            if name in ("power", "mixed", "log"):
                check((z > 0).all(), "需要正横坐标")
                cols.append(np.log(z))
            if name in ("linear", "exponential", "mixed"):
                cols.append(z)
            return np.column_stack(cols)

        if logy:
            check((y > 0).all(), "对数响应要求正值，保留原始零")
        X = matrix(x)
        b, _, rank, _ = np.linalg.lstsq(X * root[:, None], root * (np.log(y) if logy else y), rcond=None)
        check(rank == len(b), "不同横坐标不足")

        def predict(z):
            v = matrix(z) @ b
            return np.exp(v) if logy else v

        return predict, dict(
            parameters=dict(zip(["ln_a" if logy else "a", "b", "c"], b)),
            scale="ln(y)" if logy else "y",
            limits=limits,
        )
    sat = name == "saturation"
    decay = name == "platform"
    check(len(np.unique(x)) >= (2 if sat else 3), "不同横坐标不足")
    if sat:
        check(min(x) >= 0, "饱和要求非负投入")
        if np.any(y[x == 0] != 0):
            limits.append("零投入有自然基线，零起点只适用于净响应")
        check(len(np.unique(x[x > 0])) >= 2, "有效正投入不足")
    size = max(abs(y).max(), 1e-8)
    span = np.ptp(x)
    best = None
    attempts = []
    for factor in (1, 4, 0.25):
        if sat:
            init = [size * factor, max(span / 2, 1e-8) * factor]
            lo = [1e-14] * 2
        elif decay:
            init = [min(y), max(np.ptp(y), 1e-8), factor / span]
            lo = [-np.inf, 0, 1e-14]
        else:
            init = [size * factor, 4 / span, np.median(x)]
            lo = [1e-14, 1e-14, -np.inf]
        try:
            fit = least_squares(
                lambda p: root * (response(name, x, p) - y),
                init,
                bounds=(lo, np.inf),
                x_scale="jac",
                max_nfev=1500,
            )
            attempts.append(dict(start=init, solution=fit.x, cost=fit.cost, status=fit.status, n=fit.nfev))
            if fit.success and (best is None or best.cost > fit.cost):
                best = fit
        except (ValueError, FloatingPointError) as e:
            attempts.append(dict(start=init, error=str(e)))
    check(best is not None, "有界最小二乘未收敛")
    p = best.x
    if any(best.active_mask) or np.linalg.matrix_rank(best.jac) < len(p):
        limits.append("边界解或参数不可辨")
    if sat and p[1] > max(x) or decay and span * p[2] < 1:
        limits.append("尾部不足，平台或上限不稳定")
    if not sat and not decay and not min(x) <= p[2] <= max(x):
        limits.append("拐点在范围外，上限不稳定")
    if np.ptp(y) == 0:
        limits.append("常量响应，形态不可辨")
    return lambda z: response(name, z, p), dict(
        parameters=dict(zip(["A", "B"] if sat else ["c", "a", "b"] if decay else ["K", "r", "m"], p)),
        scale="y",
        limits=limits,
        attempts=attempts,
    )


def curves(f, a, audit, name):
    start = perf_counter()
    retention = a.get("retention", False)
    scale = a.get("scale", 1 if retention else None)
    check(name == "compare" or "candidates" not in a, "候选列表请使用 curve.compare")
    names = a.get("candidates", DEFAULT if name == "compare" and retention else [name])
    check(name != "compare" or retention or "candidates" in a, "请指定业务曲线")
    x, y = a["x"], a["y"]
    raw = f[x]
    if "origin" in a:
        raw = (pd.to_datetime(raw, format="mixed") - pd.Timestamp(a["origin"])) / pd.Timedelta(
            1, unit=a.get("unit", "D")
        )
    data = pd.DataFrame(
        dict(
            x=pd.to_numeric(raw, errors="coerce"),
            y=pd.to_numeric(f[y], errors="coerce"),
            w=pd.to_numeric(f[a["weight"]], errors="coerce") if "weight" in a else 1.0,
            raw=f[x],
            row=f.index + 1,
        )
    )
    data["group"] = f[a["group"]] if "group" in a else "全部"
    data["used"] = np.isfinite(data[["x", "y", "w"]]).all(axis=1) & (data.w > 0)
    if retention:
        data["used"] &= data.x > 0
    if scale:
        data["used"] &= data.y.between(0, scale)
    data["excluded_reason"] = np.select(
        [
            ~np.isfinite(data.x),
            ~np.isfinite(data.y),
            ~np.isfinite(data.w) | (data.w <= 0),
            retention & (data.x <= 0),
            ~data.used,
        ],
        ["横坐标缺失或不可用", "响应缺失或不可用", "损失权重不可用", "留存日龄非正", "率值越界"],
        default="",
    )
    fits = []
    points = []
    lines = []
    styles = {}
    families = {}
    trials = []

    def family(g, method):
        families.setdefault((g, method), len(families))
        return families[(g, method)]

    for g, rows in data.groupby("group", dropna=False):
        valid = rows[rows.used]
        X, Y, W = valid[["x", "y", "w"]].to_numpy(float).T
        observed = set(X)
        for v, t in zip(X, Y):
            label = f"{g} 实测"
            lines.append([label, v, t])
            # 实测点用安静的中性色，颜色留给各条拟合曲线。
            styles[label] = dict(mode="markers", tone=5, name=f"{g} 实测", legendgroup=f"{g} 实测")
        for method in names:
            info = dict(group=g, curve=method, n=len(X), excluded=len(rows) - len(X))
            fits.append(info)
            begin = perf_counter()
            try:
                check(len(X), "没有有效点")
                audit["fits"] += 1
                with np.errstate(over="raise", invalid="raise"):
                    predict, params = solve(method, X, Y, W)
                    fitted = predict(X)
                trials.extend(dict(group=g, curve=method, **t) for t in params.pop("attempts", []))
                r = Y - fitted
                avg = lambda z: np.average(z, weights=W)
                info.update(
                    params,
                    status="完成",
                    mae=avg(abs(r)),
                    rmse=np.sqrt(avg(r * r)),
                    r2=1 - avg(r * r) / avg((Y - avg(Y)) ** 2) if np.ptp(Y) else None,
                    domain=[min(X), max(X)],
                )
                for i, v, t, p in zip(valid.row, X, Y, fitted):
                    points.append(
                        dict(
                            group=g,
                            curve=method,
                            row=i,
                            x=v,
                            actual=t,
                            estimate=p,
                            residual=t - p,
                            position="观测",
                        )
                    )
                query = set(a.get("at", []))
                grid = observed | query
                low, high = min(X), max(X)
                if retention:
                    # These are requested day ages, never extra observations.
                    grid.update(range(int(min(grid)), int(max(grid)) + 1))
                requested = []
                for z in sorted(grid):
                    inside = low <= z <= high
                    ok = not (retention and z <= 0 or method == "saturation" and z < 0)
                    try:
                        with np.errstate(over="raise", invalid="raise"):
                            v = float(predict(np.array([z]))[0]) if ok else None
                    except (ValueError, FloatingPointError):
                        v = None
                    ok = v is not None and np.isfinite(v) and (not scale or 0 <= v <= scale)
                    if not ok:
                        info.setdefault("first_invalid", dict(x=z, raw=v))
                    pos = "观测" if z in observed else "范围内" if inside else "外推"
                    item = dict(group=g, curve=method, x=z, estimate=v, position=pos, valid=ok)
                    if z in query:
                        requested.append(dict(item, actual=Y[X == z]))
                    if z not in observed:
                        points.append(item)
                    label = f"{g} {method} " + ("拟合" if inside else "向左外推" if z < low else "向右外推")
                    # 一条曲线族一个颜色，图例只列一次；外推段同色虚线，不进图例。
                    styles.setdefault(label, dict(
                        tone=family(g, method), mode="lines", legendgroup=f"{g} {method}",
                        name=f"{g} {method}", **({} if inside else dict(dash="dash", showlegend=False)),
                    ))
                    lines.append([label, z, v if ok else None])
                info["requested"] = requested
            except (ValueError, FloatingPointError, np.linalg.LinAlgError) as e:
                info.update(status="失败", reason=str(e))
            finally:
                info["seconds"] = perf_counter() - begin
    stats = dict(
        target=y,
        units=a.get("units", {}),
        comparison=[dict(t, requested=t.get("requested", [])[:4]) for t in fits[:10]],
        candidates=len(fits),
        failed=sum(t["status"] == "失败" for t in fits),
        limits=["样本内指标，外推未经历史验证。上限和响应不代表干预效果。"],
    )
    tables = dict(
        observations=data,
        comparison=pd.DataFrame(fits),
        points=pd.DataFrame(points),
        iterations=pd.DataFrame(trials),
    )
    if a.get("chart") and lines:
        tables["series"] = pd.DataFrame(lines, columns=["series", "x", "y"])
        stats["_charts"] = [
            (
                "series",
                f"{name} · {x} · {y} 实测与拟合，虚线外推未验证",
                dict(kind="line", x="x", y="y", group="series", styles=styles,
                     x_title=x, y_title=y, x_unit=a.get("units", {}).get(x), y_unit=a.get("units", {}).get(y)),
            )
        ]
    audit["curve_seconds"] = perf_counter() - start
    return None, stats, tables


def cohorts(f, a, audit):
    metrics = sorted(a["metrics"], key=lambda m: m["position"])
    check(metrics and len(set(m["position"] for m in metrics)) == len(metrics), "请提供互异正日龄")
    prepared = f.copy()
    members = []
    blind = []
    scale = a.get("scale", 1)
    check(("start" in a) == ("cutoff" in a), "逐批成熟需起日和提取截止")
    for m in metrics:
        c, d = m["column"], m["position"]
        check(d > 0, "日龄须为正")
        if "start" in a:
            due = pd.to_datetime(f[a["start"]]) + pd.to_timedelta(d - 1 + a.get("offset", 1), "D")
            mature = due <= pd.Timestamp(a["cutoff"])
        else:
            mature = pd.Series(True, index=f.index)
        v = pd.to_numeric(f[c], errors="coerce")
        ok = mature & v.between(0, scale)
        prepared[c] = v.where(ok)
        if "weight" in m:
            w = pd.to_numeric(prepared[m["weight"]], errors="coerce")
            prepared[m["weight"]] = w.where(w > 0)
        for i in f.index:
            members.append(
                dict(
                    row=i + 1,
                    age=d,
                    raw=f.at[i, c],
                    due=due[i] if "start" in a else None,
                    reason="未成熟或起日未知"
                    if not mature[i]
                    else "缺失或越界"
                    if not ok[i]
                    else "指定排零"
                    if v[i] == 0 and a.get("zeros") == "exclude"
                    else "有值",
                    denominator=f.at[i, m["weight"]] if "weight" in m else None,
                )
            )
    rows = []
    used = []
    for mode in ("independent", "common"):
        values = {}
        for kind in ("equal", "weighted"):
            if kind == "weighted" and not all("weight" in m for m in metrics):
                continue
            items = (
                metrics
                if kind == "weighted"
                else [dict(column=m["column"], position=m["position"]) for m in metrics]
            )
            _, summary, effects = _ordered_columns.compare(
                dict(metrics=items, membership=mode, zeros=a.get("zeros", "include")),
                prepared,
                dict(ref=a["input"]),
            )
            for r in summary["columns"]:
                c = r["column"]
                v = r["value"]
                ids = effects["used_input_rows"][c]
                used.extend(dict(mode=mode, kind=kind, column=c, row=i) for i in ids)
                if kind == "equal":
                    values[c] = (v, ids)
                diff = (
                    v - values[c][0]
                    if kind == "weighted"
                    and v is not None
                    and values[c][0] is not None
                    and ids == values[c][1]
                    else None
                )
                rows.append(dict(mode=mode, kind=kind, delta=diff, **r))
    if "blind" in a:
        end, target = a["blind"]
        mapping = {m["position"]: m for m in metrics}
        check("start" in a and target > end and target in mapping, "需截止及未来日龄列")
        for i, row in prepared.iterrows():
            origin = pd.Timestamp(row[a["start"]]) + pd.Timedelta(days=end - 1 + a.get("offset", 1))
            if pd.isna(origin) or origin > pd.Timestamp(a["cutoff"]):
                continue
            train = pd.DataFrame(
                [(d, row[m["column"]]) for d, m in mapping.items() if d <= end], columns=["day", "value"]
            )
            if a.get("zeros") == "exclude":
                train = train[train.value != 0]
            if not train.value.notna().any():
                continue
            _, _, t = curves(
                train,
                dict(
                    x="day",
                    y="value",
                    at=[target],
                    retention=True,
                    scale=scale,
                    candidates=a.get("candidates", DEFAULT),
                ),
                audit,
                "compare",
            )
            m = mapping[target]
            actual = row[m["column"]]
            for fit in t["comparison"].to_dict("records"):
                pred = (
                    fit["requested"][0]["estimate"]
                    if fit["status"] == "完成" and fit["requested"][0]["valid"]
                    else None
                )
                if a.get("zeros") == "exclude" and actual == 0:
                    actual = np.nan
                blind.append(
                    dict(
                        row=i + 1,
                        absolute_pp=abs(pred - actual) * 100 / scale if pred is not None else None,
                        baseline_error_pp=(train.value.dropna().iloc[-1] - actual) * 100 / scale,
                        origin=origin,
                        status=fit["status"],
                        reason=fit.get("reason") if fit["status"] != "完成" else fit.get("first_invalid"),
                        curve=fit["curve"],
                        train=train.to_dict("records"),
                        baseline=train.value.dropna().iloc[-1],
                        prediction=pred,
                        actual=actual,
                        weight=row.get(m.get("weight")),
                        error_pp=(pred - actual) * 100 / scale if pred is not None else None,
                    )
                )
    diffs = [r for r in rows if r["delta"] is not None]
    limits = ["人数用于合并批次，不是损失权重"]
    if "start" not in a:
        limits.append("未核成熟度")
    if not all("weight" in m for m in metrics):
        limits.append("缺少完整分母，未作人数加权")
    if a.get("zeros") == "exclude":
        limits.append("按指定口径排零，成熟度单独判断")
    validation = pd.DataFrame(blind)
    coverage = []
    if blind:
        for method, block in validation.groupby("curve"):
            valid = block.dropna(subset=["absolute_pp"])
            weighted = valid.dropna(subset=["weight"])
            coverage.append(
                dict(
                    curve=method,
                    attempted=len(block),
                    paired=len(valid),
                    mae_pp=valid.absolute_pp.mean(),
                    bias_pp=valid.error_pp.mean(),
                    baseline_mae_pp=valid.baseline_error_pp.abs().mean(),
                    weighted_n=len(weighted),
                    weighted_mae_pp=np.average(weighted.absolute_pp, weights=weighted.weight)
                    if len(weighted)
                    else None,
                )
            )
    return (
        None,
        dict(
            limits=limits,
            coverage=coverage,
            mean_comparison=[
                {k: r[k] for k in ("mode", "kind", "position", "value", "valid_rows", "delta")}
                for r in rows[:12]
            ],
            largest=max(diffs, key=lambda r: abs(r["delta"]), default=None),
            blind_pairs=sum(pd.notna(r["error_pp"]) for r in blind),
        ),
        dict(
            averages=pd.DataFrame(rows),
            members=pd.DataFrame(members),
            included=pd.DataFrame(used),
            validation=validation,
        ),
    )
