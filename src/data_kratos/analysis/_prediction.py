"""Predictive validation. Split the raw rows before estimating any transformation."""

import warnings

import numpy as np
import pandas as pd
from sklearn import ensemble, linear_model, metrics, model_selection
from sklearn.decomposition import PCA
from sklearn.preprocessing import StandardScaler

from data_kratos.analysis._table_args import column_ids


def check(condition, message):
    if not condition:
        raise ValueError(message)


def records(frame):
    return frame.astype(object).where(frame.notna(), None).to_dict("records")


def dates(frame, key):
    return pd.to_datetime(frame[key], utc=True, format="mixed")


def partitions(f, a, folds=None, *, history=None):
    """Yield raw indices. Retain even immature history when identifying returning entities."""
    mode = a["split"]
    temporal = mode in ("time", "future_new")
    required = []
    if temporal or a.get("available"):
        required.append("time")
    if temporal and not folds:
        required.append("cutoff")
    if mode in ("entity", "future_new"):
        required.append("entity")
    if a.get("mature"):
        required.append("as_of")
    missing = [key for key in required if a.get(key) is None]
    if missing:
        labels = dict(time="预测时点列", cutoff="留出起点", entity="实体键列", as_of="标签观察截止")
        raise ValueError(f"{mode} 缺少 {', '.join(missing)}（{'、'.join(labels[k] for k in missing)}）。")
    seed = a.get("seed", 42)
    fraction = a.get("fraction", 0.2)
    check(0 < fraction < 1, "留出比例必须在 0 和 1 之间")
    ix = f.index.to_numpy()
    if mode == "full":
        check(not folds, "全量重训仅用指定固定参数")
        yield ix, ix[:0]
        return
    if temporal:
        t = dates(f, a["time"])
        check(t.notna().all(), "缺时间无法确认先后")
        if mode == "future_new":
            history = f if history is None else history
            seen_at = dates(history, a["time"])
            ids = history[a["entity"]]
            check(ids.notna().all(), "缺实体键无法确认新客")
        times = np.sort(t.unique())
        if folds:
            check(
                len(times) > folds,
                f"训练期只有 {len(times)} 个时间点，无法做 {folds} 折前推比较。"
                "可保留原切分与截止日，用单个固定候选和 cv=0 评价最终留出，不能据此比较候选。",
            )
            ranges = [(times[j[0]], times[j[-1]]) for _, j in model_selection.TimeSeriesSplit(folds).split(times)]
        else:
            ranges = [(pd.to_datetime(a["cutoff"], utc=True), t.max())]
        for start, stop in ranges:
            train, test = t < start, t.between(start, stop)
            if mode == "future_new":
                test &= ~f[a["entity"]].isin(ids[seen_at < start])
            if a.get("mature"):
                train &= dates(f, a["mature"]) <= start
            yield ix[train], ix[test]
        return
    if mode == "entity":
        group = f[a["entity"]]
        check(group.notna().all(), "存在空实体键")
        cv = (
            model_selection.GroupKFold(folds, shuffle=True, random_state=seed)
            if folds
            else model_selection.GroupShuffleSplit(1, test_size=fraction, random_state=seed)
        )
        pairs = cv.split(ix, groups=group)
    else:
        check(mode == "row", "请选择 row/entity/time/future_new/full")
        cv = (
            model_selection.KFold(folds, shuffle=True, random_state=seed)
            if folds
            else model_selection.ShuffleSplit(1, test_size=fraction, random_state=seed)
        )
        pairs = cv.split(ix)
    for train, test in pairs:
        yield ix[train], ix[test]


def numeric(s):
    values = pd.to_numeric(s, errors="raise").astype(float)
    check(not np.isinf(values).any(), f"{s.name} 包含非有限值")
    return values


