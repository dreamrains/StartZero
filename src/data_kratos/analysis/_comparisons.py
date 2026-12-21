"""Two ordered groups and two-period differences. Row positions are one-based."""
from __future__ import annotations

import math
from collections import Counter
from statistics import mean, variance

import pandas as pd
from scipy import stats

from data_kratos.analysis import _types
from data_kratos.analysis._binary import binary
from data_kratos.analysis._table_args import column_id, single_table
from data_kratos.contracts.errors import Invalid

AB = "compare.two_groups@1"
DID = "compare.did@1"
BASE = {
    "input": {"type": "string"},
    "group": {"type": "string", "required": True, "description": "组别列，串组时填实际接触列"},
    "groups": {"type": "array", "required": True, "description": "两个原值，按[基准,比较]，差为后者减前者"},
    "outcome": {"type": "string", "required": True, "description": "结局列名"},
}
AB_PARAMS = {
    **BASE,
    "chart": {"enum": ["interval"], "description": "效应及可估区间。分布比较画秩双列相关，未估区间只画点。交接图种 chart_kind=scatter"},
    "table": {"type": "boolean", "description": "交付两组效应与检验表，默认仅摘要"},
    "unit": {"type": "string", "required": True, "description": "独立单位ID或前后一一配对键列"},
    "design": {"enum": ["paired", "independent", "unknown"], "required": True,
               "description": "依据设计选择，不能从ID重叠推定配对。未知只描述"},
    "assignment": {"type": "string", "description": "独立实验的原分配列，每人唯一。未接触、仅接触另一版或两版均接触仍按原组"},
    "planned_share": {"type": "number", "description": "独立随机分流第一组的计划概率，按唯一分配核二项SRM；固定配额不填"},
    "quota": {"type": "array", "description": "两组固定配额，按组顺序核人数，不作随机分流检验"},
    "stratum": {"type": "string", "description": "分层分配列。各层独立且计划概率相同时给 planned_share，同时核总体及各层分流"},
    "baseline_category": {"type": "string", "description": "分配前类别列，逐单位核构成"},
    "stopping": {"enum": ["fixed", "repeated", "unknown"], "description": "事先固定截止 fixed，据反复看数决定停止 repeated。仅知每天查看不能推出停试规则，用 unknown"},
    "assignment_basis": {"type": "string", "description": "用户或材料已明确的分配机制及出处，按原说明登记，组名和比例不能证明随机"},
    "experiment": {"enum": ["ab", "aa", "cluster"], "description": "A/B、A/A诊断或未校正整群分配"},
    "baseline": {"type": "string", "description": "分流前的数值基线列，按单位去重核标准化差异"},
    "followup": {"type": "string", "description": "已观察时长列，配合window核满窗"},
    "window": {"type": "number", "description": "结局需达到的时长，与followup同单位"},
    "aggregation": {"enum": ["sum", "mean", "unique"],
                    "description": "单位内多笔按约定求和或均值。每人一期一个状态（可重复记录同一结局）用unique，默认要求单行"},
    "target": {"enum": ["mean", "distribution", "category", "rate"], "description": "均值、秩分布、类别构成或二元事件率"},
    "event": {"description": "rate 必填，事件原值如1。其余非空状态算非事件。"},
    "test": {"enum": ["auto", "t", "welch", "pooled_t", "mannwhitney", "chi2", "z", "fisher", "mcnemar"],
             "description": "auto 均值用配对t或独立Welch，共同方差有据才用pooled_t。独立率用z或稀疏时Fisher，配对率用精确McNemar。列联卡方填chi2。mannwhitney 报第二组的U，平局各计一半"},
}
DID_PARAMS = {
    **BASE,
    "chart": {"enum": ["trend"], "description": "前后趋势图，交接图种 chart_kind=line"},
    "period": {"type": "string", "required": True, "description": "时期列"},
    "periods": {"type": "array", "required": True, "description": "两个原值[前,后]，groups按[对照,处理]"},
    "unit": {"type": "string", "required": True, "description": "每行代表的观察单位说明，如门店"},
}


