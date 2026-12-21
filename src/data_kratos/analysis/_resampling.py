"""Independent units and intact pairs. Ratio components always travel together."""
import math

import numpy as np
import pandas as pd
from scipy.stats import norm

from data_kratos.analysis import _comparisons, _types
from data_kratos.analysis._table_args import column_id, single_table
from data_kratos.contracts.errors import Invalid

ID = "estimate.bootstrap@1"
PARAMS = {
    "chart": _comparisons.AB_PARAMS["chart"],
    "input": {"type": "string"},
    "unit": {"type": "string", "required": True, "description": "独立单位或配对键列名"},
    "target": {"enum": ["ratio", "mean", "median", "median_difference"], "required": True,
               "description": "ratio并列合计之比和单位比率均值，median两中位数之差，median_difference配对差的中位数"},
    "design": {"enum": ["single", "independent", "paired"], "description": "单组默认single，比较时明确独立或配对"},
    "group": {"type": "string"}, "groups": _comparisons.BASE["groups"],
    "numerator": {"type": "string", "description": "ratio分子列，单位内合计"},
    "denominator": {"type": "string", "description": "ratio分母列，单位内合计"},
    "outcome": {"type": "string", "description": "均值或中位数的结局列"},
    "aggregation": _comparisons.AB_PARAMS["aggregation"],
    "seed": {"type": "integer", "description": "非负种子，默认0"},
    "repetitions": {"type": "integer", "description": "正整数，默认2000次"},
}
PARAMS["groups"] = {**PARAMS["groups"], "required": False}


def validate(args, frames):
    _, frame = single_table(args, frames, set(PARAMS))
    args = {"design": "single", "seed": 0, "repetitions": 2000, **args}
    for k in ("design", "target", "aggregation", "chart"):
        if (k in ("design", "target") or k in args) and args.get(k) not in PARAMS[k]["enum"]:
            raise Invalid(f"请选择 {PARAMS[k]['enum']}", ["args", k])
    for k, minimum in (("seed", 0), ("repetitions", 1)):
        if type(args[k]) is not int or args[k] < minimum:
            raise Invalid(f"需至少为{minimum}的整数", ["args", k])
    column_id(args.get("unit"), frame.columns, ["args", "unit"])
    if args["design"] != "single":
        column_id(args.get("group"), frame.columns, ["args", "group"])
        groups = args.get("groups")
        if (not isinstance(groups, list) or len(groups) != 2 or groups[0] == groups[1] or
                not all(_types.scalar_kind(g) and g != "" for g in groups)):
            raise Invalid("请明确组序", ["args", "groups"])
    elif "group" in args or "groups" in args:
        raise Invalid("分组比较请明确独立或配对", ["args", "design"])
    if args["target"] == "median_difference" and args["design"] != "paired":
        raise Invalid("配对差的中位数需要完整配对", ["args", "target"])
    fields = ("numerator", "denominator") if args["target"] == "ratio" else ("outcome",)
    for k in fields:
        col = column_id(args.get(k), frame.columns, ["args", k])
        _types.require_number_format(frame[col], ["args", k])
    return args


def _collect(a, frame):
    labels = a.get("groups", [None])
    units = [{} for _ in labels]
    ratio = a["target"] == "ratio"
    cols = [a["unit"], *([a["group"]] if len(labels) == 2 else []),
            *([a["numerator"], a["denominator"]] if ratio else [a["outcome"]])]
    excluded = dict(missing_unit=[], outside=[], invalid=[])
    for row, (uid, *values) in enumerate(frame[cols].itertuples(index=False, name=None), 1):
        if pd.isna(uid) or uid == "":
            excluded["missing_unit"].append(row)
            continue
        i = _comparisons._index(values.pop(0), labels) if len(labels) == 2 else 0
        if i is None:
            excluded["outside"].append(row)
            continue
        numbers = list(map(_comparisons._number, values))
        if None in numbers:
            excluded["invalid"].append(row)
            continue
        part = units[i].setdefault(_types.scalar_key(uid), dict(id=_types.preview_value(uid), rows=[], values=[]))
        part["rows"].append(row)
        part["values"].append(numbers)
    ambiguous = 0
    for group in units:
        for item in group.values():
            values = item.pop("values")
            item["value"] = ([math.fsum(x) for x in zip(*values)] if ratio else
                             _comparisons._reduce([x[0] for x in values], a.get("aggregation")))
            ambiguous += int(item["value"] is None)
    return units, excluded, ambiguous


def _ratio(x):
    n = len(x)
    num, den = x.sum(axis=0)
    good = x[:, 1] != 0
    share = float(num/den) if den else None
    influence = (x[:, 0]-share*x[:, 1])/(den/n) if den else None
    var = float(influence.var(ddof=1)/n) if den and n > 1 else None
    return dict(n=n, numerator=float(num), denominator=float(den), ratio=share, delta_variance=var,
                zero_denominator=int((~good).sum()), unit_ratio_n=int(good.sum()),
                unit_ratio_mean=float(np.mean(x[good, 0]/x[good, 1])) if good.any() else None), influence


