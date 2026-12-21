"""Build method explanations from registered operands, never from the author's wording."""

from data_kratos.contracts.observations import paired_observation, percentage_formula


def row_gaps(result, columns, rows):
    """Read positions from row-preserving execution effects. Never infer a business key."""
    if result.name not in ("derived", "features"):
        return
    keys = result.table.attrs.get("row_basis", {}).get("group_by", [])
    indices = {k: columns.index(k) for k in keys}
    for rule in result.table.attrs["metric_basis"]["measures"]:
        name = rule["name"]
        if result.name == "derived":
            causes = result.effects["columns"][name]["unknown_input_rows"]
        elif rule["op"] == "if":
            effect = result.effects[name]
            causes = {"条件无法判定": effect["undecided_rows"],
                      "选中值尺度未明": effect.get("unscaled_rows", [])}
            for column, positions in effect.get("missing_by_column", {}).items():
                causes[f"选中的列 {column} 无可用输入"] = positions
        else:
            continue
        for reason, positions in causes.items():
            if not positions:
                continue
            sample = positions[:3]
            gap = {"column": name, "reason": reason, "count": len(positions), "rows_1based": sample}
            if keys:
                gap["groups"] = [{k: rows[i-1][j] for k, j in indices.items()} for i in sample]
            yield gap


def _periods(stats, title):
    for report in stats.get("metrics", [stats]):
        if report.get("status", "computed") != "computed":
            continue
        periods, terms = [], []
        for key in ("period_a", "period_b"):
            window = report[key]
            metric = window.get("metric", window)
            denominator = window.get("denominator")
            periods.append({"start": window["start"], "end": window["end"], "rows": window["rows"],
                            "valid": metric["valid"], "denominator_valid": denominator["valid"] if denominator else None})
            if denominator:
                scope = window["ratio_scope"]
                if window["value"] is None:
                    value = "未知（" + window["value_unknown"] + "）"
                elif scope == "columns":
                    value = f"{metric['sum']} / {denominator['sum']}（两列分别取有效行）"
                else:
                    value = f"{window['numerator_sum']} / {window['denominator_sum']}"
                    value += f"（共同有效 {window['paired_rows']}/{window['rows']} 行）"
            else:
                value = str(metric["sum"]) if metric["sum"] is not None else "未知"
                if metric["sum"] is not None and metric["valid"] < window["rows"]:
                    value += "（已知小计）"
            terms.append(value)
        unit = report.get("metric_unit") or report.get("unit")
        if report["period_a"].get("denominator"):
            other = report.get("denominator_unit")
            unit = f"{unit or '?'} / {other or '?'}" if unit or other else None
        formula = report["formula"]
        yield {"label": report.get("name", title), "unit": unit, "periods": periods,
               "formula": (f"{formula['value']}，A = {terms[0]}，B = {terms[1]}。"
                           f"差值 = {formula['difference']}，相对变化 = {formula['relative_change']}（基期为零时未知）")}