def validate(args, frames, *, did=False):
    params = DID_PARAMS if did else AB_PARAMS
    _, frame = single_table(args, frames, set(params))
    for key, spec in params.items():
        if key not in args and not spec.get("required"):
            continue
        value = args.get(key)
        path = ["args", key]
        if key in ("period", "group", "assignment", "outcome", "baseline", "followup",
                   "stratum", "baseline_category") or key == "unit" and not did:
            column_id(value, frame.columns, path)
        elif key in ("groups", "periods"):
            if (not isinstance(value, list) or len(value) != 2 or
                    not all(_types.scalar_kind(x) and x != "" for x in value) or value[0] == value[1]):
                raise Invalid("请按业务顺序给两个不同的非空原值", path)
        elif key == "table" and not isinstance(value, bool):
            raise Invalid("请指定是否交表", path)
        elif "enum" in spec and value not in spec["enum"]:
            raise Invalid(f"{key} 可选 {spec['enum']}", path)
        elif key in ("unit", "assignment_basis") and (not isinstance(value, str) or not value.strip()):
            raise Invalid("请提供非空说明", path)
    if did:
        if args["group"] == args["period"]:
            raise Invalid("时期和组别应分别绑定", ["args", "period"])
        return args
    if "assignment" in args and args["design"] != "independent":
        raise Invalid("按原分配归组仅用于独立实验", ["args", "assignment"])
    if "quota" in args:
        q = args["quota"]
        if (not isinstance(q, list) or len(q) != 2 or not all(type(x) is int and x >= 0 for x in q)
                or "planned_share" in args):
            raise Invalid("固定配额给两个非负整数，不同时套随机分流概率", ["args", "quota"])
    if "planned_share" in args and (args["design"] != "independent" or
            not _types.finite_number(args["planned_share"]) or not 0 < args["planned_share"] < 1):
        raise Invalid("独立随机分配的计划概率须在0和1之间", ["args", "planned_share"])
    if "followup" in args or "window" in args:
        if "followup" not in args or not _types.finite_number(args.get("window")) or args["window"] <= 0:
            raise Invalid("请给观察时长列和正的结局窗口", ["args", "window"])
    for k in ("baseline", "followup"):
        if k in args:
            _types.require_number_format(frame[args[k]], ["args", k])
    test = args.get("test", "auto")
    default = "rate" if "event" in args or test in ("z", "fisher", "mcnemar") else "mean"
    target = args.get("target", {"mannwhitney": "distribution", "chi2": "category"}.get(test, default)
                      if "event" not in args else "rate")
    if target == "rate" and (not _types.scalar_kind(args.get("event")) or args["event"] == ""):
        raise Invalid("请明确事件原值", ["args", "event"])
    if target != "rate" and "event" in args:
        raise Invalid("事件原值用于率差，请核对目标", ["args", "target"])
    if target in ("category", "rate") and args.get("aggregation") in ("sum", "mean"):
        raise Invalid("类别需每单位单一状态，不能求和或均值", ["args", "aggregation"])
    return {**args, "test": test, "target": target}


def _number(value):
    result = _types.number(value)
    return None if result is _types.INVALID else result


def _index(value, order):
    if pd.isna(value):
        return None
    for i, label in enumerate(order):
        if _types.scalar_key(value) == _types.scalar_key(label):
            return i
    return None


