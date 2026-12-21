"""Compare a recorded binary outcome at equal follow-up, with exact source membership."""

from fractions import Fraction

import pandas as pd

from data_kratos.analysis import _types
from data_kratos.analysis._table_args import column_ids, single_table
from data_kratos.contracts.errors import Invalid

FIELDS = {"entity": "两期内唯一的人员标识", "period": "记录所属期间", "days": "已观察天数",
          "outcome": "指定窗口内已观测到事件的 0/1 标记"}
PARAMS = {key: {"type": "string", "required": True, "description": label} for key, label in FIELDS.items()}
PARAMS.update(window={"type": "integer", "required": True, "description": "指标窗口天数，须与标记定义一致"},
              periods={"type": "array", "required": True, "description": "两期原值，按基期、对比期次序"},
              group={"type": "string", "description": "候选定位列。先查总体，仅满窗率变化时才查该列"},
              split_request={"type": "string", "description": "仅用户明确要求无条件分组时填拆分要求的原话"})


def _key(value):
    if value is None or (isinstance(value, str) and not value.strip()) or _types.scalar_kind(value) is None:
        return None
    return _types.scalar_key(value)


def validate(args, frames):
    name, frame = single_table(args, frames, set(PARAMS))
    column_ids([args.get(k) for k in FIELDS] + ([args["group"]] if "group" in args else []),
               frame.columns, ["args"])
    if type(args.get("window")) is not int or args["window"] < 1:
        raise Invalid("指定与事件标记定义一致的正整数天数", ["args", "window"])
    if "split_request" in args and ("group" not in args or not isinstance(args["split_request"], str)
                                    or not args["split_request"].strip()):
        raise Invalid("无条件拆分需要分组列和用户的原话", ["args", "split_request"])
    periods = args.get("periods")
    if (not isinstance(periods, list) or len(periods) != 2 or not all(_key(v) for v in periods)
            or _key(periods[0]) == _key(periods[1])):
        raise Invalid("按顺序指定两个不同的有效期间原值", ["args", "periods"])
    return {**args, "input": name}


def _measure(rows, window):
    mature = [r for r in rows if r[1] >= window]
    seen = sum(r[2] for r in rows)
    complete = sum(r[2] for r in mature)
    pending = [r[0] for r in rows if r[1] < window and not r[2]]
    n, m = len(rows), len(mature)
    data = {"observed": seen, "all": n, "mature_events": complete, "mature": m,
            "observed_rate": seen / n if n else None, "mature_rate": complete / m if m else None,
            "pending": len(pending), "min_events": seen, "max_events": seen + len(pending)}
    members = {"all": [r[0] for r in rows], "mature": [r[0] for r in mature],
               "events": [r[0] for r in rows if r[2]], "pending": pending}
    return data, members