def fit_space(x, a):
    cats = a.get("categorical", [])
    check(set(cats) <= set(x), "类别字段须属于特征")
    rules = {}
    owners = []
    for c in x:
        s = x[c].dropna()
        if s.empty:
            rules[c] = {}
        elif c in cats:
            levels = sorted(s.unique().tolist())
            ref = a.get("references", {}).get(c, levels[0])
            check(ref in levels, f"{c} 参照未在训练中出现")
            rules[c] = dict(fill=s.mode().iloc[0], ref=ref, levels=[v for v in levels if v != ref])
            owners.extend([c] * (len(levels) - 1))
        else:
            rules[c] = dict(fill=float(numeric(s).median()))
            owners.append(c)
    space = dict(rules=rules, pairs=a.get("interactions", []))
    for left, right in space["pairs"]:
        check(rules.get(left) and rules.get(right) and not {left, right}.intersection(cats), "交互限数值特征")
        owners.append(f"{left}×{right}")
    raw = matrix(x, space)
    keep = np.flatnonzero(raw.std(axis=0) > 0)
    check(len(keep), "训练内无可区分特征")
    scaler = StandardScaler().fit(raw[:, keep])
    space.update(
        keep=keep.tolist(),
        owners=[owners[i] for i in keep],
        mean=scaler.mean_.tolist(),
        scale=scaler.scale_.tolist(),
    )
    if "pca" in a:
        space.update(projection=projection(matrix(x, space), a["pca"]))
    return space


def projection(x, dims):
    p = PCA(svd_solver="full").fit(x)
    rank = int(np.linalg.matrix_rank(x - p.mean_))
    check(rank, "零总方差，无法投影")
    cumulative = p.explained_variance_ratio_.cumsum()
    if type(dims) is float and 0 < dims <= 1:
        dims = int(np.searchsorted(cumulative + 1e-14, dims) + 1)
    check(type(dims) is int and 0 < dims <= rank, f"有效维数仅 {rank}")
    return dict(
        center=p.mean_.tolist(),
        axes=p.components_[:dims].tolist(),
        variance=p.explained_variance_.tolist(),
        ratio=p.explained_variance_ratio_.tolist(),
        cumulative=cumulative.tolist(),
    )


def matrix(x, space):
    cols, filled = [], {}
    for c, rule in space["rules"].items():
        if not rule:
            continue
        s = x[c]
        if "levels" in rule:
            s = s.where(s.notna(), rule["fill"])
            cols.extend((s == level).astype(float) for level in rule["levels"])
        else:
            filled[c] = numeric(s).fillna(rule["fill"])
            cols.append(filled[c])
    for left, right in space["pairs"]:
        cols.append(filled[left] * filled[right])
    check(cols, "没有有效预测列")
    z = np.column_stack(cols)
    if "keep" in space:
        z = (z[:, space["keep"]] - space["mean"]) / space["scale"]
    if p := space.get("projection"):
        z = (z - p["center"]) @ np.transpose(p["axes"])
    return z


def estimator(cfg, classification, seed):
    name = cfg["algorithm"]
    alpha = cfg.get("alpha", 1.0)
    ratio = cfg.get("ratio", 0.5)
    if name == "forest":
        cls = ensemble.RandomForestClassifier if classification else ensemble.RandomForestRegressor
        return cls(random_state=seed)
    if name == "boost":
        cls = ensemble.GradientBoostingClassifier if classification else ensemble.GradientBoostingRegressor
        return cls(random_state=seed)
    if classification:
        check(name == "logistic", "分类支持 logistic/forest/boost")
        penalty = cfg.get("penalty", "l2")
        mix = {"none": 0.0, "l2": 0.0, "l1": 1.0, "elasticnet": ratio}[penalty]
        return linear_model.LogisticRegression(
            C=np.inf if penalty == "none" else 1 / alpha,
            solver="saga" if mix else "lbfgs",
            l1_ratio=mix,
            max_iter=4000,
            random_state=seed,
        )
    return {
        "ols": linear_model.LinearRegression(),
        "ridge": linear_model.Ridge(alpha),
        "lasso": linear_model.Lasso(alpha, max_iter=4000),
        "elasticnet": linear_model.ElasticNet(alpha, l1_ratio=ratio, max_iter=4000),
    }[name]


