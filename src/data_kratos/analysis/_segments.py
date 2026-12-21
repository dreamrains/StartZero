"""Versioned segments and projections. Keep identities independently of display labels."""

import operator

import numpy as np
import pandas as pd
import psutil
from scipy.cluster import hierarchy
from sklearn import metrics
from sklearn.cluster import KMeans
from sklearn.preprocessing import StandardScaler

from data_kratos.analysis._model_explain import chart
from data_kratos.analysis._prediction import check, dates, projection, records
from data_kratos.analysis._table_args import column_ids


def identities(f, a):
    if "id" not in a:
        return pd.Series(f.index + 1, index=f.index)
    return f[a["id"]]


def finish(state, out, stats, tables, charts, a):
    stats.update(total=len(out), unassigned=int(out.group.isna().sum()), noise=int((out.group == -1).sum()))
    state.update(assignments=records(out[["identity", "group"]]), has_id="id" in a)
    stats["noise_share"] = stats["noise"] / stats["valid"] if stats.get("valid") else None
    if a.get("chart"):
        stats["_charts"] = charts
    return state, stats, dict(members=out, **tables)


def rfm(f, a, prior=None, roster=None):
    check("id" in a, "请指定客户身份列 id")
    check(a["id"] in f, f"输入表缺少身份列 {a['id']}")
    if roster is not None and "order" in a:
        check(a["id"] in roster, f"名单缺少身份列 {a['id']}")
    ids = identities(f, a)
    stats = dict(limits=[])
    if "order" in a:
        end = pd.to_datetime(a["cutoff"], utc=True)
        start = pd.to_datetime(a["start"], utc=True)
        recent = pd.to_datetime(a.get("recent_start", a["start"]), utc=True)
        check(start <= end and recent <= end, "窗口起点晚于截止")
        day = dates(f, a["date"])
        check(day.notna().all() and ids.notna().all() and f[a["order"]].notna().all(), "订单、时间与对象须可识别")
        lines = pd.DataFrame(dict(identity=ids, order=f[a["order"]], date=day, net=pd.to_numeric(f[a["amount"]])))
        check(np.isfinite(lines.net).all(), "金额缺失或非有限")
        lines = lines[day <= end]
        if "line_id" in a:
            line_id = f.loc[lines.index, a["line_id"]]
            check(line_id.is_unique and line_id.notna().all(), "明细键重复或缺失，需明确去重口径")
        else:
            stats["limits"].append("未提供明细键，按各行均有效处理，无法识别重复导入。")
        if "cancelled" in a:
            cancelled = f.loc[lines.index, a["cancelled"]]
            check(cancelled.isin([0, 1]).all(), "取消标记须为0或1")
            lines = lines[~cancelled.groupby([lines.identity, lines.order]).transform("max").astype(bool)]
        orders = lines.groupby(["identity", "order"]).agg(date=("date", "min"), net=("net", "sum")).reset_index()
        orders = orders[orders.net > 0]
        if roster is None:
            scope = "transactions"
            stats["limits"].append("仅覆盖有可见交易记录的身份，未提供当期名单。")
        elif a.get("complete"):
            scope = "roster"
        else:
            scope = "unknown"
            stats["limits"].append("当期覆盖未确认，不能将无记录视为未购。")
        roster_ids = roster[a["id"]] if roster is not None else ids[day <= end].drop_duplicates()
        check(roster_ids.notna().all() and roster_ids.is_unique, "名单身份须唯一")
        out = pd.DataFrame(index=pd.Index(roster_ids, name="identity"))
        out["R"] = (end - orders[orders.date >= recent].groupby("identity").date.max()).dt.days
        eligible = orders[orders.date >= start].groupby("identity")
        out["F"] = eligible.size()
        out["M"] = eligible.net.sum()
        out["history"] = np.where(
            out.F.notna(),
            "window",
            np.where(
                out.index.isin(orders.identity), "outside", "no purchase" if a.get("complete") else "unknown"
            ),
        )
        if a.get("complete"):
            out[["F", "M"]] = out[["F", "M"]].fillna(0)
        out = out.reset_index()
        stats.update(orders=len(orders), window=[a["start"], a["cutoff"]])
        stats["limits"].append("按对象和订单合并截止前净额，退款为同单负数，仅保留净额正的订单，首行日期取最早。")
    else:
        scope = "summary"
        check(ids.is_unique and ids.notna().all(), "汇总表须一人一行")
        out = pd.DataFrame(dict(identity=ids))
        for col, src in zip("RFM", a.get("features", list("RFM")), strict=True):
            out[col] = pd.to_numeric(f[src])
        stats["limits"].append("汇总输入无法复核原始订单。")
    check(not np.isinf(out[list("RFM")].to_numpy(dtype=float)).any(), "RFM含非有限值")
    rules = a.get("rules", [])
    funcs = {"lt": operator.lt, "le": operator.le, "gt": operator.gt, "ge": operator.ge, "eq": operator.eq}
    hits = []
    for i, (c, op, value) in enumerate(rules):
        check(c in ("R", "F", "M"), "请选择 R/F/M")
        name = f"rule{i + 1}"
        out[name] = funcs[op](out[c].astype("Float64"), value)
        hits.append(name)
    if hits:
        passed = out[hits[0]]
        for name in hits[1:]:
            passed = passed & out[name]
        out["hit"] = passed
        stats.update(hits=int(passed.sum()), unknown=int(passed.isna().sum()))
    cuts = {}
    if "bins" in a:
        bins = a["bins"]
        check(type(bins) is int and bins >= 2, "分档数须为至少2的整数")
        scores = []
        for c in "RFM":
            cuts[c] = prior["cuts"][c] if prior else out[c].quantile(np.arange(1, bins) / bins).dropna().tolist()
            levels = np.searchsorted(cuts[c], out[c].to_numpy(dtype=float, na_value=np.nan), side="left")
            out[c + "_score"] = (
                pd.Series(bins - levels if c == "R" else levels + 1)
                .where(out[c].notna() & (len(cuts[c]) > 0))
                .astype("Int64")
            )
            scores.append(c + "_score")
        out["group"] = (
            out[scores].astype("string").agg(lambda r: "-".join(r) if r.notna().all() else None, axis=1)
        )
        stats.update(cuts=cuts, effective={c: int(out[c].nunique()) for c in scores})
        stats["limits"].append("同值同档，切点归低值侧，R 反向。编码不是等距数值。")
    else:
        out["group"] = out["hit"].map({True: "hit", False: "other"}) if hits else None
    tables = {"hits": out[out.hit.fillna(False)]} if hits else {}
    stats["population"] = scope
    state = prior.copy() if prior else dict(kind="rfm", options=a, cuts=cuts)
    state["population"] = scope
    return finish(state, out, stats, tables, [], a)