def compare(args, frame):
    keys = [_key(v) for v in args["periods"]]
    columns = [_types.normalized_values(frame[args[k]]) for k in FIELDS]
    overall, ignored, unique = [[], []], [], set()
    for i, values in enumerate(zip(*columns, strict=True), 1):
        entity, period, days, outcome = values
        period = _key(period)
        if period not in keys:
            ignored.append(i)
            continue
        customer = _key(entity)
        if not customer or customer in unique:
            raise Invalid("两期须一人一行，先核对缺失或重复的实体标识", ["args", "entity"])
        unique.add(customer)
        days, outcome = _types.number(days), _types.number(outcome)
        if days is _types.INVALID or days < 0 or days != int(days):
            raise Invalid("观察天数须为非负整数，未知不能当作未满窗", ["args", "days"])
        if outcome is _types.INVALID or outcome not in (0, 1):
            raise Invalid("窗口内事件标记须为 0 或 1，未知不能当作 0", ["args", "outcome"])
        row = (i, int(days), int(outcome))
        index = keys.index(period)
        overall[index].append(row)
    if not all(overall):
        raise Invalid("至少一期没有匹配的记录，不能按零事件处理", ["args", "periods"])
    rows, members, reports = [], [], []
    def record(group, pair):
        identity = {"level": "group" if group else "overall", "group": group[1] if group else None}
        parts = []
        for period, subset in zip(args["periods"], pair, strict=True):
            data, positions = _measure(subset, args["window"])
            parts.append(data)
            rows.append({**identity, "period": period, **data})
            members.append(positions)
        a, b = parts
        observed = mature = None
        if a["all"] and b["all"]:
            observed = 100 * (Fraction(b["observed"], b["all"]) - Fraction(a["observed"], a["all"]))
        if a["mature"] and b["mature"]:
            mature = 100 * (Fraction(b["mature_events"], b["mature"]) - Fraction(a["mature_events"], a["mature"]))
        # Compare each cohort to its own unresolved outcomes, never to the overall count.
        ranges = {}
        if group and (a["pending"] or b["pending"]):
            ranges["event_bounds"] = [[s["min_events"], s["max_events"], s["all"]] for s in parts]
        reports.append({**identity, **ranges, "mature_counts": [[s["mature_events"], s["mature"]] for s in parts],
                        "observed_delta_pp": float(observed) if observed is not None else None,
                        "mature_delta_pp": float(mature) if mature is not None else None,
                        "delta_gap_pp": float(observed - mature) if mature is not None else None,
                        "event_change": b["mature_events"] - a["mature_events"] if mature is not None else None})
    record(None, overall)
    change = reports[0]["mature_delta_pp"]
    decision = "unknown" if change is None else "changed" if change else "stable"
    direction = ("unknown" if change is None else "down" if change < 0 else "up" if change > 0 else "stable")
    # The denominator after everyone reaches the window is the whole cohort.
    # Compare extrema with exact fractions, independently of today's mature rate.
    a, b = rows[:2]
    lo = Fraction(b["min_events"], b["all"]) - Fraction(a["max_events"], a["all"])
    hi = Fraction(b["max_events"], b["all"]) - Fraction(a["min_events"], a["all"])
    bounds = {"can_fall": lo < 0, "can_rise": hi > 0,
              "min_delta_pp": float(100 * lo), "max_delta_pp": float(100 * hi)}
    trace = [{"test": "equal_window", "outcome": decision}]
    groups = {}
    if "group" in args and (change or "split_request" in args):
        labels = _types.normalized_values(frame[args["group"]])
        for index, subset in enumerate(overall):
            for row in subset:
                group = _key(labels[row[0] - 1])
                if not group:
                    raise Invalid("分组键不完整，先核总体并列出分组缺口", ["args", "group"])
                groups.setdefault(group, [[], []])[index].append(row)
        for group, pair in groups.items():
            record(group, pair)
        trace.append({"test": "locate", "column": args["group"],
                      "trigger": "user" if "split_request" in args else "mature_change"})
    limits = ["按各期人员分别计数。分组可定位人数变化，不能把各组比例相加。"]
    if any(r["all"] != r["mature"] for r in (a, b)):
        limits.append("筛选同时改变了成员。仅凭这些记录无法分离观察时长与人员构成的影响。")
    if a["pending"] or b["pending"]:
        limits.append("在现有事件不撤回、满窗记录完整的前提下，未决者全部不发生与全部发生都符合记录。")
    if ignored:
        limits.append("期间缺失或不在指定两期的行未纳入。")
    stats = {"input_rows": len(frame), "excluded": len(ignored), "window": args["window"],
             "periods": args["periods"], "overall": rows[:2], "changes": reports[:12],
             "group_count": len(groups), "tests": trace, "final_bounds": bounds, "limits": limits,
             "mature_direction": direction}
    if a["pending"] or b["pending"]:
        stats["incomplete_windows"] = [
            {"total": r["all"] - r["mature"], "already_observed": r["observed"] - r["mature_events"],
             "unresolved": r["pending"]} for r in (a, b)]
    if not a["pending"] and b["pending"]:
        # Compare the two whole cohorts, never substitute a mature subset.
        threshold = (a["observed"] * b["all"] + a["all"] - 1) // a["all"]
        needed = max(0, threshold - b["observed"])
        stats["match_baseline"] = {"target_events": threshold, "additional_events": needed,
                                   "reachable": needed <= b["pending"]}
    table = pd.DataFrame(rows, dtype=object)
    return table, stats, {"members_by_output_row": members, "changes": reports, "excluded_input_rows": ignored}
