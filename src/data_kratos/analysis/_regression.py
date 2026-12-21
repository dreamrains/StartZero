"""Joint estimation sample and model matrix for descriptive regression."""
from itertools import product

import numpy as np
import pandas as pd

from data_kratos.analysis import _comparisons, _types
from data_kratos.analysis._table_args import column_id, column_ids, single_table
from data_kratos.contracts.errors import Invalid

ID = "regression.fit@1"
PARAMS = {
    "chart": {"enum": ["interval", "residual"], "description": "回归系数区间或残差对拟合值诊断图，交接图种均为 chart_kind=scatter"},
    "input": {"type": "string"},
    "model": {"enum": ["ols", "factor", "logit", "poisson", "nb2", "quantile"], "required": True,
              "description": "OLS含原尺度和标准化，factor为旧标准化因素筛选，事件用logit，计数Poisson或NB2，条件分位quantile"},
    "outcome": {"type": "string", "required": True},
    "features": {"type": "array", "required": True, "description": "解释列含控制变量，首列默认作为主要对比"},
    "focus": {"type": "string", "description": "主解释列，默认features首列。并列同样本未调整结果"},
    "references": {"type": "object", "description": "类别列名到参照原值的映射。未列出的解释列按连续数值处理"},
    "interactions": {"type": "array", "description": "两列名一组，如[[参与,活跃]]，主项保留"},
    "contrast": {"type": "array", "description": "主解释列按[原值,新值]计算平均对比；二值默认按参照到另一水平"},
    "increment": {"type": "number", "description": "主解释列为连续值时，逐行增加指定量后计算平均变化"},
    "unit": {"type": "string", "required": True, "description": "每行观察单位的说明"},
    "id_column": {"type": "string", "description": "独立单位键列，用于检查重复"},
    "time_column": {"type": "string", "description": "观察时间说明列，本项不自动入模"},
    "event": {"description": "logit必填事件原值"},
    "exposure": {"type": "string", "description": "问发生率时给暴露量列，固定log偏置；问次数省略"},
    "rate_scale": {"type": "number", "description": "率的分母单位数量，例如每百天填100"},
    "quantiles": {"type": "array", "description": "quantile必填，如[0.5,0.9]"},
}


def validate(a, frames):
    _, f = single_table(a, frames, set(PARAMS))
    model = a.get("model")
    if "chart" in a and a["chart"] not in PARAMS["chart"]["enum"]:
        raise Invalid("请选择interval或residual", ["args", "chart"])
    if model not in PARAMS["model"]["enum"]:
        raise Invalid("请选择已支持的统计模型", ["args", "model"])
    if not isinstance(a.get("unit"), str) or not a["unit"].strip():
        raise Invalid("请明确观察单位", ["args", "unit"])
    for key in ("outcome", "id_column", "time_column", "exposure"):
        if key in a or key == "outcome":
            column_id(a.get(key), f.columns, ["args", key])
    features = column_ids(a.get("features"), f.columns, ["args", "features"])
    if a["outcome"] in features:
        raise Invalid("目标不能解释自身", ["args", "features", a["outcome"]])
    focus = column_id(a.get("focus", features[0]), features, ["args", "focus"])
    refs = a.get("references", {})
    if not isinstance(refs, dict):
        raise Invalid("请给类别参照映射", ["args", "references"])
    for k, v in refs.items():
        column_id(k, features, ["args", "references", k])
        if not _types.scalar_kind(v) or v == "":
            raise Invalid("需要参照原值", ["args", "references", k])
    pairs = a.get("interactions", [])
    if not isinstance(pairs, list):
        raise Invalid("请给交互列对列表", ["args", "interactions"])
    for i, pair in enumerate(pairs):
        if len(column_ids(pair, features, ["args", "interactions", i])) != 2:
            raise Invalid("基础交互需两个主项", ["args", "interactions", i])
    if "contrast" in a:
        c = a["contrast"]
        if (not isinstance(c, list) or len(c) != 2 or c[0] == c[1] or
                not all(_types.scalar_kind(x) if focus in refs else _types.finite_number(x) for x in c)):
            raise Invalid("请给主要解释列的两个不同对比值", ["args", "contrast"])
    if "increment" in a and (focus in refs or "contrast" in a or not _types.finite_number(a["increment"])):
        raise Invalid("增量适用于连续主解释列，和固定水平对比分别指定", ["args", "increment"])
    if model == "logit":
        if not _types.scalar_kind(a.get("event")) or a["event"] == "":
            raise Invalid("请明确事件原值", ["args", "event"])
    elif "event" in a:
        raise Invalid("仅二元模型按指定事件估计", ["args", "event"])
    if "exposure" in a and model not in ("poisson", "nb2"):
        raise Invalid("暴露量偏置用于计数模型", ["args", "exposure"])
    if a.get("exposure") == a["outcome"]:
        raise Invalid("暴露量不能使用目标本身", ["args", "exposure"])
    if "rate_scale" in a and ("exposure" not in a or not _types.finite_number(a["rate_scale"]) or a["rate_scale"] <= 0):
        raise Invalid("请给正的率单位及暴露量列", ["args", "rate_scale"])
    if model == "quantile":
        q = a.get("quantiles")
        if not isinstance(q, list) or not q or not all(_types.finite_number(v) and 0 < v < 1 for v in q):
            raise Invalid("请给介于0和1之间的分位点列表", ["args", "quantiles"])
    return {**a, "focus": focus, "interactions": pairs, "references": refs}


