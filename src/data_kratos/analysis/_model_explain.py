"""Explain the stored predictor, including its preprocessing and actual class axis."""

from itertools import combinations
from math import comb
from time import perf_counter

import numpy as np
import pandas as pd

from data_kratos.analysis._prediction import check, evaluate, matrix, predict


def outputs(s, x, scale):
    model = s["model"]
    z = matrix(x, s["space"])
    if not s["classes"]:
        return model.predict(z)[:, None]
    if scale == "probability":
        return model.predict_proba(z) * 100
    check(hasattr(model, "decision_function"), "该模型无决策分数")
    return model.decision_function(z).reshape(len(x), -1)


def generic(s, x, bg, scale, a, method):
    """Original-field interventional Shapley values. Recompute interactions for every coalition."""
    n, d = x.shape
    rng = np.random.default_rng(a.get("seed", 42))
    exact = method == "exact"
    rounds = a.get("rounds", 8)
    check(exact or rounds > 0, "近似需正轮数")
    arrays = []
    calls = 0
    for row in x.itertuples(index=False, name=None):
        paths = []
        if exact:
            masks = [frozenset(c) for k in range(d + 1) for c in combinations(range(d), k)]
        else:
            masks = {frozenset()}
            for _ in range(rounds):
                order = rng.permutation(d)
                for path in (order, order[::-1]):
                    paths.append(path)
                    masks.update(frozenset(path[:i]) for i in range(1, d + 1))
            masks = sorted(masks, key=lambda m: tuple(sorted(m)))
        values = {}
        for start in range(0, len(masks), 128):
            part = masks[start : start + 128]
            blocks = []
            for mask in part:
                block = bg.copy()
                for j in mask:
                    block[x.columns[j]] = row[j]
                blocks.append(block)
            y = outputs(s, pd.concat(blocks, ignore_index=True), scale)
            calls += len(y)
            values.update(zip(part, y.reshape(len(part), len(bg), -1).mean(axis=1)))
        base = values[frozenset()]
        phi = np.zeros((d, len(base)))
        if exact:
            for mask, v in values.items():
                for j in set(range(d)) - mask:
                    phi[j] += (values[mask | {j}] - v) / (d * comb(d - 1, len(mask)))
        else:
            for path in paths:
                mask = frozenset()
                for j in path:
                    phi[j] += (values[mask | {j}] - values[mask]) / len(paths)
                    mask = mask | {j}
        arrays.append(phi)
    return np.array(arrays), base, list(x.columns), calls


def special(s, x, bg, scale, native):
    model = s["model"]
    space = s["space"]
    z = matrix(x, space)
    owners = space["owners"]
    if "projection" in space:
        owners = [f"PC{i + 1}" for i in range(z.shape[1])]
    if native:
        check(scale != "probability", "原生线性分解仅解释决策分数或金额")
        phi = z[:, :, None] * np.atleast_2d(model.coef_).T
        return phi, np.atleast_1d(model.intercept_), owners, "coefficient"
    import shap

    background = matrix(bg, space)
    masker = shap.maskers.Independent(background, max_samples=len(bg))
    if hasattr(model, "coef_"):
        check(scale != "probability", "线性专用解释不直接给概率")
        exp = shap.LinearExplainer(model, masker)
    else:
        exp = shap.TreeExplainer(
            model, data=masker, model_output="probability" if scale == "probability" else "raw"
        )
    phi = np.array(exp.shap_values(z)).reshape(*z.shape, -1)
    factor = 100 if scale == "probability" else 1
    return (
        phi * factor,
        np.atleast_1d(exp.expected_value) * factor,
        owners,
        type(exp).__name__ + " " + shap.__version__,
    )


def chart(role, title, kind, x, y, group=None, **axes):
    return role, title, dict(kind=kind, x=x, y=y, **({"group": group} if group else {}), **axes)


def permutation(s, x, a, stats):
    check(not s.get("applied") and s["truth"], "需要带真值的原留出预测")
    y = pd.Series(s["truth"])
    x = x[y.notna()]
    y = y.dropna().tolist()
    check(len(y), "没有留出真值")
    metric = a.get("metric", s["options"].get("metric", "accuracy" if s["classes"] else "mae"))
    check(
        metric in (("accuracy", "macro_f1") if s["classes"] else ("mae", "rmse", "r2")),
        "请选择可估的分类或回归指标",
    )

    def score(frame):
        v = evaluate(y, predict(s, frame)[0], s["classes"] or None)[metric]
        check(v is not None, "指标在留出人群不可估")
        return v

    base = score(x)
    rng = np.random.default_rng(a.get("seed", 42))
    rows = []
    for group in a.get("groups", [[c] for c in x]):
        check(isinstance(group, list) and group and len(set(group)) == len(group), "每个置换组为不重复的特征数组")
        for i in range(a.get("repeats", 5)):
            other = x.copy()
            other[group] = x.iloc[rng.permutation(len(x))][group].to_numpy()
            v = score(other)
            rows.append(
                dict(
                    feature="+".join(group),
                    repeat=i + 1,
                    score=v,
                    loss=v - base if metric in ("mae", "rmse") else base - v,
                )
            )
    trials = pd.DataFrame(rows)
    rank = trials.groupby("feature").loss.agg(["mean", "std"]).reset_index().sort_values("mean", ascending=False)
    stats.update(
        seed=a.get("seed", 42),
        repeats=a.get("repeats", 5),
        metric=metric,
        baseline=base,
        n=len(y),
        limits=["相关输入可互相替代，负损失照录。"],
    )
    if a.get("chart"):
        stats["_charts"] = [chart("importance", "留出置换 · " + metric, "bar", "feature", "mean",
                                  x_title="特征", y_title="指标变化")]
    return None, stats, dict(importance=rank, trials=trials)