def transform(x, a, space=None):
    if space is None:
        scaler = StandardScaler().fit(x)
        space = (
            dict(mean=scaler.mean_.tolist(), scale=scaler.scale_.tolist())
            if a.get("standardize", True)
            else dict(mean=0, scale=1)
        )
        if "pca" in a:
            space["projection"] = projection((x - space["mean"]) / space["scale"], a["pca"])
    z = (x - space["mean"]) / space["scale"]
    if p := space.get("projection"):
        z = (z - p["center"]) @ np.transpose(p["axes"])
    return z, space


def km(x, z, k, a, audit, stability):
    check(type(k) is int and 0 < k <= len(x), "群数须在有效记录数以内")
    audit["fits"] += 1
    model = KMeans(k, n_init=10, random_state=42).fit(z)
    labels = model.labels_
    sizes = np.unique(labels, return_counts=True)[1]
    row = dict(k=k, actual=len(sizes), min_size=min(sizes), inertia=model.inertia_)
    if 1 < len(sizes) < len(x):
        row.update(
            silhouette=metrics.silhouette_score(z, labels),
            CH=metrics.calinski_harabasz_score(z, labels),
            DB=metrics.davies_bouldin_score(z, labels),
        )
        if model.inertia_ == 0:
            row.update(CH=None, reason="群内离差为零")
    else:
        row.update(reason="群数不足或全为单成员")
    aris = []
    frac = a.get("fraction", 0.8)
    check(0 < frac <= 1, "重抽比例须在(0,1]")
    for seed in range(a.get("repeats", 0 if "k" in a else 5)):
        ix = np.random.default_rng(seed).choice(len(x), int(len(x) * frac), replace=False)
        rec = dict(seed=seed, k=k, positions=(ix + 1).tolist())
        stability.append(rec)
        if len(ix) < k or len(sizes) < 2:
            rec.update(reason="样本不足或单簇")
            continue
        try:
            sub, space = transform(x[ix], a)
        except ValueError as err:
            rec.update(reason=str(err))
            continue
        audit["fits"] += 1
        trial = KMeans(k, n_init=10, random_state=seed).fit(sub)
        pred = trial.predict(transform(x, a, space)[0])
        rec.update(space=space, centers=trial.cluster_centers_.tolist())
        if len(np.unique(pred)) < 2:
            rec.update(reason="退化为单簇")
            continue
        rec.update(ari=metrics.adjusted_rand_score(labels, pred))
        aris.append(rec["ari"])
    row.update(valid=len(aris), ARI=np.mean(aris) if aris else None, sd=np.std(aris) if aris else None)
    return model, row


