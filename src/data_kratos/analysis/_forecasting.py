"""Forecast at an explicit origin. Scoring data never enter candidate fits."""

from datetime import date
from time import perf_counter
import warnings
import numpy as np
import pandas as pd
from data_kratos.analysis import _prediction as p
from data_kratos.analysis._prediction import check
from data_kratos.analysis._outlook import DIAG

# Internal columns cannot shadow input fields, including names like "_row".
_STAMP, _DATE, _ROW, _RELEASED, _KNOWN = (object() for _ in range(5))


def fit_model(model, audit, *args, **kwargs):
    audit["fits"] += 1
    return model.fit(*args, **kwargs)


def diagnostic(name, s, a, audit):
    from statsmodels.tsa import stattools as st
    from statsmodels.stats.diagnostic import acorr_ljungbox
    from statsmodels.tsa.seasonal import STL

    n = a.get("n", min(10, len(s) // 3))
    reg = a.get("regression", "c")
    if name == "moving":
        return s.rolling(n).mean().to_frame("average")
    if name == "stl":
        check(len(s) >= 2 * a["period"], "不足两个周期")
        r = fit_model(STL(s, period=a["period"]), audit)
        return pd.DataFrame(dict(trend=r.trend, seasonal=r.seasonal, residual=r.resid))
    if name in ("acf", "pacf"):
        return pd.DataFrame({name: getattr(st, name)(s, nlags=n)})
    if name == "ljung":
        return acorr_ljungbox(s, lags=[n], model_df=a.get("df", 0))
    fn = st.adfuller if name == "adf" else st.kpss
    r = fn(s, regression=reg, **({"maxlag": a["n"]} if name == "adf" else {"nlags": n}) if "n" in a else {})
    return pd.DataFrame(
        [
            dict(
                statistic=r[0],
                p=r[1],
                lag=r[2],
                term=reg,
                null="存在单位根" if name == "adf" else "指定形式平稳",
            )
        ]
    )


def croston(y, alpha, info):
    check(0 < alpha <= 1 and min(y) >= 0, "系数应在(0,1]且需求非负")
    prev = 0
    size = gap = 0.0
    events = []
    for t, v in enumerate(y, 1):
        if v > 0:
            size = v if not prev else alpha * v + (1 - alpha) * size
            gap = t if not prev else alpha * (t - prev) + (1 - alpha) * gap
            events.append([t, size, gap])
            prev = t
    info.update(
        events=events,
        alpha=alpha,
        limit="仅为每期期望，沉寂时维持原值" if len(events) > 1 else "缺相邻正需求间隔",
    )
    check(events, "全零，仅支持零销量基准")
    return size / gap


def generated(name, external):
    while name in external:
        name = "_" + name
    return name


def calendar(dates, external, history, lags):
    x = external.copy()
    x[generated("trend", external)] = np.arange(len(dates))
    x[generated("weekday", external)] = dates.day_of_week
    x[generated("month", external)] = dates.month
    for k in lags:
        check(isinstance(k, int) and k > 0, "只支持正滞后")
        x[generated(f"lag{k}", external)] = pd.Series(history, index=dates[: len(history)]).reindex(dates).shift(k)
    return x


def recursive(state, ext):
    y = list(state["history"])
    x = calendar(pd.to_datetime(state["dates"]), ext, y, state["lags"])
    lag_names = [generated(f"lag{k}", ext) for k in state["lags"]]
    check(set(lag_names) <= state["space"]["rules"].keys(), "原模型滞后列与排期列冲突，不能按原版复算")
    pred = []
    for i in range(len(y), len(x)):
        for k, col in zip(state["lags"], lag_names, strict=True):
            x.iloc[i, x.columns.get_loc(col)] = y[-k]
        z = p.matrix(x.iloc[[i]], state["space"])
        v = float(z[0] @ np.array(state["coef"]) + state["intercept"])
        y.append(v)
        pred.append(v)
    return pred


def parse_origin(value):
    """Preserve date precision before Timestamp turns both forms into midnight."""
    if type(value) is date:
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value.strip())
        except ValueError:
            pass
    return pd.Timestamp(value)


def visible_until(origin):
    if type(origin) is date:
        return pd.Timestamp(origin) + pd.Timedelta(days=1) - pd.Timedelta(1, "ns")
    return origin


def closed_label(origin, a):
    """A monthly flow labelled on the first is not closed until the month ends."""
    day = pd.Timestamp(origin).normalize()
    if a.get("aggregate") and type(origin) is not date:
        day -= pd.DateOffset(days=1)
    freq = a.get("freq", "D")
    if freq == "ME" or (freq == "MS" and a.get("aggregate")):
        end = pd.offsets.MonthEnd().rollback(day)
        return end if freq == "ME" else end.replace(day=1)
    return day


def holdout_origin(cutoff, a):
    freq = a.get("freq", "D")
    offset = a["holdout"] * pd.tseries.frequencies.to_offset(freq)
    if freq == "ME" or (freq == "MS" and a.get("aggregate")):
        # Count periods from the last closed label, then use the training month's close.
        last_train = closed_label(cutoff, a) - offset
        return (last_train + pd.offsets.MonthEnd(0)).date()
    shifted = pd.Timestamp(cutoff) - offset
    return shifted.date() if type(cutoff) is date else shifted


def external_frame(f, dates, origin, a):
    x = pd.DataFrame(index=dates)
    versions = {}
    for c, visible in a.get("external", {}).items():
        check(
            c
            not in (
                a["y"],
                a.get("numerator"),
                a.get("denominator"),
                "ds",
                "yhat",
            ),
            "外部列与目标或日历冲突",
        )
        available = pd.to_datetime(f[visible], format="mixed", errors="coerce")
        subset = f[(available <= visible_until(origin)) & f[_DATE].isin(dates)].copy()
        subset[_KNOWN] = available
        latest = subset[subset[_KNOWN] == subset.groupby(_DATE)[_KNOWN].transform("max")]
        check(not latest[_DATE].duplicated().any(), "外部量版本重复")
        aligned = latest.set_index(_DATE).reindex(dates)
        x[c] = pd.to_numeric(aligned[c])
        versions[c] = aligned[[_ROW, _KNOWN]].set_axis(["_row", "_known"], axis=1).to_dict("records")
    x.attrs["versions"] = versions
    check(np.isfinite(x.to_numpy(float)).all(), "缺少当时可见的同期外部输入")
    return x


def arima(name, y, ext, a, info, h, audit):
    from statsmodels.tsa.statespace.sarimax import SARIMAX

    seasonal = (
        (0, 0, 0, 0) if name == "arima" else tuple(a.get("seasonal_order", [1, 0, 0, a.get("period", 0)]))
    )
    x = ext.to_numpy(float) if name == "sarimax" else None
    if x is not None:
        check(x.shape[1], "需要可见外部列")
    best = None
    info["attempts"] = []
    for order in a.get("orders", [a.get("order", [1, 0, 0])]):
        for method in ("lbfgs", "powell"):
            attempt = dict(order=order, seasonal=seasonal, solver=method, fitted=False)
            info["attempts"].append(attempt)
            try:
                m = SARIMAX(y, exog=None if x is None else x[: len(y)], order=order, seasonal_order=seasonal)
                if method == "powell":
                    info["retries"] += 1
                attempt["fitted"] = True
                r = fit_model(m, audit, disp=False, method=method)
                attempt.update(converged=r.mle_retvals["converged"], aic=r.aic)
                if attempt["converged"] and np.isfinite(r.aic):
                    if best is None or r.aic < best.aic:
                        best = r
                    break
            except (ValueError, np.linalg.LinAlgError) as e:
                attempt.update(error=str(e))
    check(best is not None, "无收敛候选")
    info.update(params=best.params, residuals=best.resid, order=best.model.order)
    out = best.get_forecast(h, exog=None if x is None else x[len(y) :])
    return out.predicted_mean, out.conf_int(alpha=1 - a.get("level", 0.95))


def candidate(name, s, dates, ext, a, info, audit, states, cancelled):
    y = s.to_numpy(float)
    h = len(dates) - len(s)
    season = a.get("period")
    band = np.full((h, 2), np.nan)
    if name == "last":
        v = np.repeat(y[-1], h)
    elif name == "mean":
        n = a.get("n", len(y))
        check(0 < n <= len(y), "连续均量历史不足")
        v = np.repeat(y[-n:].mean(), h)
    elif name == "trend":
        check(len(y) > 1, "趋势历史不足")
        audit["fits"] += 1
        v = np.polyval(np.polyfit(np.arange(len(y)), y, 1), np.arange(len(y), len(dates)))
    elif name == "seasonal":
        check(season and len(y) >= season > 0, "季节历史不足")
        v = np.resize(y[-season:], h)
    elif name == "croston":
        v = np.repeat(croston(y, a.get("alpha", 0.1), info), h)
    else:
        if name in ("ses", "holt", "damped", "winters"):
            from statsmodels.tsa.holtwinters import ExponentialSmoothing

            if name == "winters":
                check(season and len(y) >= season * 2, "不足两季")
            model = ExponentialSmoothing(
                y,
                trend=None if name == "ses" else "add",
                damped_trend=name == "damped",
                seasonal=a.get("season", "add") if name == "winters" else None,
                seasonal_periods=season if name == "winters" else None,
                initialization_method="estimated",
            )
            r = fit_model(model, audit)
            check(not r.mle_retvals or r.mle_retvals.success, "平滑未收敛")
            info.update(params=r.params)
            v = r.forecast(h)
        elif name == "calendar":
            from sklearn.linear_model import LinearRegression

            lags = a.get("lags", [])
            train = calendar(dates, ext, y, lags).iloc[max(lags, default=0) : len(y)]
            categories = [generated(col, ext) for col in ("weekday", "month")]
            space = p.fit_space(train, dict(categorical=categories))
            model = fit_model(LinearRegression(), audit, p.matrix(train, space), y[-len(train) :])
            state = dict(
                history=y,
                dates=dates.tolist(),
                lags=lags,
                external=ext.to_dict("list"),
                space=space,
                coef=model.coef_,
                intercept=model.intercept_,
            )
            v = recursive(state, ext)
            # The stored estimator consumes standardized columns. Report the equivalent
            # original-unit equation in the actual order of retained indicator columns.
            coef = model.coef_ / np.asarray(space["scale"])
            levels = [
                level
                for rule in space["rules"].values() if rule
                for level in rule.get("levels", [None])
            ]
            info.update(
                features=space["owners"],
                levels=[levels[i] for i in space["keep"]],
                references={k: rule["ref"] for k, rule in space["rules"].items() if "ref" in rule},
                coef=coef,
                intercept=model.intercept_ - coef @ space["mean"],
                units="原尺度，按列与类别水平对应，类别按相对参照的指示变量计算",
            )
            states.append(
                dict(state, group=info["group"], origin=info["origin"], window=info["window"], base=v)
            )
        elif name in ("arima", "sarima", "sarimax"):
            v, band = arima(name, y, ext, a, info, h, audit)
        elif name == "prophet":
            from data_kratos.analysis._prophet import project

            out = project(dates, y, ext, a, cancelled, audit)
            v = out.pop("prediction")
            band = out.pop("interval")
            info.update(out)
        else:
            raise ValueError("未知预测候选")
    check(np.isfinite(v).all(), "预测出现非有限值")
    return v, band


def history(f, origin, a):
    until = visible_until(origin)
    f = f[(f[_STAMP] <= until) & (f[_DATE] <= closed_label(origin, a))]
    how = a.get("aggregate")
    if "published" in a:
        visible = pd.to_datetime(f[a["published"]], format="mixed")
        f = f[visible <= until].copy()
        f[_RELEASED] = visible
        if "revision" in a or how in (None, "last"):
            keys = [_DATE, a["revision"]] if "revision" in a else [_STAMP]
            if "group" in a:
                keys.append(a["group"])
            f = f[f[_RELEASED] == f.groupby(keys, dropna=False)[_RELEASED].transform("max")]
            check(not f.duplicated(keys).any(), "同一观测的最新发布版本不唯一，需区分逐笔或修订身份")
    if "status" in a:
        excluded = f.loc[f[a["status"]] != "ok", _DATE]
        f = f[~f[_DATE].isin(excluded)]
    if how == "last":
        f = f[f[_STAMP] == f.groupby(_DATE)[_STAMP].transform("max")]
        check(not f[_DATE].duplicated().any(), "同一末时点存在多份快照")
    columns = [a["numerator"], a["denominator"]] if how == "ratio" else [a["y"]]
    f = f.sort_values(_STAMP).copy()
    for col in columns:
        f[col] = pd.to_numeric(f[col], errors="coerce")
    g = f.groupby(_DATE)
    if how == "ratio":
        counts = f[[a["numerator"], a["denominator"]]]
        valid = counts.notna().all(axis=1) & (counts.iloc[:, 1] >= 0)
        denominator = g[a["denominator"]].sum(min_count=1)
        s = g[a["numerator"]].sum(min_count=1) / denominator.where(
            (denominator > 0) & valid.groupby(f[_DATE]).all()
        )
    elif how == "sum":
        s = g[a["y"]].sum(min_count=1).where(g[a["y"]].count() == g.size())
    elif how == "last":
        s = g[a["y"]].agg(lambda x: x.iloc[-1])
    else:
        check(not f[_DATE].duplicated().any(), "重复期间需声明聚合或快照")
        s = f.set_index(_DATE)[a["y"]].sort_index()
    return pd.to_numeric(s).rename_axis(None), g[_ROW].agg(list)


def scores(df, h):
    a = df.actual.to_numpy(float)
    v = df.prediction.to_numpy(float)
    ok = np.isfinite(a)
    err = v[ok] - a[ok]
    den = abs(a[ok])
    rel = den > 0
    w = den.sum()
    valid = df[ok]
    interval = valid.dropna(subset=["low", "high"])
    return dict(
        n=int(ok.sum()),
        mae=abs(err).mean() if len(err) else None,
        rmse=np.sqrt(np.mean(err**2)) if len(err) else None,
        bias=err.mean() if len(err) else None,
        mape=np.mean(abs(err[rel]) / den[rel]) if rel.any() else None,
        mape_n=int(rel.sum()),
        wape=abs(err).sum() / w if w else None,
        mase=(abs(valid.error) / valid.scale.replace(0, np.nan)).mean(),
        total_error=err.sum() if h and ok.sum() == h else None,
        interval_n=len(interval),
        coverage=interval.actual.between(interval.low, interval.high).mean(),
        width=(interval.high - interval.low).mean(),
    )


def calibrated(history_rows, observed, values, level):
    """Use only fully revealed errors as of this origin. Totals get their own sample."""
    from collections import defaultdict

    residuals = defaultdict(list)
    totals = defaultdict(list)
    for row in history_rows:
        y = observed.get(pd.Timestamp(row["date"]))
        if pd.notna(y) and np.isfinite(y):
            error = y - row["prediction"]
            residuals[row["step"]].append(error)
            totals[row["origin"]].append(error)

    def bounds(center, sample):
        if len(sample) < 2:
            return [np.nan, np.nan]
        return center + np.quantile(sample, [(1 - level) / 2, (1 + level) / 2])

    bands = [bounds(v, residuals[i]) for i, v in enumerate(values, 1)]
    sums = [sum(errors) for errors in totals.values() if len(errors) == len(values)]
    return np.asarray(bands), dict(
        interval="更早同一步长留出误差分位数",
        level=level,
        calibration=[len(residuals[i]) for i in range(1, len(values) + 1)],
        total_calibration=len(sums),
        total_band=bounds(sum(values), sums),
    )


def forecast(f, a, audit, name, cancelled):
    started = perf_counter()
    freq = a.get("freq", "D")
    h = a.get("horizon", a.get("holdout", 1))
    check(h > 0, "步长须为正")
    stamp = pd.to_datetime(f[a["date"]], format="mixed")
    check(stamp.notna().all(), "日期缺失")
    dates = stamp.dt.normalize()
    if freq in ("ME", "MS"):
        dates = dates.dt.to_period("M").dt.to_timestamp() + (
            pd.offsets.MonthEnd(0) if freq == "ME" else pd.Timedelta(0)
        )
    timestamps = stamp.tolist()
    f = f.copy()
    f[_STAMP], f[_DATE], f[_ROW] = stamp, dates, f.index + 1
    target = a["numerator"] if a.get("aggregate") == "ratio" else a["y"]
    cutoff = parse_origin(a["cutoff"]) if "cutoff" in a else stamp[f[target].notna()].max().date()
    check(pd.tseries.frequencies.to_offset(freq).is_on_offset(closed_label(cutoff, a)), "截止需匹配频率")
    check(name == "compare" or "candidates" not in a, "候选列表请使用 time.compare")
    names = list(dict.fromkeys(a.get("candidates", ["last", "trend"] if name == "compare" else [name])))
    origins = [parse_origin(x) for x in a.get("origins", [])]
    if a.get("holdout"):
        origins.append(holdout_origin(cutoff, a))
    check(all(visible_until(o) < visible_until(cutoff) for o in origins), "回测起点须早于当前截止")
    if a.get("future", True) or name in DIAG:
        origins.append(cutoff)
    groups = list(f.groupby(a["group"], dropna=False)) if "group" in a else [("全部", f)]
    if "group" in a and a.get("aggregate") == "sum":
        check("独立总体" not in set(f[a["group"]]), "总体标识与组名冲突")
        groups.append(("独立总体", f))
    runs = []
    pred = []
    states = []
    audit.update(candidates=0, retries=0)
    training = []
    diags = []
    series = []
    styles, tones = {}, {}
    windows = list(dict.fromkeys(a.get("windows", [0])))

    def tone(group, method):
        tones.setdefault((group, method), len(tones))
        return tones[(group, method)]

    def legend(group, *parts):
        # 图例里只有一个总体时不重复「全部」，也不写无意义的窗口 0。
        return " · ".join(str(part) for part in (*([group] if len(groups) > 1 else []), *parts)
                          if part is not None and part != "")

    for group, part in groups:
        try:
            truth, truth_members = history(part, cutoff, a)
        except (KeyError, TypeError, ValueError) as e:
            truth, truth_members = pd.Series(dtype=float), {}
            if cutoff not in origins:
                runs.append(dict(group=group, origin=cutoff.isoformat(), status="失败", reason=str(e)))
        for origin in sorted(set(origins), key=visible_until):
            last = closed_label(origin, a)
            try:
                visible, members = history(part, origin, a)
            except (KeyError, TypeError, ValueError) as e:
                runs.append(dict(group=group, origin=origin.isoformat(), status="失败", reason=str(e)))
                continue
            for window in dict.fromkeys(a.get("windows", [0])):
                for method in names:
                    started_fit = perf_counter()
                    initial_fits = audit["fits"]
                    audit["candidates"] += 1
                    info = dict(
                        group=group, origin=origin.isoformat(), window=window, method=method, status="失败", retries=0
                    )
                    runs.append(info)
                    if cancelled and cancelled():
                        raise InterruptedError("已取消")
                    try:
                        check(len(visible) > 0, "无可见历史")
                        index = pd.date_range(visible.index.min(), last, freq=freq)
                        check(
                            len(index) and index[-1] == last and visible.index.isin(index).all(),
                            "起点或期间与频率不匹配",
                        )
                        if window:
                            check(len(index) >= window > 0, "定长窗口不足")
                            index = index[-window:]
                        s = visible.reindex(index)
                        check(np.isfinite(s.to_numpy(float)).all(), "缺期、未结算或状态异常")
                        info.update(n=len(s), start=str(index[0]), last_period=last.isoformat())
                        future = pd.date_range(last, periods=h + 1, freq=freq)[1:]
                        all_dates = index.append(future)
                        if method == names[0]:
                            training.extend(
                                dict(
                                    group=group,
                                    origin=origin.isoformat(),
                                    window=window,
                                    date=d,
                                    value=s[d],
                                    rows=members[d],
                                    timestamps=[timestamps[i - 1] for i in members[d]],
                                )
                                for d in index
                            )
                            if origin == cutoff and window == windows[0]:
                                actual = f"{group} 实测"
                                series.extend([[actual, d.isoformat(), s[d]] for d in index])
                                styles[actual] = dict(tone=5, name=legend(group, "实测"), legendgroup=actual, width=2)
                        ext = (
                            external_frame(part, all_dates, origin, a)
                            if method in ("calendar", "sarimax", "prophet")
                            else pd.DataFrame(index=all_dates)
                        )
                        info.update(external=ext.to_dict("list"), external_versions=ext.attrs.get("versions"))
                        with warnings.catch_warnings(record=True) as caught:
                            if method in DIAG:
                                diags.append(
                                    diagnostic(method, s, a, audit)
                                    .reset_index()
                                    .assign(group=group, method=method, origin=origin.isoformat())
                                )
                                info.update(status="完成")
                                continue
                            values, band = candidate(
                                method, s, all_dates, ext, a, info, audit, states, cancelled
                            )
                        info["warnings"] = [str(w.message) for w in caught]
                        period = a.get("period", 1)
                        scale = s.diff(period).abs().mean()
                        if method == "calendar":
                            states[-1]["as_of"] = visible_until(origin).isoformat()
                            states[-1]["actual"] = [truth.get(d, np.nan) for d in future]
                        info.update(
                            status="完成",
                            mase_period=period,
                            total=sum(values),
                            first=values[0],
                            interval="原生" if np.isfinite(band).all() else "无",
                            level=a.get("level", 0.95) if np.isfinite(band).all() else None,
                        )
                        if a.get("interval") == "empirical":
                            earlier = [
                                row
                                for row in pred
                                if row["method"] == method
                                and row["window"] == window
                                and row["group"] == group
                            ]
                            band, calibration = calibrated(earlier, visible, values, a.get("level", 0.95))
                            info.update(calibration)
                        elif a.get("interval") == "heuristic" and origin == cutoff:
                            residual = [
                                r["error"]
                                for r in pred
                                if r["group"] == group
                                and r["method"] == method
                                and r["window"] == window
                                and pd.notna(r["error"])
                            ]
                            radius = 1.96 * np.std(residual, ddof=1) if len(residual) >= 2 else np.nan
                            band = np.column_stack([np.array(values) - radius, np.array(values) + radius])
                            info.update(
                                interval="留出标准差启发带，未校准", residual_n=len(residual), level=None
                            )
                        for j, (d, v, (low, high)) in enumerate(zip(future, values, band, strict=True), 1):
                            actual = truth.get(d, np.nan)
                            pred.append(
                                dict(
                                    group=group,
                                    origin=origin.isoformat(),
                                    window=window,
                                    method=method,
                                    date=d.isoformat(),
                                    step=j,
                                    prediction=v,
                                    actual=actual,
                                    actual_rows=truth_members.get(d, []),
                                    error=v - actual,
                                    scale=scale,
                                    low=low,
                                    high=high,
                                )
                            )
                            label = f"{group} {method} {window} " + (
                                "未来" if origin == cutoff else f"回测{origin.isoformat()}"
                            )
                            series.append([label, d.isoformat(), v])
                            # 一种方法一个颜色，回测用虚线与未来区分；区间带同色变细，不进图例。
                            family = dict(tone=tone(group, method), legendgroup=f"{group} {method}")
                            styles[label] = dict(
                                **family,
                                name=legend(group, method, f"窗口{window}" if len(windows) > 1 else None,
                                            "未来" if origin == cutoff else f"回测自 {origin.isoformat()}"),
                                **({} if origin == cutoff else dict(dash="dash")),
                            )
                            styles[label + " 下界"] = styles[label + " 上界"] = dict(**family, showlegend=False, width=1)
                            if np.isfinite(low):
                                series.extend(
                                    [
                                        [label + " 下界", d.isoformat(), low],
                                        [label + " 上界", d.isoformat(), high],
                                    ]
                                )
                    except InterruptedError:
                        raise
                    except Exception as e:
                        info.update(
                            status="失败",
                            reason=str(e)[:300]
                            if method != "prophet"
                            else "Prophet 未完成，请核配套程序、数据及运行环境",
                        )
                    finally:
                        info.update(seconds=perf_counter() - started_fit, fits=audit["fits"] - initial_fits)
                        audit["retries"] += info["retries"]
    df = pd.DataFrame(pred)
    tables = dict(predictions=df, runs=pd.DataFrame(runs), training=pd.DataFrame(training))
    if diags:
        tables["diagnostics"] = pd.concat(diags)
    limits = ["回测比较为探索性，区间按步，不保证总量覆盖。"]
    if "published" not in a:
        limits.append("未还原历史修订版")
    stats = dict(
        target=a["y"],
        cutoff=cutoff.isoformat(),
        units=a.get("units", {}),
        limits=limits,
        runs=len(runs),
        candidates=audit["candidates"],
        fits=audit["fits"],
        retries=audit["retries"],
        failed=sum(r["status"] == "失败" for r in runs),
        examples=[
            {
                k: r[k]
                for k in (
                    "group",
                    "method",
                    "origin",
                    "window",
                    "total",
                    "reason",
                    "limit",
                    "interval",
                    "level",
                    "n",
                    "start",
                    "last_period",
                    "first",
                    "residual_n",
                    "calibration",
                    "total_calibration",
                    "total_band",
                )
                if k in r
            }
            for r in sorted(runs, key=lambda r: r["status"] != "失败")[:6]
        ],
    )
    if freq == "MS" and a.get("aggregate"):
        limits.append("MS 为月初标签，月末才计完整月，起点当月未结时从该月开始预测。")
    if len(df):
        keys = ["group", "method", "window"]
        test = df[df.origin != cutoff.isoformat()]
        metrics = []
        for by in (keys + ["origin"], keys + ["step"], keys):
            for k, block in test.groupby(by, dropna=False):
                metrics.append({**dict(zip(by, k)), **scores(block, h if "origin" in by else None)})
        # When a candidate fails, retain its own coverage but compare only intersecting dates.
        common = []
        for group, block in test.groupby("group", dropna=False):
            visible = block.dropna(subset=["actual"]).copy()
            visible["pair"] = list(zip(visible.method, visible.window))
            count = visible.groupby(["origin", "date"]).pair.transform("nunique")
            matched = visible[count == len(set(names)) * len(set(a.get("windows", [0])))]
            for (method, window), pairs in matched.groupby(["method", "window"]):
                totals = [part.error.sum() for _, part in pairs.groupby("origin") if len(part) == h]
                common.append(
                    dict(
                        group=group,
                        method=method,
                        window=window,
                        windows=len(totals),
                        total_mae=np.mean(np.abs(totals)) if totals else None,
                        **scores(pairs, None),
                    )
                )
        tables["same_windows"] = pd.DataFrame(common)
        stats["common_pairs"] = common[0]["n"] if common and len(groups) == 1 else None
        stats["matched"] = common[:4]
        if not common:
            limits.append("无完整同窗对照，不能比较未覆盖范围")
        tables["errors"] = pd.DataFrame(metrics)
        stats["validation"] = [m for m in metrics if "step" not in m and "origin" not in m][:6]
        if len(groups) > 1 and a.get("aggregate") == "sum":
            sub = (
                df[df.group != "独立总体"]
                .groupby(["method", "window", "origin", "date"])
                .prediction.agg(["sum", "count"])
                .reset_index()
            )
            tables["subtotal"] = sub.assign(
                expected=len(groups) - 1, complete=sub["count"] == len(groups) - 1
            )
        if a.get("chart"):
            tables["series"] = pd.DataFrame(series, columns=["series", "date", "value"])
            marks = {closed_label(origin, a).isoformat(): "回测起点" for origin in origins}
            marks[closed_label(cutoff, a).isoformat()] = "数据截止"
            stats["_charts"] = [
                (
                    "series",
                    f"{name} · {a['y']} · 截止 {cutoff.isoformat()} · 区间仅逐期",
                    dict(
                        kind="line",
                        x="date",
                        y="value",
                        group="series",
                        styles=styles,
                        x_title="日期",
                        y_title=a["y"],
                        vlines=[dict(at=at, label=label) for at, label in marks.items()],
                    ),
                )
            ]
    audit["forecast_seconds"] = perf_counter() - started
    return (dict(kind="calendar", models=states, options=a) if states else None), stats, tables