def evaluate(y, pred, labels=None):
    if not len(y):
        return {"n": 0, "reason": "无已成熟真值"}
    if labels is None:
        y, pred = np.asarray(y, float), np.asarray(pred, float)
        e = pred - y
        return dict(
            n=len(y),
            mae=np.abs(e).mean(),
            rmse=np.sqrt(np.mean(e**2)),
            r2=metrics.r2_score(y, pred) if np.ptp(y) else None,
            bias=e.mean(),
            predicted=pred.sum(),
            actual=y.sum(),
            difference=e.sum(),
        )
    classes = list(labels) + [v for v in np.unique(y).tolist() if v not in labels]
    cm = metrics.confusion_matrix(y, pred, labels=classes)
    rows = []
    for j, label in enumerate(classes):
        hit, actual, called = int(cm[j, j]), int(cm[j].sum()), int(cm[:, j].sum())
        rows.append(
            dict(
                label=label,
                support=actual,
                predicted=called,
                precision=hit / called if called else None,
                recall=hit / actual if actual else None,
                f1=2 * hit / (actual + called) if actual + called else None,
            )
        )
    macro = {
        k: np.mean([r[k] for r in rows]) if all(r[k] is not None for r in rows) else None
        for k in ("precision", "recall", "f1")
    }
    return dict(
        n=len(y),
        accuracy=cm.trace() / len(y),
        confusion=cm.tolist(),
        classes=rows,
        macro=macro,
        macro_f1=macro["f1"],
        unseen=classes[len(labels) :],
    )


def predict(state, x):
    model = state["model"]
    z = matrix(x, state["space"])
    if not state["classes"]:
        return model.predict(z), None
    prob = model.predict_proba(z)
    labels = state["classes"]
    if len(labels) == 2:
        j = labels.index(state["positive"])
        return np.where(prob[:, j] >= state["threshold"], labels[j], labels[1 - j]), prob
    return model.predict(z), prob


def fit(f, train, test, a, cfg, audit):
    x, y = f[a["features"]], f[a["target"]]
    cls = a["task"] == "classification"
    check(
        len(train) > 0 and (len(test) > 0 or a["split"] == "full"), "指定切分没有有效训练或留出成员，目标未验证"
    )
    yt = y.loc[train]
    labels = sorted(yt.unique().tolist()) if cls else []
    if cls:
        check(len(labels) > 1, "训练只含一类")
    space = fit_space(x.loc[train], a)
    alg = estimator(cfg, cls, a.get("seed", 42))
    audit["fits"] += 1
    with warnings.catch_warnings(record=True) as seen:
        warnings.simplefilter("always")
        alg.fit(matrix(x.loc[train], space), yt)
    state = dict(
        model=alg, space=space, classes=labels, config=cfg, options=a, warnings=[str(w.message) for w in seen]
    )
    if len(labels) == 2:
        state.update(positive=a.get("positive", labels[-1]), threshold=cfg.get("threshold", 0.5))
        check(state["positive"] in labels and 0 <= state["threshold"] <= 1, "正类或阈值无效")
    else:
        check("threshold" not in cfg, "阈值仅适用二分类")
    return state


def unknown(x, space):
    return {
        c: x[c].notna() & ~x[c].isin([r["ref"], *r["levels"]]) for c, r in space["rules"].items() if "levels" in r
    }


def registered_metrics(frames, reports, first):
    """Use registered holdout scores only. Align locally on source rows, never on table order."""
    from data_kratos.contracts.observations import model_observations

    scopes, rows, versions = [], [], []
    for name in [first, *(k for k in reports if k != first)]:
        s = model_observations(reports[name])
        versions.append(s["version"])
        frame = frames[name].dropna(subset=["actual"])
        check(frame["row"].is_unique, "原始留出行号不唯一，无法对齐")
        truth = {r.row: (None if pd.isna(r.identity) else r.identity, r.actual) for r in frame.itertuples()}
        opts = s["split_options"]
        scope = (s["training_source"], s["target"], s["task"], s["split"],
                 {k: v for k, v in opts.items() if k != "name"}, s.get("positive"),
                 s.get("classes"), s.get("threshold"), truth)
        scopes.append(scope)
        for role in ("prediction", "baseline"):
            score = s[role]
            check(len(truth) == score["n"], "原评分成员数与登记指标不一致")
            keys = ("accuracy", "macro_f1") if s["task"] == "classification" else ("mae", "rmse", "r2", "bias")
            base = dict(model=name, version=s["version"], target=s["target"], split=s["split"],
                        algorithm=s.get("algorithm") if role == "prediction" else s["baseline_rule"],
                        role=role, n=len(truth))
            rows.append({**base, **{k: score.get(k) for k in keys}})
            for j, cls in enumerate(score.get("classes", [])):
                rows.append({**base, **{k: v for k, v in cls.items() if k != "role"},
                             "class_role": cls.get("role"), "predicted_counts": score["confusion"][j],
                             "predicted_labels": [c["label"] for c in score["classes"]]})
    comparable = bool(scopes[0][-1]) and all(scope == scopes[0] for scope in scopes)
    limits = [] if comparable else ["口径、成员或真值不同，或无可评分真值。各版仅分别列示，不作净效应比较。"]
    for row in rows:
        row["comparison"] = "同口径" if comparable else "分别列示"
    return None, dict(versions=versions, comparable=comparable, limits=limits), {"metrics": pd.DataFrame(rows, dtype=object)}


