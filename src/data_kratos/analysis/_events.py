"""Prefix membership and first-observed cohorts with explicit row identities."""
from collections import defaultdict
from statistics import mean

import pandas as pd

from data_kratos.analysis import _period_detail, _reshape, _types
from data_kratos.analysis._observations import identities, numbers
from data_kratos.analysis._table_args import SAVE_PARAMS, column_ids, save_options, single_table
from data_kratos.contracts.errors import Invalid

FUNNEL = "analyze.funnel@1"
COHORT = "analyze.cohort@1"
BASE = {"input": {"type": "string", "required": True}, **SAVE_PARAMS}
COHORT_PARAMS = {
    **BASE, "entity": {"type": "string", "required": True}, "time": {"type": "string", "required": True},
    "event": {"type": "string", "description": "仅登记，不筛选事件值。如需限制先筛选。"},
}
FUNNEL_MODES = ("逐人事件 events 必填 entity、event、steps，可加 time 和 window_hours。"
                "汇总次数 counts 必填 event（步骤名列）和 count（次数列），可给 steps，不填 entity。"
                "累计率 rates 只填 rates 列名数组。三种均可加 group。")
FUNNEL_PARAMS = {
    **BASE, "mode": {"enum": ["auto", "events", "counts", "rates"], "description": FUNNEL_MODES},
    "steps": {"type": "array", "description": "实际步骤名称数组，仅计数可省略推断。率模式改给 rates"},
    "group": {"type": "string", "description": "可选分组列，总体始终独立计算"},
    "entity": {"type": "string", "description": "事件模式用户列"},
    "event": {"type": "string", "description": "事件或计数模式的步骤名称列"},
    "time": {"type": "string", "description": "有序事件时间列，无时间时只核集合"},
    "window_hours": {"type": "number", "description": "相邻步骤最大小时差，正数"},
    "count": {"type": "string", "description": "非负整数计数列"},
    "rates": {"type": "array", "description": "按漏斗次序列出0至1的累计率列"},
}


def validate_cohort(args, frames):
    name, frame = single_table(args, frames, COHORT_PARAMS.keys())
    column_ids([args.get("entity"), args.get("time")] + ([args["event"]] if "event" in args else []),
               frame, ["args"])
    return {**args, "input": name, **save_options(args)}


def _month(i):
    return f"{i//12:04d}-{i%12+1:02d}"


def cohort(args, frame, adopted):
    stamps = _period_detail._timestamps(frame[args["time"]], None)
    users = identities(frame, args["entity"])
    events, excluded = defaultdict(lambda: defaultdict(list)), defaultdict(list)
    for i, (user, t) in enumerate(zip(users, stamps), 1):
        if user[0] is None:
            excluded["missing_entity"].append(i)
        if t is None:
            excluded["invalid_time"].append(i)
        if user[0] is not None and t is not None:
            events[user][t.year*12+t.month-1].append(i)
    if not events:
        raise Invalid("没有身份及时间同时有效的记录", ["args"])
    first = min(min(m) for m in events.values())
    last = max(max(m) for m in events.values())
    members, active = defaultdict(list), defaultdict(list)
    for user, months in events.items():
        start = min(months)
        members[start].append(_types.preview_value(user[1]))
        for month, positions in months.items():
            active[start, month].append(dict(entity=_types.preview_value(user[1]), input_rows=positions))
    columns = ["cohort", "age", "month", "base", "active", "rate", "mature"]
    _reshape._limit(len(members)*(last-first+1), len(columns))
    rows, cells = [], []
    for start in sorted(members):
        base = len(members[start])
        for age in range(last-first+1):
            month = start+age
            observed = month <= last
            present = active.get((start, month), [])
            count = len(present) if observed else None
            rows.append([_month(start), age, _month(month), base, count, count/base if observed else None, observed])
            cells.append(present if observed else None)
    scope = (f"按 {args['entity']} 首次观测月分群，截至 {_month(last)}，按 {args['time']} 逐月去重。"
             "已到达无观测记0，未来月龄未知。首次观测不证明首次发生，末月不保证采集完整。")
    if "event" in args:
        scope += f"未按 {args['event']} 的取值筛选。"
    omitted = len({i for items in excluded.values() for i in items})
    stats = dict(input_rows=len(frame), output_rows=len(rows), valid=len(frame)-omitted, excluded=omitted,
                 reasons={k: len(v) for k, v in excluded.items()}, last_month=_month(last), limits=[scope],
                 calculations=[dict(label="月龄与活跃率", formula="月龄 = 观测月 − 首次观测月，活跃率 = 当月组内去重实体数 / 首月去重实体数",
                                    coverage=[len(frame)-omitted, len(frame)])])
    return pd.DataFrame(rows, columns=columns, dtype=object), stats, {
        "source": adopted["ref"], "excluded": dict(excluded), "cells": cells,
        "members": {_month(k): v for k, v in members.items()}}