def _sample(a, frame):
    numeric = [k for k in a["features"] if k not in a["references"]]
    if a["model"] != "logit":
        numeric.append(a["outcome"])
    if "exposure" in a:
        numeric.append(a["exposure"])
    fields = [a["outcome"], *a["features"]]
    if "exposure" in a:
        fields.append(a["exposure"])
    missing, invalid, raw = {}, {}, {}
    include = np.ones(len(frame), dtype=bool)
    for key in dict.fromkeys(fields):
        column = frame[key]
        blank = np.array([pd.isna(x) or x == "" for x in column], dtype=bool)
        if key in numeric:
            _types.require_number_format(column, ["args", key])
            values = np.array([_comparisons._number(x) for x in column], dtype=float)
            bad = ~np.isfinite(values)
            if key == a.get("exposure"):
                bad |= values <= 0
            if key == a["outcome"] and a["model"] in ("poisson", "nb2"):
                bad |= (values < 0) | (values != np.floor(values))
            invalid[key] = (np.flatnonzero(bad & ~blank)+1).tolist()
            include &= ~bad
        else:
            values = np.array(column.tolist(), dtype=object)
        raw[key] = values
        missing[key] = (np.flatnonzero(blank)+1).tolist()
        include &= ~blank
    rows = np.flatnonzero(include)
    return ({k: v[rows] for k, v in raw.items()},
            dict(rows=(rows+1).tolist(), missing=missing, invalid=invalid))


def _design(a, data, names):
    terms = []
    parts = {}
    for name in names:
        parts[name] = []
        if name in a["references"]:
            ref = a["references"][name]
            levels = list(dict.fromkeys(data[name]))
            if ref not in levels:
                raise Invalid("参照值不在联合样本中", ["args", "references", name])
            parts[name] = [(name, v) for v in levels if v != ref]
        else:
            parts[name] = [(name, None)]
        terms.extend((x,) for x in parts[name])
    for x, y in a["interactions"]:
        if x in names and y in names:
            terms.extend(product(parts[x], parts[y]))

    def matrix(fixed=None):
        columns = [np.ones(len(data[a["outcome"]]))]
        for term in terms:
            x = columns[0]
            for name, level in term:
                v = (fixed or {}).get(name, data[name])
                x = x*(v if level is None else v == level)
            columns.append(x)
        return np.column_stack(columns)

    return matrix, terms


def _vif(x):
    scores = []
    for j in range(1, x.shape[1]):
        column = x[:, j]
        rest = np.delete(x, j, axis=1)
        resid = column-rest @ np.linalg.lstsq(rest, column, rcond=None)[0]
        total = np.sum((column-column.mean())**2)
        error = float(resid @ resid)
        scores.append(float(total/error) if total and error > np.finfo(float).eps*total else None)
    return scores