def scored(state, x, ids):
    pred, prob = predict(state, x)
    out = pd.DataFrame(dict(row=x.index + 1, identity=list(ids), prediction=pred), index=x.index)
    if prob is not None:
        for i, label in enumerate(state["classes"]):
            out[f"P({label})"] = prob[:, i]
    for c, mask in unknown(x, state["space"]).items():
        if mask.any():
            out[f"unknown:{c}"] = mask
    return out


def train(f, a, audit):
    f = f.reset_index(drop=True).copy()
    features = column_ids(a["features"], f.columns, ["args", "features"])
    target = a["target"]
    check(target not in features and a.get("mature") not in features, "目标、标签成熟列不可作特征")
    check(a["task"] in ("classification", "regression"), "task 须为 classification 或 regression")
    if "metric" in a:
        check(
            a["metric"] in (("mae", "rmse", "r2") if a["task"] == "regression" else ("accuracy", "macro_f1")),
            "优先指标与任务不匹配",
        )
    if a["task"] == "regression":
        f[target] = numeric(f[target])
    raw_train, raw_test = next(partitions(f, a))
    if a.get("mature"):
        f.loc[~(dates(f, a["mature"]) <= pd.to_datetime(a["as_of"], utc=True)), target] = np.nan
    late = pd.Series(False, index=f.index)
    for col, key in a.get("available", {}).items():
        check(col in features, "可用时点应对应实际特征")
        late |= ~(dates(f, key) <= dates(f, a["time"]))
    valid = ~late & f[target].notna()
    tr = raw_train[valid.iloc[raw_train]]
    check(len(tr), "指定切分下无可用且标签成熟的训练成员，未验证")
    te = raw_test[~late.iloc[raw_test]]
    candidates = []
    for entry in a.get("candidates", ["auto"]):
        cfg = {"algorithm": entry} if isinstance(entry, str) else dict(entry)
        name = cfg["algorithm"]
        cfg["algorithm"] = {"auto": "boost", "gbrt": "boost", "linear": "elasticnet"}.get(name, name)
        check(not set(cfg) - {"algorithm", "alpha", "penalty", "ratio", "threshold"}, "候选参数未支持")
        allowed = {"algorithm"}
        if cfg["algorithm"] in ("ridge", "lasso", "elasticnet", "logistic"):
            allowed.add("alpha")
            check(cfg.get("alpha", 1) > 0, "正则强度须为正数")
        if cfg["algorithm"] == "logistic":
            allowed.add("penalty")
        if a["task"] == "classification":
            allowed.add("threshold")
        if cfg["algorithm"] == "elasticnet" or cfg.get("penalty") == "elasticnet":
            allowed.add("ratio")
            check(0 <= cfg.get("ratio", 0.5) <= 1, "混合比例须在0和1之间")
        check(not cfg.keys() - allowed, f"{name} 不适用参数 {sorted(cfg.keys() - allowed)}")
        if cfg not in candidates:
            candidates.append(cfg)
    check(candidates, "没有候选模型")
    metric = a.get("metric", "accuracy" if a["task"] == "classification" else "mae")
    folds = a.get("cv", 3 if len(candidates) > 1 else 0)
    check(len(candidates) == 1 or folds >= 2, "比较需训练内分折")
    details, comparison = [], []
    check(type(folds) is int and (folds == 0 or folds >= 2), "交叉验证至少两折")
    winner = candidates[0]
    if folds:
        # Fold windows and validation labels use the outer training pool. Identity
        # history also includes earlier rows that could never be fitted or scored.
        splits = list(partitions(f.loc[raw_train], a, folds, history=f))
        for i, cfg in enumerate(candidates):
            scores = []
            for j, (t, v) in enumerate(splits):
                t, v = t[valid.loc[t]], v[valid.loc[v]]
                row = dict(candidate=i + 1, fold=j + 1, train=(t + 1).tolist(), validation=(v + 1).tolist())
                try:
                    m = fit(f, t, v, a, cfg, audit)
                    p, _ = predict(m, f.loc[v, features])
                    score = evaluate(f.loc[v, target], p, m["classes"] or None)[metric]
                    row.update(space=m["space"], score=score, warnings=m["warnings"])
                    if score is not None:
                        scores.append(score)
                except ValueError as exc:
                    row.update(error=str(exc))
                details.append(row)
            complete = len(scores) == folds
            comparison.append(
                dict(
                    candidate=i + 1,
                    config=cfg,
                    mean=np.mean(scores) if complete else None,
                    sd=np.std(scores) if complete else None,
                    valid=len(scores),
                )
            )
        eligible = [r for r in comparison if r["mean"] is not None]
        if len(candidates) > 1:
            check(
                eligible,
                "训练内无完整可比候选，未用最终留出选型。可保留原切分，用单个固定候选和 cv=0 验证。",
            )
            choose = min if metric in ("mae", "rmse") else max
            winner = choose(eligible, key=lambda r: r["mean"])["config"]
    state = fit(f, tr, te, a, winner, audit)
    labels = state["classes"]
    x = f.loc[te, features]
    ids = f[a["id"]] if a.get("id") else pd.Series(f.index + 1)
    pred = scored(state, x, ids.loc[te]) if len(te) else pd.DataFrame()
    sample = pd.DataFrame(dict(row=f.index + 1, identity=ids, role="excluded"))
    for key in ("entity", "time", "mature"):
        if key in a:
            sample[key] = f[a[key]]
    sample.loc[f[target].isna(), "role"] = "unlabelled"
    if a.get("mature") and a["split"] in ("time", "future_new"):
        cutoff = pd.to_datetime(a["cutoff"], utc=True)
        sample.loc[(dates(f, a["time"]) < cutoff) & ~(dates(f, a["mature"]) <= cutoff), "role"] = "immature"
    if a["split"] == "future_new":
        sample.loc[
            (dates(f, a["time"]) >= pd.to_datetime(a["cutoff"], utc=True)) & ~f.index.isin(raw_test), "role"
        ] = "returning"
    sample.loc[late, "role"] = "late feature"
    sample.loc[tr, "role"] = "train"
    sample.loc[te, "role"] = "holdout"
    stats = dict(
        target=target,
        task=a["task"],
        split=a["split"],
        train=len(tr),
        holdout=len(te),
        excluded=len(f) - len(tr) - len(te),
        excluded_by_role={role: int(count) for role, count in sample["role"].value_counts().items()
                          if role not in ("train", "holdout")},
        late=int(late.sum()),
        classes=labels,
        selected=winner,
        cv=comparison,
        metric=metric,
        limits=state["warnings"] + ["未知类别按参照编码，缺失用训练中位数或众数。关联与预测不证明干预效果。"],
    )
    stats.update(
        algorithm=type(state["model"]).__name__,
        features=features,
        seed=a.get("seed", 42),
        baseline_rule="训练众数" if labels else "训练均值",
        split_options={
            k: a[k]
            for k in (
                "time",
                "entity",
                "cutoff",
                "fraction",
                "as_of",
                "mature",
                "available",
                "window",
                "name",
                "units",
            )
            if k in a
        },
    )
    if "logistic" == winner["algorithm"]:
        stats.update(
            solver=state["model"].solver,
            penalty=winner.get("penalty", "l2"),
            converged=not any("converg" in w.lower() for w in state["warnings"]),
        )
    if not a.get("available"):
        stats["limits"].append("特征可用时点由所给口径确定，未逐行核时。")
    if not a.get("mature"):
        stats["limits"].append("有值标签按已成熟计算，未核观察窗口。")
    if a.get("mature") and a["split"] in ("time", "future_new"):
        stats["limits"].append(
            f"最终训练标签须在 {a['cutoff']} 前或当日成熟，留出真值回看到 {a['as_of']}。"
            "分折时训练标签还须在该折验证开始时成熟。"
        )
    if a["split"] == "future_new":
        stats["limits"].append("新客按各次切分点前可查的全部身份判定，含未成熟、缺标签或不可拟合的记录。")
    if a["split"] == "full":
        stats["limits"].append("全量重训版本未作留出验证，复用绑定 membership 表。")
    if "time" in a:
        stats["history_start"] = str(dates(f, a["time"]).min())
    for key in ("positive", "threshold"):
        if key in state:
            stats[key] = state[key]
    if len(te):
        pred["actual"] = f.loc[te, target]
        for key in ("entity", "time", "mature"):
            if key in a:
                pred[key] = f.loc[te, a[key]]
        pred["baseline"] = f.loc[tr, target].mode().iloc[0] if labels else f.loc[tr, target].mean()
        known = pred.dropna(subset=["actual"])
        for key in ("prediction", "baseline"):
            stats[key] = evaluate(known.actual.tolist(), known[key].tolist(), labels or None)
        stats["unknown"] = {k: int(v.sum()) for k, v in unknown(x, state["space"]).items()}
        stats["unlabelled"] = len(x) - len(known)
        if not len(known):
            stats["limits"].append("留出真值均缺失，未能评价预测能力。")
        elif labels:
            stats["limits"].append("混淆矩阵行是真值，列是预测；分母为零及不完整宏平均留空。")
        elif stats["prediction"]["r2"] is None:
            stats["limits"].append("留出目标恒定，R²不可估。")
        if group := a.get("group"):
            pred["segment"] = f.loc[te, group]
    state.update(
        background=records(f.loc[tr, features]),
        train_rows=(tr + 1).tolist(),
        observations=records(x),
        rows=(te + 1).tolist(),
        identities=ids.loc[te].tolist(),
        truth=pred.actual.tolist() if len(te) else [],
    )
    tables = {
        "predictions": pred,
        "membership": sample,
        "folds": pd.DataFrame(details),
        "transformation": pd.DataFrame(
            [
                dict(
                    space=state["space"],
                    algorithm=type(state["model"]).__name__,
                    parameters=state["model"].get_params(),
                )
            ]
        ),
    }
    if len(te) and "segment" in pred:
        tables["segments"] = pd.DataFrame(
            [
                dict(segment=group, **evaluate(rows.actual.tolist(), rows.prediction.tolist(), labels or None))
                for group, rows in pred.dropna(subset=["actual"]).groupby("segment", dropna=False)
            ]
        )
    return state, stats, tables