def validate_funnel(args, frames):
    name, frame = single_table(args, frames, FUNNEL_PARAMS.keys())
    mode = args.get("mode", "auto")
    if mode == "auto":
        mode = "rates" if "rates" in args else "counts" if "count" in args else "events"
    fields = set(args) - BASE.keys() - {"mode", "group"}
    if mode == "rates" and fields == {"rates"}:
        cols = column_ids(args["rates"], frame, ["args", "rates"])
        steps = cols
    elif mode == "counts" and fields in ({"event", "count"}, {"event", "count", "steps"}):
        cols = [args["event"], args["count"]]
        steps = args.get("steps", [])
    elif mode == "events" and {"entity", "event", "steps"} <= fields <= {"entity", "event", "steps", "time", "window_hours"}:
        cols = [args.get("entity"), args.get("event")]
        if "time" in args:
            cols.append(args["time"])
        if "window_hours" in args and ("time" not in args or not _types.finite_number(args["window_hours"])
                                      or args["window_hours"] <= 0):
            raise Invalid("相邻窗口须有时间列和正小时数", ["args", "window_hours"])
        steps = args.get("steps")
    else:
        raise Invalid(f"当前 {mode} 参数 {sorted(fields)} 不匹配。{FUNNEL_MODES}", ["args"])
    column_ids(cols + ([args["group"]] if "group" in args else []), frame, ["args"])
    if mode != "counts" or "steps" in args:
        if not (isinstance(steps, list) and len(steps) >= 2 and all(isinstance(s, str) and s.strip() for s in steps)
                and len(set(steps)) == len(steps)):
            raise Invalid("请提供至少两个不同步骤", ["args", "steps"])
    return {**args, "input": name, "mode": mode, "selection": args.get("mode", "auto"), **save_options(args)}


def _paths(positions, steps, events, users, times, window):
    by_user = defaultdict(lambda: defaultdict(list))
    for i in positions:
        if users[i][0] is not None:
            by_user[users[i]][events[i]].append(i)
    chosen = [[] for _ in steps]
    for history in by_user.values():
        previous = None
        for j, step in enumerate(steps):
            matches = history.get(step, [])
            if times is not None:
                matches = [i for i in matches if previous is None or times[i] > previous]
            if not matches:
                break
            i = min(matches, key=times.__getitem__) if times is not None else matches[0]
            if times is not None:
                if previous is not None and window and (times[i]-previous).total_seconds()/3600 > window:
                    break
                previous = times[i]
            chosen[j].append(i+1)
    return chosen


def _ratio(a, b):
    return _period_detail._finite(a/b) if a is not None and b else None


def _reported(frame, col):
    return numbers(frame, col, invalid_message="计数或累计率存在非数值或非有限值")