def calculations(result):
    s = result.stats
    yield from s.get("calculations", [])
    if result.name == "grouped" and (basis := result.table.attrs.get("metric_basis", {})).get("pair_scope"):
        for spec in basis["measures"]:
            if spec["op"] == "PEARSON":
                yield {"label": "配对范围与计算", "formula": paired_observation(basis, spec)}
    if result.name == "period_comparison":
        yield from _periods(s, result.title)
    elif result.name == "converted":
        for col in s["columns"]:
            if col["target_type"] == "percentage_to_float" and col["converted"]:
                yield {"label": col["column"], "formula": percentage_formula(col),
                       "unit": "比例小数", "coverage": [col["converted"], s["input_rows"]]}
            if "sum_divisor" in col and "numeric" in col:
                numeric = col["numeric"]
                total = numeric.get("scaled_sum")
                expr = f"SUM({col['column']}) / {col['sum_divisor']}"
                expr += f" = {total}" if total is not None else "（未知）"
                if total is not None and numeric["valid"] < s["input_rows"]:
                    expr += "（仅已知小计）"
                yield {"label": "合计换算，明细未换算", "formula": expr,
                       "coverage": [numeric["valid"], s["input_rows"]]}
    elif result.name == "followup":
        for data in s["overall"]:
            mature = f"{data['mature_events']} / {data['mature']}" if data["mature"] else "无满窗样本，未知"
            extra = ""
            if data is s["overall"][1] and (target := s.get("match_baseline")):
                a = s["overall"][0]
                extra = (f"。若事件不撤回且满窗记录完整，达到基期全体比例至少需 "
                         f"ceil({a['observed']} × {data['all']} / {a['all']}) = {target['target_events']} 人，"
                         f"另需 {target['additional_events']} 人" + ("" if target["reachable"] else "，超过未决人数"))
            yield {"label": f"{data['period']} · {s['window']} 天窗口",
                   "formula": f"截至观察时 {data['observed']} / {data['all']}，满窗 {mature}，"
                              f"未决 {data['pending']} 人，最终事件人数可能为 {data['min_events']} 至 {data['max_events']}{extra}"}
        change = s["changes"][0]
        if change["delta_gap_pp"] is not None:
            a, b = s["overall"]
            yield {"label": "两种变化的差额（百分点）",
                   "formula": f"100 × [({b['observed']}/{b['all']} − {a['observed']}/{a['all']})"
                              f" − ({b['mature_events']}/{b['mature']} − {a['mature_events']}/{a['mature']})]"
                              f" ≈ {change['delta_gap_pp']}，已观察变化减满窗变化，不能据此判断主因"}
    elif result.name == "layout":
        yield {"label": "明细范围", "formula": f"{s['input_rows']} 行 − {sum(i > 0 for i in s['header_rows'])} 行表头"
               f" − {s['excluded_rows']} 行显式排除 = {s['output_rows']} 行"}
    elif result.name == "records":
        yield {"label": "整行重复", "formula": f"{s['input_rows']} 行 − 首条外重复 {s['exact_duplicates']} 行"
               f" = 预计保留 {s['distinct_rows']} 行，未删除"}
        if c := s.get("coverage"):
            yield {"label": "事件日覆盖", "formula": f"{c['calendar_days']} 天 − {c['missing_days']} 天空档 = {c['observed_days']} 天有记录"}
            if c.get("followup") and c["followup"]["available_rows"]:
                f = c["followup"]
                yield {"label": "可观察天数上限", "formula": f"{c['cutoff']} − {c['event_column']}，"
                       f"最短 {f['min_days']} 天，最长 {f['max_days']} 天",
                       "coverage": [f["available_rows"], s["input_rows"]]}
    elif result.name == "bounds":
        rules = [f"{s['column']} {op} {s[key]}" for key, op in (("lower", "<"), ("upper", ">")) if s[key] is not None]
        yield {"label": "越界条件", "formula": " 或 ".join(rules) + f"，命中 {s['matched']} 行，操作 {s['action']}"}
        for key, name in (("before", "处理前"), ("after", "处理后")):
            stage = "input" if key == "before" else "output"
            value = s[key + "_sum"]
            yield {"label": name + "已知小计", "unit": s.get("unit"),
                   "formula": f"SUM({s['column']}) = {value if value is not None else '未知'}",
                   "coverage": [s[stage + "_valid"], s[stage + "_rows"]]}
    elif result.name == "grouped" and "share" in s:
        share = s["share"]
        scope = "、".join(share["within"]) or "全表"
        yield {"label": "分区占比与名次", "formula": f"{share['measure']} / 截取前{scope}内该列合计，降序并列同名次，后续跳号"}
    elif result.name in ("derived", "features"):
        for col in s["formulas"]:
            yield {"label": col["name"], "formula": col["formula"], "unit": col["unit"],
                   "coverage": [col["valid"], s["input_rows"]]}
    elif result.name == "ordered_columns":
        sample = "各列独立有效行" if s["membership"] == "independent" else "各列共同有效行"
        zeros = "排除零值" if s["zeros"] == "exclude" else "保留零值"
        for i, col in enumerate(s["columns"]):
            formula = f"{col['formula']}（{sample}，{zeros}）。入选零值 {col['included_zeros']} 行"
            if col.get("previous_column"):
                formula += f"，{col['previous_column']} → {col['column']}"
                if "change_pp" in col:
                    formula += (f" 百分点变化 = {s['adjacent'][i - 1]['change_pp_formula']} = {col['change_pp']} 个百分点"
                                f"，相邻差（比例小数）= 百分点变化数值 ÷ 100 = {col['difference']}")
                elif col["difference"] is None:
                    formula += " 相邻差未知"
                else:
                    formula += " 相邻差 = 本列均值 − 上列均值"
                if col["drop"] is not None:
                    formula += f"，降幅 = −相邻差 = {col['drop']}"
                    if col["drop_rank"] is not None:
                        formula += f"（第 {col['drop_rank']} 名）"
            yield {"label": col["column"], "formula": formula, "unit": col["unit"],
                   "coverage": [col["valid_rows"], s["input_rows"]]}
    elif result.name == "sequence":
        entity, time = s["entity_column"], s["time_column"]
        yield {"label": "实体计数", "formula": (f"按非空 {entity} 分组，记录数 ≥ 2 的有 {s['repeated_entities']} 个，"
                                               f"恰好 2 条的有 {s['exactly_two_entities']} 个")}
        for key, label, rule in (("repeat", "重复实体的全部记录", "组内记录数 ≥ 2"),
                                 ("after_first", "首笔后记录", "序号 > 1"), ("second", "第二笔", "序号 = 2")):
            rows = s[key + "_rows"]
            formula = f"按 {entity} 分组，{rule}，共 {rows} 条"
            if key != "repeat":
                formula += f"（按 {time} 升序，仅顺序可判定的组）"
            yield {"label": label, "formula": formula}
            if "amount_column" in s:
                amount = s[key + "_amount"]
                total = amount["known_sum"]
                expr = f"SUM({s['amount_column']})"
                expr += f" = {total}" if total is not None else "（未知）"
                if total is not None and amount["unknown_rows"]:
                    expr += "（仅已知小计）"
                yield {"label": label + "的金额", "formula": expr, "unit": s.get("amount_unit"),
                       "coverage": [amount["valid_rows"], rows]}