def _contrast(a, data, matrix, names):
    focus = a["focus"]
    if "increment" in a:
        return [(dict(variable=focus, increment=a["increment"]),
                 [matrix(), matrix({focus: data[focus]+a["increment"]})])]
    levels = list(dict.fromkeys(data[focus]))
    values = a.get("contrast")
    if not values and len(levels) == 2:
        ref = a["references"].get(focus)
        values = [ref, next(x for x in levels if x != ref)] if ref is not None else sorted(levels)
    if not values:
        return []
    if focus in a["references"] and any(v not in levels for v in values):
        raise Invalid("对比水平在联合样本中不存在", ["args", "contrast"])
    levels = [_types.preview_value(v) for v in values]
    main = [matrix({focus: v}) for v in values]
    results = [(dict(variable=focus, levels=levels, fixed={}), main)]
    modifiers = {k for pair in a["interactions"] if focus in pair for k in pair}
    for k in names:
        if k == focus or len(set(data[k])) != 2:
            continue
        for v in dict.fromkeys(data[k]):
            spec = dict(variable=focus, levels=levels, fixed={k: _types.preview_value(v)})
            if k in modifiers:
                results.append((spec, [matrix({focus: z, k: v}) for z in values]))
            elif a["model"] == "logit" and len(names) == 2:
                # With just one binary control the two conditional probabilities
                # already occur in the main prediction matrices. No extra test.
                row = np.flatnonzero(data[k] == v)[0]
                results.append((dict(**spec, descriptive=True), [m[row:row+1] for m in main]))
    return results


def _term_name(term):
    return " × ".join(name if level is None else f"{name}={level}" for name, level in term)


def _standardize(v):
    # Subtract an observed origin before summing small differences at large offsets.
    shifted = v-v[0]
    centered = shifted-shifted.mean()
    scale = centered.std()
    return centered/scale if scale else centered


def _context(a, frame, rows, out):
    limits = out["limits"]
    if "id_column" in a:
        values = frame[a["id_column"]].iloc[rows]
        known = [_types.scalar_key(v) for v in values if not pd.isna(v) and v != ""]
        out.update(id_column=a["id_column"], id_missing=len(rows)-len(known),
                   repeated_rows=len(known)-len(set(known)))
        if out["id_missing"]:
            limits.append("单位键缺失的估计行无法核对是否重复。")
        if out["repeated_rows"]:
            limits.append("单位有重复，独立假设可能不成立。未作聚类校正。")
    if "time_column" in a:
        key = a["time_column"]
        raw = frame[key].iloc[rows]
        present = [v for v in raw if not pd.isna(v) and v != ""]
        dates = [_types.calendar_timestamp(v) for v in present]
        values = dates if any(v is not None for v in dates) else [_comparisons._number(v) for v in present]
        known = [(v, i) for i, v in enumerate(values) if v is not None]
        span = None
        if known:
            try:
                span = [_types.preview_value(present[op(known)[1]]) for op in (min, max)]
            except TypeError:
                limits.append("观察时间的时区口径不一致，无法比较范围。")
        out["time"] = dict(column=key, included=key in a["features"], range=span,
                           missing=len(rows)-len(present), invalid=len(present)-len(known))
        if not known or len(known) < len(rows):
            limits.append("观察时间有缺失或不能解析，范围仅覆盖有效时间。")
        limits.append("未作序列相关校正。")