def funnel(args, frame, adopted):
    mode = args["mode"]
    steps = args.get("steps", args.get("rates"))
    inferred = steps is None
    times = None
    if mode != "rates":
        events = _types.normalized_values(frame[args["event"]])
        if any(s is not None and not isinstance(s, str) for s in events):
            raise Invalid("步骤名称须为文本", ["args", "event"])
    if mode == "events":
        users = identities(frame, args["entity"])
        scope = "按用户逐步核集合包含，未验证先后。"
        if "time" in args:
            times = _period_detail._timestamps(frame[args["time"]], None)
            if any(t is None and events[i] in steps and users[i][0] for i, t in enumerate(times)):
                raise Invalid("所选事件时间缺失或无法解析，不能验证顺序", ["args", "time"])
            scope = "每人逐步取最早严格晚于上一步的事件，同刻不能证明先后。"
            if "window_hours" in args:
                scope += f"相邻上限 {args['window_hours']} 小时，含边界。"
    elif mode == "counts":
        counts = _reported(frame, args["count"])
        if any(v is not None and (v < 0 or int(v) != v) for v in counts):
            raise Invalid("计数须为非负整数", ["args", "count"])
        totals = defaultdict(int)
        unknown = set()
        for s, v in zip(events, counts):
            if s is not None:
                if v is None:
                    unknown.add(s)
                totals[s] += v or 0
        if inferred:
            steps = sorted(totals, key=lambda step: -1 if step in unknown else totals[step], reverse=True)
            if len(steps) < 2:
                raise Invalid("可推断步骤少于两个", ["args", "steps"])
        scope = ("按完整来源计数降序推断步骤。" if inferred else "") + "逐步加总计数，不证明用户去重或事件顺序。"
    else:
        rates = {s: _reported(frame, s) for s in steps}
        for row in zip(*rates.values()):
            known = [x for x in row if x is not None]
            if any(not 0 <= x <= 1 for x in known) or known != sorted(known, reverse=True):
                raise Invalid("累计率须在0到1之间且逐步不增", ["args", "rates"])
        scope = "累计率逐列按有效行等权平均，样本可能不同。比值不代表用户人数或真实转化率。"
    groups = defaultdict(list)
    if "group" in args:
        for i, key in enumerate(identities(frame, args["group"])):
            groups[key].append(i)
        scope += "总体从全来源独立计算，不累加各组。"
    columns = ["scope", "group", "step", "count", "mean_rate", "valid", "previous", "step_ratio", "from_first"]
    _reshape._limit((len(groups)+1)*len(steps), len(columns))
    rows, receipts = [], []
    for key, positions in [(None, list(range(len(frame)))), *groups.items()]:
        members = defaultdict(list)
        if mode == "events":
            paths = _paths(positions, steps, events, users, times, args.get("window_hours"))
            members.update(zip(steps, paths))
            observed = {events[i] for i in positions if users[i][0] is not None}
        elif mode == "counts":
            for i in positions:
                members[events[i]].append(i+1)
        base = previous = None
        available = True
        for j, s in enumerate(steps):
            if mode == "rates":
                members[s] = [i+1 for i in positions if rates[s][i] is not None]
                value = mean(rates[s][i-1] for i in members[s]) if members[s] else None
            elif mode == "counts":
                values = [counts[i-1] for i in members[s]]
                value = sum(values) if values and None not in values else None
            else:
                available = available and s in observed
                value = len(members[s]) if available else None
            if j == 0:
                base = value
            rows.append(["overall" if key is None else "group", _types.preview_value(key[1]) if key else None,
                         s, value if mode != "rates" else None, value if mode == "rates" else None,
                         len(members[s]) if mode != "counts" else sum(x is not None for x in values),
                         previous, _ratio(value, previous), _ratio(value, base)])
            receipts.append(dict(input_rows=members[s], source_rows=len(positions)))
            previous = value
    scope += "缺步骤或分母为零时比率未知。"
    stats = dict(input_rows=len(frame), output_rows=len(rows), mode=mode, steps=steps, inferred_order=inferred,
                 limits=[scope], calculations=[dict(label="各步与总体转化", formula="相邻比 = 本步 / 上一步，从首步起 = 本步 / 第一步。" + scope)])
    if mode == "events":
        stats["missing_entities"] = sum(k[0] is None for k in users)
    return pd.DataFrame(rows, columns=columns, dtype=object), stats, {"source": adopted["ref"], "steps": receipts}
