"""Give the analyst next-step choices grounded in this call's registered outputs."""

from __future__ import annotations

from data_kratos.contracts.observations import comparison_scope


def investigation(packet):
    """Return a decision aid based on actual results, without initiating another call."""
    method = packet.get("method")
    results = packet.get("results", ())
    record = next((r for r in results if r.get("kind") == "summary" and r.get("stats")), {})
    summary = record.get("stats", {})
    if method == "compare.followup@1":
        test = summary["tests"][0]["outcome"]
        notes = []
        if summary.get("incomplete_windows"):
            a, b = summary["overall"]

            # Hold membership fixed across possible completions of the same record.
            def completion(field):
                return " → ".join(f"{row[field]}/{row['all']}" for row in (a, b))

            notes.append(
                f"按已发生事件不撤回、满窗记录完整的假设，固定两期全体成员。若未决者后续均未发生，最终仍为 {completion('min_events')}。"
                f"若均发生，则为 {completion('max_events')}。两种情形下当前的满窗记录完全相同。"
                "全体与子集的差值不代表观察时长的效应或上限。")
        if test == "changed" and not summary["group_count"]:
            notes.append("满窗率已变化。若需定位且有可比维度，用同一满窗条件补 group。缺少分组依据时只报总体。")
        if test == "unknown":
            notes.append("至少一期没有满窗样本，不能判定满窗升降。保留观察比例和界限，说明所缺观察期。")
        return "".join(notes) or None
    if method == "compare.columns@1" and any(c.get("same_members") is False for c in summary.get("adjacent", ())):
        return ("相邻列入选行有变化。按各段 members 事实核交集和权重。若问同一批，"
                "只选所问的列用 membership=common 重算。该段无交集时说明缺口，保留各列均值。")
    if method != "aggregate.groups@1":
        return None
    basis = next((r["metric_basis"] for r in results if r.get("kind") == "table" and r.get("metric_basis")), {})
    if basis.get("pair_scope"):
        return ("方向看离均差乘积之和，正负对数和原值大小不能给出强度。完全相关须严格共线，单调性不足以证明。"
                "全体有效对合并计算会同时反映组内和组间差异。换粒度后重新配对，未做分解不能判定哪部分主导。")
    return None


def _alignment(tables):
    """Only propose a join for full, matching groups. Never infer additivity from a key."""
    groups = [t.get("metric_basis", {}) for t in tables]
    keys = groups[0].get("group_by")
    if all(g.get("group_by") == [] for g in groups):
        scopes = [f"{t['product_ref']} {scope}" for t, g in zip(tables, groups)
                  if (scope := comparison_scope(g))]
        return "各表为各自范围的整表统计，不以行号连接。" + ("\n" + "\n".join(scopes) if scopes else "")
    if not keys or any(g.get("group_by") != keys for g in groups):
        return "未保留相同的非空分组键。若需对齐，回到各原表按真实共同键聚合，不得用行号或小计值作键。"
    if len({g["source"] for g in groups}) != len(groups):
        return "同一输入重复出现。不得当成多个独立来源相加。"
    window = groups[0].get("calendar")
    if any(g.get("calendar") != window for g in groups):
        return "各表日历窗口定义不同，先核所选周期与范围。"
    reference = None
    for t, g in zip(tables, groups):
        coverage = g.get("coverage", {})
        complete_windows = window and window.get("coverage") == "complete" and coverage.get("partial_returned") == 0
        if (coverage.get("rank_omitted") or (bool(window) and not complete_windows)
                or (not complete_windows and coverage.get("included_rows") != g["input_rows"])
                or not t["row_count"] or len(t["preview"]) != t["row_count"]):
            return "当前回包不足以验证全量键和成员，须先核清覆盖。不能把可见小计当作全部。"
        positions = [t["columns"].index(col) for col in keys]
        values = [tuple(row[i] for i in positions) for row in t["preview"]]
        if any(any(type(v) not in (int, float, str) or v == "" for v in row) for row in values):
            return "键有空值或类型未核实，不宜直接连接。"
        typed = {tuple((type(v), v) for v in row) for row in values}
        if len(typed) != len(values) or (reference is not None and typed != reference):
            return "各表键值不一或不唯一。先核缺组、单位、期间和粒度，不得只计交集。"
        reference = typed
    return None


def grouped(packet):
    tables = [r for r in packet["results"] if r["kind"] == "table"]
    if tables:
        packet["next_inputs"] = [{"name": t["input"], "ref": t["ref"]} for t in tables]
    if packet.get("failed"):
        packet["continuation"] = ("保留成功的逐源结果。核失败项的输入和错误，只有确定未执行的才修参重试。"
                                  "单源可用 aggregate.groups@1，args 给 input、group_by 和 aggregations。不可把部分代全部。")
        return
    if len(tables) < 2:
        return
    if problem := _alignment(tables):
        packet["continuation"] = problem
        return
    keys = tables[0]["metric_basis"]["group_by"]
    packet["continuation"] = ("所选范围内各表键值相同且唯一。只比较各表可直接引用。需对齐用下列调用，"
                              "再逐一接余表，需长表用 reshape.table@1 的 melt。只复用这些登记表，"
                              "不从原明细重算。键匹配不能证明口径一致或可相加。")
    packet["method_options"] = [{
        "call": {"mode": "method", "method": "join.tables@1",
                 "inputs": [{"name": name, "ref": t["ref"]} for name, t in zip(("L", "R"), tables[:2])],
                 "args": {"left": "L", "right": "R", "keys": keys, "how": "outer"}},
        "remaining": [t["ref"] for t in tables[2:]],
        "scope": "只对齐，不产生总额。后续依次用上一步新表，不得漏源或重复加。"}]


def joined(packet):
    table = next((r for r in packet["results"] if r["kind"] == "table"), None)
    stats = next((r.get("stats") for r in packet["results"] if r["kind"] == "summary"), None)
    if not table or not stats:
        return
    if any(stats[side][key] for side in ("left", "right")
           for key in ("unmatched_input_rows", "repeated_matches", "null_key_rows")):
        packet["continuation"] = "连接有未匹配、重复扩展或空键。核左右覆盖和实际粒度，不能直接作为一一对齐的全量合计。"
    else:
        packet["continuation"] = ("本次连接两侧一一匹配，只证明输入键的匹配，不能据此断言原始交易无重叠。"
                                  "按所求核全部来源并说明计行口径。若还需合计，"
                                  "用本次表的实际列，每层仅用输入列，多个指标可同层并行。"
                                  "中间列会留在最终表，按实际参与来源命名，部分和不能标为全体合计。")
        packet["next_input"] = {"name": "t", "ref": table["ref"]}
        packet["formula_example"] = {"method": "derive.columns@1", "args": {"input": "t", "formulas": [
            {"op": "sum", "left": "原列甲", "right": "原列乙", "name": "新列"}]}}