def did(args, frame):
    group, period, outcome = (args[k] for k in ("group", "period", "outcome"))
    _types.require_number_format(frame[outcome], ["args", "outcome"])
    cells = [[] for _ in range(4)]
    positions = [[] for _ in cells]
    excluded = {"outside": [], "invalid_outcome": []}
    for row, (g, t, y) in enumerate(frame[[group, period, outcome]].itertuples(index=False, name=None), 1):
        i, j = _index(g, args["groups"]), _index(t, args["periods"])
        if i is None or j is None:
            excluded["outside"].append(row)
        elif (value := _number(y)) is None:
            excluded["invalid_outcome"].append(row)
        else:
            cells[2*i+j].append(value)
            positions[2*i+j].append(row)
    details = [dict(group=args["groups"][k//2], period=args["periods"][k%2], n=len(values),
                    mean=mean(values) if values else None, variance=variance(values) if len(values) > 1 else None)
               for k, values in enumerate(cells)]
    changes = [details[i+1]["mean"] - details[i]["mean"] if cells[i] and cells[i+1] else None
               for i in (0, 2)]
    limits = ["两期无法验证平行趋势。独立四格正态近似未校正重复个体、聚类或序列相关，不能单凭此结果归因。"]
    estimate = se = interval = p = None
    if not all(cells):
        limits.append("四格有缺失，不能估计差中差。")
    else:
        estimate = changes[1] - changes[0]
        if min(map(len, cells)) < 2:
            limits.append("部分格不足两条，只有点估计。")
        else:
            se = math.sqrt(sum(c["variance"]/c["n"] for c in details))
            if se:
                radius = float(stats.norm.ppf(.975)) * se
                interval = [estimate-radius, estimate+radius]
                p = float(2 * stats.norm.sf(abs(estimate)/se))
            else:
                limits.append("标准误为零，区间和检验退化。")
    return (dict(input_rows=len(frame), outcome=outcome, observation_unit=args["unit"], cells=details,
                 excluded={k: len(v) for k, v in excluded.items()}, control_change=changes[0],
                 treated_change=changes[1], estimate=estimate, se=se, ci95=interval, p_two_sided=p,
                 formula="处理组后减前 − 对照组后减前", limits=limits),
            dict(cell_rows=positions, excluded=excluded))


def _reduce(values, operation):
    if not values:
        return None
    if operation == "sum":
        return sum(values)
    if operation == "mean":
        return mean(values)
    if len(values) == 1 or (operation == "unique" and len(set(values)) == 1):
        return values[0]
    return None


def _units(args, frame, categorical):
    keys = ["unit", "group", "outcome"]
    if "assignment" in args:
        keys.append("assignment")
    if not categorical:
        _types.require_number_format(frame[args["outcome"]], ["args", "outcome"])
    people = {}
    excluded = {"missing_unit": [], "outside": [], "invalid_outcome": []}
    if "followup" in args:
        excluded["incomplete_window"] = []
        followup = frame[args["followup"]].tolist()
    valid = 0
    order = args["groups"]
    # Check membership by unit before looking at observed exposure. A conflict
    # with a third arm must not disappear just because that row is out of scope.
    eligible = set()
    if "assignment" in args:
        for uid, arm in zip(frame[args["unit"]], frame[args["assignment"]]):
            if not pd.isna(uid) and (pd.isna(arm) or arm == "" or _index(arm, order) is not None):
                eligible.add(_types.scalar_key(uid))
    for row, (uid, g, y, *original) in enumerate(frame[[args[k] for k in keys]].itertuples(index=False, name=None), 1):
        if pd.isna(uid) or uid == "":
            excluded["missing_unit"].append(row)
            continue
        side = _index(g, order)
        in_population = _types.scalar_key(uid) in eligible if original else side is not None
        if not in_population:
            excluded["outside"].append(row)
            continue
        person = people.setdefault(_types.scalar_key(uid), dict(id=_types.preview_value(uid), rows=[],
                                   exposure_rows=[[], []], assignments=[], observations=[[], [], []]))
        person["rows"].append(row)
        if original:
            person["assignments"].append(_index(original[0], order))
        if side is not None:
            person["exposure_rows"][side].append(row)
        if "followup" in args:
            duration = _number(followup[row-1])
            if duration is None or duration < args["window"]:
                excluded["incomplete_window"].append(row)
                continue
        value = (None if pd.isna(y) or y == "" else y) if categorical else _number(y)
        if value is None:
            excluded["invalid_outcome"].append(row)
        else:
            valid += 1
            person["observations"][side if side is not None else 2].append(value)
    return list(people.values()), excluded, valid


def _composition(args, key, frame, people, by_assignment):
    raw = frame[args[key]].tolist()
    cells = {}
    unresolved = [0, 0]
    for person in people:
        side = person["assignment_index"] if by_assignment else int(bool(person["exposure_rows"][1]))
        values = [raw[i-1] for i in person["rows"] if not pd.isna(raw[i-1]) and raw[i-1] != ""]
        value = _reduce(values, "unique")
        if value is None:
            unresolved[side] += 1
        else:
            cells.setdefault(value, [0, 0])[side] += 1
    rows = []
    totals = [sum(v[i] for v in cells.values()) for i in (0, 1)]
    for value, sizes in cells.items():
        entry = dict(level=_types.preview_value(value), n=sizes,
                     shares=[s/t if t else None for s, t in zip(sizes, totals)])
        if key == "stratum" and "planned_share" in args and args.get("experiment") != "cluster":
            entry["srm_p"] = float(stats.binomtest(sizes[0], sum(sizes), args["planned_share"]).pvalue)
        rows.append(entry)
    return dict(column=args[key], rows=rows, missing_or_conflicting=unresolved)


def compare(args, frame):
    categorical = args["target"] in ("category", "rate")
    paired = args["design"] == "paired"
    people, excluded, valid = _units(args, frame, categorical)
    overlap = sum(all(p["exposure_rows"]) for p in people)
    exposed = [sum(bool(p["exposure_rows"][i]) for p in people) for i in (0, 1)]
    assigned = [0, 0]
    crossed = [0, 0]
    unresolved = ambiguous = 0
    operation = args.get("aggregation")
    limits = []
    for person in people:
        observations = person.pop("observations")
        original = set(person.pop("assignments"))
        side = next(iter(original)) if len(original) == 1 else None
        person["assignment_index"] = side
        if "assignment" in args:
            if side is None:
                unresolved += 1
            else:
                assigned[side] += 1
                crossed[side] += int(all(person["exposure_rows"]))
        person["observed"] = [_reduce(v, operation) for v in observations[:2]]
        person["ambiguous"] = any(v and x is None for v, x in zip(observations, person["observed"]))
        person["all_values"] = [v for group in observations for v in group]
    by_assignment = "assignment" in args and not unresolved
    for person in people:
        values = person.pop("all_values")
        repeated = person.pop("ambiguous")
        if by_assignment:
            v = _reduce(values, operation)
            ambiguous += int(bool(values) and v is None)
            person["values"] = [v if person["assignment_index"] == i else None for i in (0, 1)]
        else:
            person["values"] = person["observed"]
            # Repeated records need an explicit within-unit rule, including categorical states.
            ambiguous += int(repeated)
    observed = [[p for p in people if p["values"][i] is not None] for i in (0, 1)]
    complete = [p for p in people if None not in p["values"]]
    sample = [complete, complete] if paired else observed
    data = [[p["values"][i] for p in sample[i]] for i in (0, 1)]
    n = list(map(len, data))
    exposed_n = sum(exposed)-overlap
    result = dict(input_rows=len(frame), valid_records=valid, units=len(people), unit_key=args["unit"],
                  excluded={k: len(v) for k, v in excluded.items()}, groups=args["groups"], outcome=args["outcome"],
                  design=args["design"], aggregation=operation, target=args["target"], requested=args["test"],
                  exposed=exposed, overlap=overlap, exposed_union=exposed_n,
                  overlap_fraction=overlap/exposed_n if exposed_n else None,
                  observed=list(map(len, observed)), n=n, basis="原分配" if by_assignment else "实际分组",
                  test=None, p_two_sided=None, limits=limits)
    if "assignment" in args:
        result.update(assigned=assigned, unresolved_assignment=unresolved, crossed_by_assignment=crossed)
    if args["design"] == "independent" and not unresolved and (by_assignment or not overlap):
        allocation = assigned if by_assignment else exposed
        if "quota" in args:
            result.update(quota=args["quota"], deviations=[x-y for x, y in zip(allocation, args["quota"])])
        for key in ("stratum", "baseline_category"):
            if key in args:
                result[key] = _composition(args, key, frame, people, by_assignment)
        # 单一计划概率适用于全部独立分配单位。总体分流含结局缺失者，不能从分层 p 值合并。
        if "planned_share" in args and sum(allocation) and args.get("experiment") != "cluster":
            result["srm"] = dict(n=allocation, first_probability=args["planned_share"],
                                 p=float(stats.binomtest(allocation[0], sum(allocation), args["planned_share"]).pvalue))
        if "baseline" in args:
            raw = frame[args["baseline"]].tolist()
            samples = [[], []]
            for p in people:
                side = p["assignment_index"] if by_assignment else int(bool(p["exposure_rows"][1]))
                value = _reduce([x for i in p["rows"] if (x := _number(raw[i-1])) is not None], "unique")
                if value is not None:
                    samples[side].append(value)
            scale = math.sqrt(sum(map(variance, samples))/2) if min(map(len, samples)) >= 2 else None
            means = [mean(v) if v else None for v in samples]
            result["baseline"] = dict(n=list(map(len, samples)), means=means,
                                      standardized=(means[1]-means[0])/scale if scale else None)
    if paired:
        result.update(complete_pairs=len(complete), unmatched=[len(v)-len(complete) for v in observed])
    if ambiguous:
        limits.append(f"{ambiguous} 个单位存在重复或矛盾结局，需明确归并规则。")
    if unresolved or (overlap and not by_assignment and not paired):
        limits.append("原分配缺失或不唯一，仅描述实际接触，组间可能重叠，无法估计原分配效果。")
    if args["design"] == "unknown":
        limits.append("设计未知，不能依据重叠推定配对。")
    if not min(n):
        limits.append("缺少两组有效样本。")
    result.update({k: args[k] for k in ("experiment", "assignment_basis", "stopping", "window",
                                        "followup", "planned_share") if k in args})
    if args.get("experiment") == "cluster":
        limits.append("整群分配未做聚类校正，不能用明细行进行独立推断。")
    if args.get("stopping") == "repeated":
        limits.append("反复看数决定停止，不适用常规固定样本推断。查看频次不能说明触发停止的阈值。"
                      "假设模拟不能还原实际规则，须按各阈值分别核事件，区分每次查看与整场试验的概率。")
    if args["target"] == "rate":
        binary(result, data, paired, args["event"])
    elif categorical:
        _categories(result, data, paired)
    else:
        _continuous(result, data, paired)
    # A caveat on interpretation, not an exclusion from the conditional calculation.
    if args.get("stopping") == "unknown":
        limits.append("停止规则未知。固定样本检验仅作条件对照，查看频次不能证明如何停试。")
    if by_assignment:
        result["missing_outcomes"] = [a-b for a, b in zip(assigned, n)]
        result["no_exposure"] = sum(not any(p["exposure_rows"]) for p in people)
        result["other_group_only"] = [
            sum(p["assignment_index"] == i and not p["exposure_rows"][i] and bool(p["exposure_rows"][1-i])
                for p in people) for i in (0, 1)]
        if result["no_exposure"]:
            limits.append("未见两目标组接触记录的单位仍归原组，不能据此断定实际未接触。")
        limits.append("按原分配归组。结合原始分配依据、窗口与结局覆盖解释本次分配影响，不能推断实际使用效果。")
        if overlap:
            limits.append("串组人数和比例不能确定串组对差值的影响方向。")
    elif not paired:
        limits.append("组别本身不证明随机分配。")
    else:
        limits.append("差值仅覆盖完整配对。")
    if args.get("experiment") == "aa":
        limits.append("A/A用于分流与估计诊断，单次结果不能认证系统无偏。")
    if "stratum" in args:
        limits.append("分流按层核对，结局为未作分层调整的总体比较。")
    if "assignment_basis" in args:
        limits.append("分配依据为所引材料陈述，计算未验证随机过程。")
    if by_assignment and any(result["missing_outcomes"]):
        limits.append("存在未观察到的结局，未当作零或未转化。差异仅基于有效样本。")
    return result, dict(members=people, excluded=excluded)


def _categories(result, data, paired):
    labels = list(dict.fromkeys(x for group in data for x in group))
    counts = [[freq[x] for x in labels] for freq in map(Counter, data)]
    result.update(categories=labels, counts=counts,
                  proportions=[[x/len(group) for x in row] if group else None for group, row in zip(data, counts)])
    if len(data) == 2 and all(data):
        result["difference_pp"] = [(b-a)*100 for a, b in zip(*result["proportions"])]
    limits = result["limits"]
    if paired or result["requested"] not in ("auto", "chi2"):
        limits.append("独立卡方不适用于配对，类别不能沿用连续值检验。")
    elif len(labels) < 2:
        limits.append("有效类别不足两类。")
    elif not limits:
        test = stats.chi2_contingency(counts, correction=False)
        result.update(test="chi2", correction=False, statistic=float(test.statistic), df=test.dof,
                      expected=test.expected_freq.tolist(), p_two_sided=float(test.pvalue))
        if test.expected_freq.min() < 5:
            limits.append("存在期望频数小于5的格，卡方近似可能不可靠。")


def _continuous(result, data, paired):
    a, b = data
    means = [mean(v) if v else None for v in data]
    diff = means[1]-means[0] if a and b else None
    result.update(means=means, difference=diff, direction="第二组减第一组",
                  relative_change=diff/means[0] if diff is not None and means[0] else None,
                  statistic=None, ci95=None, se=None)
    limits = result["limits"]
    test = result["requested"]
    rank = result["target"] == "distribution"
    if rank:
        result.update(estimand="配对秩双列相关" if paired else "独立组秩双列相关",
                      rank_biserial=None, interval_reason="未估秩效应区间")
    allowed = ("auto", "mannwhitney") if rank else ("auto", "t", "welch", "pooled_t")
    if test not in allowed or paired and test not in ("auto", "t"):
        limits.append("指定检验与目标或配对设计不相容，未替换检验。")
    if limits:
        return
    differences = [y-x for x, y in zip(a, b)] if paired else []
    if paired and any(differences):
        signed = stats.wilcoxon(differences)
        result["signed_rank"] = dict(statistic=float(signed.statistic), p_two_sided=float(signed.pvalue))
    if rank:
        if paired:
            result.update(test="wilcoxon" if any(differences) else None, **result.get("signed_rank", {}))
            if any(differences):
                nonzero = [d for d in differences if d]
                ranks = stats.rankdata([abs(d) for d in nonzero])
                positive = float(sum(r for r, d in zip(ranks, nonzero) if d > 0))
                total = float(ranks.sum())
                result.update(positive_rank=positive, negative_rank=total-positive,
                              rank_biserial=2*positive/total-1, zero_differences=len(differences)-len(nonzero))
            else:
                limits.append("差值全零，无非零秩。")
        else:
            # Match SciPy auto, while retaining the actual p-value calculation.
            exact = min(len(a), len(b)) <= 8 and len(set(a).union(b)) == len(a)+len(b)
            method = "exact" if exact else "asymptotic"
            u = stats.mannwhitneyu(b, a, method=method, alternative="two-sided")
            result.update(test="mannwhitney", statistic_group=result["groups"][1],
                          p_method="精确" if exact else "正态近似（并列与连续性校正）",
                          statistic=float(u.statistic), p_two_sided=float(u.pvalue),
                          superiority=float(u.statistic)/(len(a)*len(b)),
                          rank_biserial=2*float(u.statistic)/(len(a)*len(b))-1)
        limits.append("秩效应正值表示第二组偏高，未估秩效应区间。difference 仅为描述性均值差，秩检验不检验均值或中位数差。")
        if not paired:
            limits.append("优势概率为第二组取值较大概率加平局概率的一半。")
        return
    result["test"] = "paired_t" if paired else "pooled_t" if test == "pooled_t" else "welch"
    if min(len(a), len(b)) < 2:
        limits.append("各组至少两人或至少两对才能估计方差。")
        return
    if paired:
        df = len(a)-1
        scale = math.sqrt(variance(differences))
        se = scale/math.sqrt(len(a))
    else:
        va, vb = variance(a), variance(b)
        na, nb = len(a), len(b)
        scale = math.sqrt(((na-1)*va+(nb-1)*vb)/(na+nb-2))
        x, y = va/na, vb/nb
        if test == "pooled_t":
            se, df = scale*math.sqrt(1/na+1/nb), na+nb-2
        else:
            se = math.sqrt(x+y)
            df = (x+y)**2/(x*x/(na-1)+y*y/(nb-1)) if se else None
    result.update(se=se, df=df)
    if not se:
        limits.append("差的标准误为零，t、区间和p值未知。")
        return
    radius = float(stats.t.ppf(.975, df))*se
    result.update(statistic=diff/se, ci95=[diff-radius, diff+radius],
                  p_two_sided=float(2*stats.t.sf(abs(diff/se), df)), standardized_difference=diff/scale)
    if not means[0]:
        limits.append("基准均值为零，相对差不可估。")