def _statistic(target, arrays):
    if target == "median_difference":
        return np.median(arrays[1]-arrays[0], axis=1)
    values = []
    for arr in arrays:
        if target == "ratio":
            x, y = arr.sum(axis=1).T
            values.append(np.divide(x, y, out=np.full_like(x, np.nan), where=y != 0))
        elif target == "unit_ratio_mean":
            x, y = arr[:, :, 0], arr[:, :, 1]
            ratios = np.divide(x, y, out=np.zeros_like(x), where=y != 0)
            n = np.count_nonzero(y, axis=1)
            values.append(np.divide(ratios.sum(axis=1), n, out=np.full(len(n), np.nan), where=n > 0))
        else:
            values.append((np.mean if target == "mean" else np.median)(arr, axis=1))
    return values[0] if len(values) == 1 else values[1]-values[0]


def estimate(a, frame):
    units, excluded, ambiguous = _collect(a, frame)
    target = a["target"]
    ratio = target == "ratio"
    paired = a["design"] == "paired"
    common = [k for k in units[0] if len(units) == 2 and k in units[1]]
    effects = dict(members=[list(group.values()) for group in units], excluded=excluded)
    limits = []
    out = dict(input_rows=len(frame), unit=a["unit"], target=target, design=a["design"],
               groups=a.get("groups"), direction="后组减前组" if len(units) == 2 else "单组",
               aggregation="sum" if ratio else a.get("aggregation"), observed=list(map(len, units)),
               excluded={k: len(v) for k, v in excluded.items()}, limits=limits)
    if paired:
        out.update(complete_pairs=len(common), unmatched=[len(g)-len(common) for g in units])
    if ambiguous:
        limits.append(f"{ambiguous}个单位组内多笔，需明确归并规则。")
        return out, effects
    arrays = [np.array([g[k]["value"] for k in (common if paired else g)], dtype=float) for g in units]
    out["n"] = list(map(len, arrays))
    if not min(out["n"]):
        limits.append("有效单位或完整对不足。")
        return out, effects
    if common and not paired:
        limits.append(f"{len(common)}个ID重合，不能按独立样本推断。")
    targets = [target]
    if ratio:
        targets.append("unit_ratio_mean")
        components, influences = zip(*map(_ratio, arrays))
        out["components"] = list(components)
        if len(components) == 2:
            out["changes"] = {k: components[1][k]-components[0][k] for k in ("numerator", "denominator")}
        if any(g["zero_denominator"] for g in components):
            limits.append("合计之比保留零分母单位的分量，个人比率均值排除该单位。")
        if any(g["ratio"] is None for g in components):
            limits.append("有组总分母为零，合计之比不可估。")
    else:
        out["group_estimates"] = [float((np.mean if target == "mean" else np.median)(x)) for x in arrays]
    for key in targets:
        point = float(_statistic(key, [x[None] for x in arrays])[0])
        out[key] = dict(estimate=point if np.isfinite(point) else None, ci95=None)
    if min(out["n"]) < 2 or common and not paired:
        limits.append("缺少可用于重抽的独立单位或完整对。")
        return out, effects
    if ratio and out["ratio"]["estimate"] is not None:
        var = (float(np.var(influences[1]-influences[0], ddof=1)/len(common)) if paired else
               sum(g["delta_variance"] for g in components))
        d = out["ratio"]["estimate"]
        radius = float(norm.ppf(.975))*math.sqrt(var)
        out["ratio"].update(delta_variance=var, delta_ci95=[d-radius, d+radius] if var else None)
        if not var:
            limits.append("Delta方差为零，正态区间退化。")
    reps = a["repetitions"]
    out["bootstrap"] = dict(seed=a["seed"], repetitions=reps, algorithm="PCG64 percentile linear 95%",
                            resample="完整对" if paired else "组内独立单位")
    draws = {k: [] for k in targets}
    step = max(1, 100000//sum(out["n"]))
    rng = np.random.Generator(np.random.PCG64(a["seed"]))
    for begin in range(0, reps, step):
        samples = []
        for i, x in enumerate(arrays):
            if not paired or i == 0:
                idx = rng.integers(len(x), size=(min(step, reps-begin), len(x)))
            samples.append(x[idx])
        for key in targets:
            draws[key].extend(_statistic(key, samples))
    for key, values in draws.items():
        valid = np.asarray(values)[np.isfinite(values)]
        out[key].update(valid=len(valid), invalid=reps-len(valid))
        if len(valid) < reps:
            limits.append(f"{key}有{reps-len(valid)}次分母为零或统计量非有限。")
        if out[key]["estimate"] is None:
            continue
        if len(valid) < 2 or np.ptp(valid) == 0:
            limits.append(f"{key}重抽退化或有效重复不足，仅报告点值。")
        else:
            out[key]["ci95"] = np.quantile(valid, [.025, .975], method="linear").tolist()
    return out, effects