def apply(state, f, a):
    features = state["options"]["features"]
    missing = set(features) - set(f)
    check(not missing, f"新表缺字段 {sorted(missing)}，未重新拟合或打分")
    x = f[features].copy()
    identity = a.get("id", state["options"].get("id"))
    ids = f[identity] if identity in f or "id" in a else f.index + 1
    reason = pd.Series("", index=f.index)
    options = state["options"]
    for feature, seen in options.get("available", {}).items():
        time = options["time"]
        missing_dates = [key for key in (time, seen) if key not in f]
        if missing_dates:
            reason.loc[reason == ""] = f"{feature} 无法核时，缺列 {', '.join(missing_dates)}"
            continue
        at = pd.to_datetime(f[time], utc=True, format="mixed", errors="coerce")
        known = pd.to_datetime(f[seen], utc=True, format="mixed", errors="coerce")
        reason.loc[(reason == "") & (at.isna() | known.isna())] = f"{feature} 无法核时，检查 {seen} 和 {time}"
        reason.loc[(reason == "") & (known > at)] = f"{feature} 可用时间 {seen} 晚于 {time}"
    for c, rule in state["space"]["rules"].items():
        if rule and "levels" not in rule:
            val = pd.to_numeric(x[c], errors="coerce")
            reason.loc[(reason == "") & x[c].notna() & ~np.isfinite(val)] = "非数值或非有限输入"
            x[c] = val
    bad = reason != ""
    ok = x[~bad]
    out = pd.DataFrame(dict(row=f.index + 1, identity=ids, reason=reason))
    if len(ok):
        values = scored(state, ok, out.loc[ok.index, "identity"])
        out = out.join(values.drop(columns=["row", "identity"]))
    else:
        out["prediction"] = np.nan
    state = dict(
        state,
        observations=records(ok),
        rows=(ok.index + 1).tolist(),
        identities=out.loc[ok.index, "identity"].tolist(),
        truth=[],
        applied=True,
    )
    return (
        state,
        dict(
            target=state["options"]["target"],
            classes=state["classes"],
            valid=len(ok),
            selected=state["config"],
            threshold=state.get("threshold"),
            positive=state.get("positive"),
            failed=int(bad.sum()),
            failures=reason[bad].value_counts().to_dict(),
            unknown={k: int(v.sum()) for k, v in unknown(ok, state["space"]).items()},
            limits=["沿用训练转换，未知类别按参照处理。新表未评价。"],
        ),
        {"predictions": out},
    )