def explain(key, s, a):
    start = perf_counter()
    x = pd.DataFrame(s["observations"], columns=s["options"]["features"])
    check(len(x), "没有可解释的预测成员")
    stats = dict(
        version=s["version"],
        prediction=s["output"],
        source=s["source"],
        target=s["options"]["target"],
        training_source=s["training_source"],
        limits=["固定预测函数，相关特征替换可能产生罕见组合，不代表干预效果。"],
    )
    if key == "permutation":
        return permutation(s, x, a, stats)
    x.index = s["rows"]
    ids = pd.Series(s["identities"], index=x.index)
    if "rows" in a:
        check(len(set(a["rows"])) == len(a["rows"]), "请指定不重复的原始行")
        x = x.loc[a["rows"]]
    if "ids" in a:
        check(set(a["ids"]) <= set(ids.loc[x.index]), "指定身份不在本次预测中")
        x = x[ids.loc[x.index].isin(a["ids"])]
    check(len(x), "未选中成员")
    stats.update(n=len(x), classes=s["classes"], algorithm=type(s["model"]).__name__)
    if "projection" in s["space"]:
        stats["limits"].append("成分空间的分解不能直接归到原字段。")
    native = key == "explain"
    labels = s["classes"]
    if native and hasattr(s["model"], "feature_importances_"):
        space = s["space"]
        owners = (
            space["owners"]
            if "projection" not in space
            else [f"PC{i + 1}" for i in range(len(space["projection"]["axes"]))]
        )
        rank = (
            pd.DataFrame(dict(feature=owners, importance=s["model"].feature_importances_))
            .groupby("feature")
            .sum()
            .reset_index()
        )
        stats["limits"].append("树内置不纯度重要性只反映整体，不给个体方向。")
        if a.get("chart"):
            stats["_charts"] = [chart("importance", "不纯度重要性", "bar", "feature", "importance",
                                      x_title="特征", y_title="不纯度重要性")]
        return None, stats, dict(importance=rank)
    scale = a.get("scale", "score" if native else "probability") if labels else "value"
    check(scale in ("score", "probability") if labels else scale == "value", "输出尺度不适用")
    target = outputs(s, x, scale)
    axes = labels or [s["options"]["target"]]
    if len(labels) == 2 and scale == "score":
        axes = labels[1:]
    axis = [axes.index(a["label"])] if "label" in a else list(range(len(axes)))
    stats.update(
        scale=scale,
        outputs=[axes[j] for j in axis],
        unit="百分点"
        if scale == "probability"
        else "决策分数"
        if scale == "score"
        else s["options"].get("units", {}).get(s["options"]["target"], "目标原单位"),
    )
    name = f"{stats['target']} · {stats['outputs']} · {stats['unit']}"
    charts = []
    observations = pd.DataFrame({"row": x.index, "identity": ids.loc[x.index]})
    for c, rule in s["space"]["rules"].items():
        observations["raw:" + c] = x[c]
        if rule:
            observations["filled:" + c] = x[c].fillna(rule["fill"])
    tables = {"observations": observations}
    if key == "response":
        c = a["feature"]
        check(len(axis) == 1, "请指定一个目标类别 label")
        check(a["grid"] and len(set(a["grid"])) == len(a["grid"]), "网格需非空且不重复")
        rows = []
        training = pd.DataFrame(s["background"])[c].dropna()
        cat = c in s["options"].get("categorical", [])
        for value in a["grid"]:
            if cat:
                check(value in training.values, "未见类别，无法确定响应")
            changed = x.copy()
            changed[c] = value
            y = outputs(s, changed, scale)[:, axis[0]]
            rows.extend(dict(row=i, identity=ids[i], value=value, output=v) for i, v in zip(x.index, y))
        ice = pd.DataFrame(rows)
        pdp = ice.groupby("value", sort=False).output.agg(["mean", "count"]).reset_index()
        pdp["observed"] = [int((training == v).sum()) for v in pdp.value]
        if not cat:
            pdp["outside"] = ~pdp.value.between(training.min(), training.max())
            stats.update(training_range=[training.min(), training.max()], outside=int(pdp.outside.sum()))
        stats.update(feature=c, missing=int(x[c].isna().sum()))
        tables.update(pdp=pdp, ice=ice)
        output = {"probability": "预测概率", "score": "得分"}.get(scale, "预测值")
        charts = [
            chart("pdp", f"PDP · {c} · {name}", "line", "value", "mean", x_title=c, y_title=f"平均{output}"),
            # ICE 一人一条线：只看形状与离散度，不着色、不列图例。
            chart("ice", f"ICE · {c} · {name}", "line", "value", "output", "row", x_title=c,
                  y_title=output, individual=True),
        ]
    else:
        bg = pd.DataFrame(s["background"])
        bg.index = s["train_rows"]
        bg = bg.loc[a["background"]] if "background" in a else bg.head(a.get("background_size", 80))
        check(len(bg) and bg.index.is_unique, "背景为空或重复")
        method = a.get("method", "auto")
        if method == "auto" and (s["options"].get("categorical") or s["space"]["pairs"]) and not native:
            method = "generic"
        if native or method in ("auto", "special"):
            try:
                phi, base, owners, method_used = special(s, x, bg, scale, native)
                check(
                    len(base) == len(axes) and np.allclose(base + phi.sum(axis=1), target, atol=1e-5),
                    "专用输出轴或还原值不符",
                )
            except Exception as exc:
                if native or method == "special":
                    raise
                stats["limits"].append("专用解释不适用，改用同一模型原字段替换：" + str(exc)[:140])
                method = "generic"
        if not native and method not in ("auto", "special"):
            check(method in ("generic", "exact", "permutation"), "解释器选项无效")
            cost = (2 ** len(x.columns)) * len(bg) * len(x)
            budget = a.get("budget", 100000)
            if method == "generic":
                method = "exact" if cost <= budget else "permutation"
            if method == "exact":
                check(cost <= budget, f"完整枚举需 {cost} 行预测，超过所给预算")
            else:
                rounds = min(a.get("rounds", 8), (budget // (len(bg) * len(x)) - 1) // (2 * len(x.columns)))
                check(rounds > 0, "预算不足一轮，请缩小样本或背景或提高预算")
                a = dict(a, rounds=rounds)
                stats.update(rounds=rounds, seed=a.get("seed", 42))
                stats["limits"].append("排列近似存在抽样波动，相近项排序不确定。")
            phi, base, owners, cost = generic(s, x, bg, scale, a, method)
            stats["evaluated_rows"] = cost
            method_used = method
        check(np.allclose(base + phi.sum(axis=1), target, atol=1e-5), "解释未还原目标输出")
        if len(set(owners)) < len(owners):
            stats["limits"].append("独热列先按原字段合并有符号贡献，再对各样本取绝对值汇总。")
        stats.update(
            method=method_used,
            base=base[axis],
            background_n=0 if native else len(bg),
            max_error=np.abs(base + phi.sum(axis=1) - target).max(),
        )
        if not native:
            tables["reference"] = pd.DataFrame(dict(row=bg.index))
        else:
            coefficients = np.atleast_2d(s["model"].coef_)
            tables["transformed"] = pd.DataFrame(
                matrix(x, s["space"]), columns=[f"column_{j}" for j in range(len(owners))]
            )
            tables["transformed"].insert(0, "row", x.index)
            tables["weights"] = pd.DataFrame(
                [
                    dict(output=axes[j], feature=c, position=i, coefficient=coefficients[j, i])
                    for j in axis
                    for i, c in enumerate(owners)
                ]
            )
        local = []
        for c in dict.fromkeys(owners):
            sums = phi[:, np.array(owners) == c, :].sum(axis=1)
            for j in axis:
                for i, row in enumerate(x.index):
                    local.append(
                        dict(
                            row=row,
                            identity=ids[row],
                            label=axes[j],
                            feature=c,
                            value=x.at[row, c] if c in x else None,
                            contribution=sums[i, j],
                            base=base[j],
                            output=target[i, j],
                        )
                    )
        detail = pd.DataFrame(local)
        rank = (
            detail.assign(magnitude=detail.contribution.abs())
            .groupby(["label", "feature"])
            .magnitude.mean()
            .reset_index()
        )
        tables.update(local=detail, importance=rank.sort_values("magnitude", ascending=False))
        if len(axis) == max(1, len(labels)):
            tables["overall"] = rank.groupby("feature").magnitude.mean().reset_index()
        else:
            stats["limits"].append("类别未覆盖全部输出，完整分类平均未知。")
        charts = [chart("importance", "平均绝对贡献 · " + name, "bar", "feature", "magnitude", "label",
                        x_title="特征", y_title="平均绝对贡献")]
        if len(x) == 1:
            charts.append(
                chart(
                    "local",
                    f"{ids[x.index[0]]} · 基准 {stats['base']} · {name}",
                    "bar",
                    "feature",
                    "contribution",
                    "label",
                    x_title="特征",
                    y_title="贡献",
                )
            )
        if c := a.get("feature"):
            check(c in x and c in owners, "依赖图须选有实际原值和贡献的列")
            tables["dependence"] = detail[detail.feature == c]
            charts.append(
                chart("dependence", f"{c} 原值与贡献 · {name}", "scatter", "value", "contribution", "label",
                      x_title=c, y_title="贡献")
            )
    if a.get("chart"):
        stats["_charts"] = charts
    stats["seconds"] = perf_counter() - start
    return None, stats, tables