def estimate(a, frame):
    from data_kratos.analysis._fits import fit

    data, effects = _sample(a, frame)
    n = len(effects["rows"])
    model, focus = a["model"], a["focus"]
    limits = ["解释限于联合有效样本及所列控制项，不能由关联推出因果或新样本预测能力。"]
    if model == "quantile":
        limits.append("条件分位数差不代表固定一批人的变化，也不能据此分解均值差。")
    out = dict(input_rows=len(frame), n=n, excluded=len(frame)-n, model=model, outcome=a["outcome"],
               features=a["features"], focus=focus, references=a["references"], interactions=a["interactions"],
               unit=a["unit"], limits=limits)
    for kind in ("invalid", "missing"):
        out[kind] = {k: len(rows) for k, rows in effects[kind].items() if rows}
    if not n:
        limits.append("没有联合有效样本。")
        return out, effects
    _context(a, frame, np.asarray(effects["rows"])-1, out)
    y = data[a["outcome"]]
    exposure = data.get(a.get("exposure"))
    if model == "logit":
        y = (y == a["event"]).astype(float)
        out.update(event=a["event"], events=int(y.sum()), non_events=int(n-y.sum()))
    if model in ("poisson", "nb2"):
        out.update(total=float(y.sum()), zeros=int((y == 0).sum()), exposure=a.get("exposure"),
                   exposure_total=float(exposure.sum()) if exposure is not None else None,
                   rate_scale=a.get("rate_scale", 1))
    levels = list(dict.fromkeys(data[focus]))
    if focus in a["references"] or len(levels) == 2:
        raw = []
        for v in levels:
            mask = data[focus] == v
            part = dict(level=_types.preview_value(v), n=int(mask.sum()), mean=float(y[mask].mean()))
            if model == "logit":
                part["events"] = int(y[mask].sum())
                part["non_events"] = part["n"]-part["events"]
            if model in ("poisson", "nb2"):
                part["count"] = float(y[mask].sum())
                if exposure is not None:
                    part["exposure"] = float(exposure[mask].sum())
                    part["rate"] = part["count"]*out["rate_scale"]/part["exposure"]
            raw.append(part)
        out["observed"] = raw
        if model == "logit":
            limits.append("按组核对事件和非事件数。少数观测可使赔率比大幅变化，区间为大样本近似。")
    if y.min() == y.max() and not (model in ("poisson", "nb2") and y.sum()):
        limits.append("目标恒定或事件仅一类，不估计因素差异。")
        return out, effects

    if model == "factor":
        y = _standardize(y)
        out["scale"] = "目标与非恒定设计列均标准化，拟合值和残差也按标准化尺度"

    def run(names, role):
        matrix, terms = _design(a, data, names)
        x = matrix()
        if model == "factor":
            for i in range(1, x.shape[1]):
                x[:, i] = _standardize(x[:, i])
        scores = _vif(x)
        labels = [_term_name(t) for t in terms]
        unstable = [label for label, score in zip(labels, scores) if score is None or score >= 10]
        info = dict(terms=labels, vif=scores, unstable=unstable, rank=int(np.linalg.matrix_rank(x)), limits=[])
        if unstable:
            info["limits"].append("VIF不可估或达到10，相关系数项不稳定。")
        if model == "factor":
            if n < len(terms)+5:
                info["limits"].append("标准化因素路径有效行不足特征数加5。")
                return info
            keep = [i for i, s in enumerate(scores) if s is not None and s < 10]
            info["excluded_terms"] = unstable
            labels = [labels[i] for i in keep]
            x = x[:, [0]+[i+1 for i in keep]]
            info.update(fitted_terms=labels, rank=int(np.linalg.matrix_rank(x)))
            if info["rank"] < x.shape[1]:
                info["limits"].append("筛选后设计矩阵仍不满秩，无法识别。")
                return info
        elif info["rank"] < x.shape[1] or any(k in a["references"] and len(set(data[k])) < 2 for k in names):
            info["limits"].append("指定控制集合不满秩或类别无变化，无法识别，未自动删除控制项。")
            return info
        if x.shape[1] == 1:
            info["limits"].append("无可用解释项。")
            return info
        contrasts = [] if model == "factor" else _contrast(a, data, matrix, names)
        derivative = None
        if model == "logit" and focus not in a["references"] and len(set(data[focus])) > 2:
            derivative = matrix({focus: 1.})-matrix({focus: 0.})
        fits, details = fit(a, x, y, labels, exposure, contrasts, derivative)
        if "max_cook" in fits:
            fits["max_cook"]["row"] = effects["rows"][fits["max_cook"]["position"]-1]
        effects[role] = details
        info["limits"].extend(fits.pop("limits", []))
        info.update(fits)
        return info

    if len(a["features"]) > 1:
        out["unadjusted"] = run([focus], "unadjusted")
    out["adjusted"] = run(a["features"], "adjusted")
    if "unadjusted" in out:
        def primary(fit):
            if fit.get("contrasts"):
                return fit["contrasts"][0]["difference"]
            return next((t["estimate"] for t in fit.get("coefficients", []) if t["term"] == focus), None)
        before, after = map(primary, [out["unadjusted"], out["adjusted"]])
        if before is not None and after is not None and before*after < 0:
            limits.append(f"{focus}在同一样本上调整前后方向相反，须区分比较条件。")
    else:
        limits.append("只有一个解释变量，未调整与当前模型相同。")
    return out, effects