def density(z, eps, minimum):
    """Query each point once. Expand from core points in input order."""
    from scipy.spatial import cKDTree

    tree = cKDTree(z)
    available = psutil.virtual_memory().available
    neighborhoods = []
    required = 0
    for point in z:
        indices = np.asarray(tree.query_ball_point(point, eps), dtype=np.intp)
        required += indices.nbytes
        check(required <= available, f"DBSCAN 邻域索引至少需 {required} 字节，超出可用内存，未抽样")
        neighborhoods.append(indices)
    counts = np.array([len(row) for row in neighborhoods])
    core = counts >= minimum
    labels = np.full(len(z), -1, dtype=int)
    group = 0
    for seed in np.flatnonzero(core):
        if labels[seed] != -1:
            continue
        labels[seed] = group
        pending = [seed]
        while pending:
            neighbors = neighborhoods[pending.pop()]
            fresh = neighbors[labels[neighbors] == -1]
            labels[fresh] = group
            pending.extend(fresh[core[fresh]])
        group += 1
    return labels, counts, core


def cluster(kind, f, a, audit, prior=None):
    features = column_ids(a["features"], f.columns, ["args", "features"])
    raw = f[features]
    check(all(pd.api.types.is_numeric_dtype(raw[c]) for c in features), "聚类只支持数值列")
    check(not np.isinf(raw.to_numpy(dtype=float)).any(), "非有限值")
    data = raw.dropna()
    check(len(data), "没有联合有效行")
    x = data.to_numpy(dtype=float)
    ids = identities(f, a)
    out = pd.DataFrame(dict(row=f.index + 1, identity=ids))
    for c in features:
        out["input:" + c] = f[c]
    profile = a.get("profile", [])
    missing_profile = [c for c in profile if c not in f] if prior else []
    profile = [c for c in profile if c not in missing_profile]
    if profile:
        column_ids(profile, f.columns, ["args", "profile"])
        check(not set(features) & set(profile), "画像额外指标与聚类特征重复")
    if kind == "kmeans":
        check(a.get("standardize", True), "KMeans 使用 StandardScaler")
    stats = dict(
        valid=len(x),
        missing=raw.isna().sum().to_dict(),
        constant=[c for c in features if data[c].nunique() == 1],
        standardize=a.get("standardize", True),
        limits=["距离随量纲与重复计权变化。群体不证明风险或干预效果。"],
    )
    tables, charts = {}, []
    if missing_profile:
        stats["missing_profile"] = missing_profile
        stats["limits"].append(f"新表缺少画像指标 {missing_profile}，仅省略这些画像，未改变分群。")
    if kind in ("ward", "dbscan"):
        stats["potential_pairs"] = len(x) * (len(x) - 1) // 2
    if kind == "pca":
        a = dict(a, pca=a.get("pca", int(np.linalg.matrix_rank(x - x.mean(axis=0)))))
    z, space = transform(x, a, prior["space"] if prior else None)
    state = prior.copy() if prior else dict(kind=kind, options=a, space=space)
    if p := space.get("projection"):
        for j in range(z.shape[1]):
            out.loc[data.index, f"PC{j + 1}"] = z[:, j]
        tables["axes"] = pd.DataFrame(p["axes"], columns=features)
        tables["variance"] = pd.DataFrame(
            dict(
                component=np.arange(1, len(p["ratio"]) + 1),
                variance=p["variance"],
                ratio=p["ratio"],
                cumulative=p["cumulative"],
            )
        )
        stats.update(dimensions=z.shape[1], cumulative=p["cumulative"][z.shape[1] - 1])
        charts.append(chart("variance", "碎石图", "line", "component", "variance",
                            x_title="主成分", y_title="解释方差"))
        if a.get("dimensions") == 3 and z.shape[1] < 3:
            stats["limits"].append("有效投影不足三维，未补造坐标。")
        if z.shape[1] >= 3 and a.get("dimensions") == 3:
            charts.append(
                chart(
                    "members",
                    "三维主成分投影",
                    "scatter",
                    "PC1",
                    "PC2",
                    "group" if kind != "pca" or "color" in a else None,
                )
            )
            charts[-1][2]["z"] = "PC3"
        elif z.shape[1] >= 2:
            charts.append(
                chart(
                    "members",
                    "主成分投影",
                    "scatter",
                    "PC1",
                    "PC2",
                    "group" if kind != "pca" or "color" in a else None,
                )
            )
    if kind == "pca":
        out["group"] = f[a["color"]] if "color" in a else None
        if a.get("chart"):
            stats["_charts"] = charts
        tables["transformation"] = pd.DataFrame([dict(features=features, space=space)])
        return None, stats, dict(members=out, **tables)
    if kind == "kmeans":
        if not prior:
            options = [a["k"]] if "k" in a else a.get("candidates", list(range(2, min(6, len(x) - 1) + 1)) or [1])
            check(options and len(set(options)) == len(options), "请给非空不重复的候选群数")
            stability, comparisons = [], []
            for k in options:
                model, row = km(x, z, k, a, audit, stability)
                comparisons.append(row)
                if "k" not in a:
                    tables[f"groups_{k}"] = pd.DataFrame(
                        dict(row=data.index + 1, identity=ids[data.index], group=model.labels_)
                    )
            tables["comparison"] = pd.DataFrame(comparisons)
            tables["comparison"]["inertia_drop"] = -tables["comparison"].inertia.diff()
            tables["stability"] = pd.DataFrame(stability)
            stats.update(comparison=comparisons)
            if "k" not in a:
                stats["limits"].append("未指定群数，仅比较候选。重抽稳定性不能代替跨期验证。")
                if a.get("chart"):
                    stats["_charts"] = [chart("comparison", "群数与簇内平方和", "line", "k", "inertia",
                                              x_title="群数 k", y_title="簇内平方和")]
                return None, stats, tables
            state.update(centers=model.cluster_centers_.tolist())
        centers = np.array(state["centers"])
        distances = np.linalg.norm(z[:, None, :] - centers, axis=2)
        labels = distances.argmin(axis=1)
        out.loc[data.index, "distance"] = distances.min(axis=1)
        if len(centers) > 1:
            out.loc[data.index, "second_distance"] = np.sort(distances, axis=1)[:, 1]
            out.loc[data.index, "second"] = np.argsort(distances, axis=1, kind="stable")[:, 1]
        stats.update(requested=len(centers))
        tables["centers"] = pd.DataFrame(centers, columns=[f"axis{i + 1}" for i in range(z.shape[1])])
    elif kind == "ward":
        check(len(x) >= 2, "合并需要至少两条")
        check(("k" in a) != ("height" in a), "按群数或高度切树，请选择一个")
        required = stats["potential_pairs"] * np.dtype(float).itemsize * 2
        check(
            required <= psutil.virtual_memory().available,
            f"Ward 距离与工作副本约需 {required} 字节，超出可用内存，未抽样",
        )
        tree = hierarchy.linkage(z, method="ward")
        tables["merges"] = pd.DataFrame(tree, columns=["left", "right", "height", "size"])
        tables["leaves"] = pd.DataFrame(
            dict(leaf=np.arange(len(x)), row=data.index + 1, identity=ids[data.index])
        )
        if "k" in a:
            check(type(a["k"]) is int and 1 <= a["k"] <= len(x), "群数不可行")
            labels = hierarchy.cut_tree(tree, n_clusters=a["k"]).ravel()
        else:
            check(np.isfinite(a["height"]) and a["height"] >= 0, "高度须非负有限")
            labels = hierarchy.fcluster(tree, t=a["height"], criterion="distance")
        stats["limits"].append("同高度按实际合并顺序切群数；按高度时含等号。叶节点从0开始。")
        if a.get("chart"):
            d = hierarchy.dendrogram(tree, no_plot=True)
            tables["branches"] = pd.DataFrame(
                [
                    (j, xv, yv)
                    for j, (xx, yy) in enumerate(zip(d["icoord"], d["dcoord"]))
                    for xv, yv in zip(xx, yy)
                ],
                columns=["merge", "position", "height"],
            )
            tables["leaves"]["position"] = 5 + 10 * np.argsort(d["leaves"])
            tree_chart = chart("branches", "Ward 合并树", "dendrogram", "position", "height", "merge",
                               x_title="叶节点", y_title="合并高度")
            tree_chart[2]["leaves"] = [str(ids.iloc[data.index[i]]) for i in d["leaves"]]
            # 切树的位置画出来：切群数时保留最后 k-1 次合并，取它们中第一个与其前一次合并的中点；
            # 同高度按实际合并顺序，与 cut_tree 一致。
            heights = tree[:, 2]
            k = a.get("k")
            if k:
                below = heights[len(heights) - k] if k < len(x) else 0
                above = heights[len(heights) - k + 1] if k > 1 else (below or heights[-1])
                tree_chart[2]["cut"] = dict(at=(below + above) / 2 if below < above else above, label=f"切为 {k} 群")
            else:
                tree_chart[2]["cut"] = dict(at=a["height"], label=f"高度 {a['height']:g}")
            charts.append(tree_chart)
        audit["fits"] += 1
    else:
        check(
            np.isfinite(a["eps"]) and a["eps"] > 0 and type(a["min_samples"]) is int and a["min_samples"] > 0,
            "eps 须正有限，min_samples 须正整数",
        )
        labels, neighbors, core = density(z, a["eps"], a["min_samples"])
        stats["neighbor_entries"] = int(neighbors.sum())
        out["role"] = pd.Series(index=f.index, dtype=object)
        out.loc[data.index, "role"] = np.where(core, "core", np.where(labels == -1, "noise", "border"))
        out.loc[data.index, "neighbors"] = neighbors
        stats.update(
            core=int(core.sum()),
            border=int(((labels != -1) & ~core).sum()),
            eps=a["eps"],
            min_samples=a["min_samples"],
        )
        stats["limits"].append("邻域含自身，边界归属可随行序变化；噪声不等于异常。")
        audit["fits"] += 1
    out["group"] = pd.Series(pd.NA, index=f.index, dtype="Int64")
    out.loc[data.index, "group"] = labels
    out["group"] = out.group.astype("Int64")
    if kind == "dbscan":
        stats["noise_examples"] = ids.loc[data.index[labels == -1]].head(3).tolist()
    sizes, profiles = [], []
    for label in sorted(set(labels) - {-1}):
        mask = labels == label
        pos = data.index[mask]
        group = z[mask]
        rep = pos[np.linalg.norm(group - group.mean(axis=0), axis=1).argmin()]
        sizes.append(
            dict(group=label, size=len(pos), share=len(pos) / len(x), representative=ids[rep], row=rep + 1)
        )
        for c in features + profile:
            values = f.loc[pos, c].dropna()
            overall = f.loc[data.index, c].mean()
            profiles.append(
                dict(
                    group=label,
                    feature=c,
                    used=c in features,
                    n=len(values),
                    missing=len(pos) - len(values),
                    mean=values.mean(),
                    median=values.median(),
                    sd=values.std(ddof=1),
                    overall=overall,
                    difference=values.mean() - overall,
                    q25=values.quantile(0.25),
                    q75=values.quantile(0.75),
                )
            )
    stats.update(clusters=len(sizes), sizes=sizes[:10])
    stats["singletons"] = sum(row["size"] == 1 for row in sizes)
    if stats["singletons"]:
        stats["limits"].append("单成员群的样本标准差不可估。")
    if len(stats["constant"]) == len(features):
        stats["limits"].append("全部特征恒定，无法区分。")
    stats["limits"].append("占比分母为有效行（含噪声），代表取运算空间距群均值最近的实际成员。")
    tables.update(
        sizes=pd.DataFrame(sizes),
        profiles=pd.DataFrame(profiles),
        transformation=pd.DataFrame([dict(features=features, space=space)]),
    )
    if sizes:
        charts.append(chart("sizes", "群规模", "bar", "group", "size", x_title="群", y_title="成员数"))
    return finish(state, out, stats, tables, charts, a)


def migrate(states, a):
    left, right = states
    check(all(s.get("has_id") for s in states), "需两期明确身份列")
    frames = [pd.DataFrame(s["assignments"]) for s in states]
    for f in frames:
        check(f.identity.notna().all() and f.identity.is_unique, "身份缺失或重复，无法核对迁移")
    joined = frames[0].merge(frames[1], on="identity", how="outer", suffixes=("_from", "_to"), indicator=True)
    joined["status"] = (
        joined["_merge"].map({"left_only": "exit", "right_only": "new", "both": "common"}).astype(object)
    )
    limits = []
    scopes = [
        s.get("population", "unknown" if "order" in s.get("options", {}) else "summary")
        for s in states
        if s.get("kind") == "rfm"
    ]
    if scopes and scopes not in (["roster", "roster"], ["summary", "summary"]):
        joined.loc[joined.status.isin(["exit", "new"]), "status"] = "unknown"
        limits.append("两期名单覆盖不可比，单侧可见的身份不能推断为退出或新增。")
    both = joined.status == "common"
    cols = ["group_from", "group_to"]
    joined.loc[both & joined[cols].eq(-1).any(axis=1), "status"] = "noise"
    joined.loc[both & joined[cols].isna().any(axis=1), "status"] = "missing"
    valid = joined[joined.status == "common"]
    grid = pd.crosstab(valid.group_from, valid.group_to)
    table = grid.stack().rename("count").reset_index()
    table["denominator"] = table.groupby("group_from")["count"].transform("sum")
    table["share"] = table["count"] / table.denominator
    same = left["version"] == right["version"]
    stats = dict(
        comparable=len(valid),
        coverage=joined.status.value_counts().to_dict(),
        same_version=same,
        versions=[left["version"], right["version"]],
        limits=limits,
    )
    if scopes:
        stats["populations"] = scopes
    if not same:
        limits.append("不同版本仅反映重叠，群号不代表同群，不能推断行为改变。")
    if all(s.get("kind") == "dbscan" for s in states):
        stats.update(
            eps=[s["options"]["eps"] for s in states], min_samples=[s["options"]["min_samples"] for s in states]
        )
        if {"role_from", "role_to"} <= set(joined):
            difference = (
                both & joined.role_from.notna() & joined.role_to.notna() & (joined.role_from != joined.role_to)
            )
            stats.update(
                role_changes=int(difference.sum()),
                examples=records(joined.loc[difference, ["identity", "role_from", "role_to"]].head(5)),
            )
            joined["role_changed"] = difference.where(both)
    if len(table) and a.get("chart"):
        stats["_charts"] = [chart("migration", "共同成员交叉表", "bar", "group_from", "count", "group_to",
                                  x_title="原群", y_title="成员数")]
    return None, stats, dict(migration=table, changes=joined.drop(columns="_merge"))
