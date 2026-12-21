"""Short, selectable observations from an individual registered result."""

from __future__ import annotations


def observation_inputs(ref, meta, parents):
    """Context for review only. Neither lineage for authorization nor proof of an operation."""
    if meta.get("data_ref"):
        return [meta["data_ref"]]
    if meta.get("numerator") and meta.get("denominator"):
        return [meta["numerator"]["ref"], meta["denominator"]["ref"]]
    reads = meta.get("execution_basis", {}).get("read_before_emit")
    if reads is None:
        return None
    # Python binds every supplied table for permissions. A result may also
    # explicitly use earlier outputs of this execution, including ratio terms.
    prefix = ref.rsplit(":", 1)[0] + ":"
    local = (p for p in parents if p.startswith(prefix))
    return list(dict.fromkeys([*reads, *local]))


def comparison_scope(basis):
    """Describe the two different weightings actually computed on one whole table."""
    if basis.get("group_by") != [] or not basis.get("source"):
        return ""
    ratios, means = [], []
    for m in basis.get("measures", ()):
        if m.get("op") == "RATIO_OF_SUMS" and m.get("denominator"):
            ratios.append(f"{m['column']} / {m['denominator']}")
        elif m.get("op") == "MEAN":
            means.append(m["column"])
    return "，".join(text for text in (
        "合计之比 " + "、".join(ratios) if ratios else "",
        "有效行等权均值 " + "、".join(means) if means else "") if text)


def percentage_formula(report):
    known = report.get("known_scale_rows", 0)
    parts = []
    if known:
        action = "比例小数直接沿用" if report["input_scale"] == 1 else "已登记百分数除以 100"
        parts.append(f"{action}（{known} 行）")
    if report["converted"] > known:
        parts.append("带 % 的原值去掉百分号后除以 100（仅成功转换的行）")
    return "，".join(parts)


def _number(value):
    return str(value).removesuffix(".0") if isinstance(value, float) else str(value)


def source_total_text(stats):
    """Show the registered subtotal or grand total, never reconstruct it from displayed subtotals."""
    if "total_count" in stats:
        count, amount = stats["total_count"], stats["total_amount"]
    elif "valid_amounts" in stats:
        count, amount = stats["rows"], stats["amount"]
    else:
        return ""
    label = (stats.get("definition") or "金额") + "列合计"
    value = "未知"
    if amount is not None:
        if stats.get("valid_amounts", count) != count:
            label += "（已知小计）"
        value = f"{_number(amount)} {stats['currency']}"
    grain = f"（{stats['grain']}）" if stats.get("grain") else ""
    return f"{label} {value} · 记录数 {count}{grain}"


def _label(value):
    text = str(value)
    return f"`{text}`" if '`' not in text else f"`` {text} ``"


def _extreme(metric, operation):
    key, value = metric[operation]
    ties = metric[f"{operation}_ties"]
    return f"{_number(value)}（{_label(key)}）" if ties == 1 else f"{_number(value)}（{ties} 项并列）"


def paired_observation(basis, spec):
    """Whole-input correlation only. A calendar row is a bucket, not an event."""
    scope = basis["pair_scope"]
    calc = basis["calculations"][spec["name"]]
    grain = {"day": "日", "week": "周", "month": "月", "quarter": "季", "year": "年"}.get(scope["grain"])
    unit = "按输入行，同一行两列组成一对，合并全部有效对计算"
    if grain:
        unit = f"按{grain}汇总表，同一{grain}窗口的两个汇总值组成一对"
    elif scope["grain"] == "group":
        unit = "按分组行（" + "、".join(scope["group_by"]) + "），同一组的两个值组成一对，各有效组等权"
    calendar = scope.get("calendar", {})
    coverage = scope.get("coverage", {})
    if "last_days" in calendar:
        unit += f"，各期只取末 {calendar['last_days']} 天"
    if calendar.get("coverage") == "complete":
        unit += "，仅保留窗口内每天有记录的组"
    elif coverage.get("partial_returned"):
        unit += "，上游含日期不全的组"
    if coverage.get("empty_buckets"):
        unit += f"，上游含 {coverage['empty_buckets']} 个无记录桶"
    if scope.get("subset"):
        unit += "，只取筛选后保留的行"
    if coverage.get("rank_omitted"):
        unit += "，上游已截取"
    dates = calc.get("pair_dates", {})
    if span := dates.get("range"):
        label = "窗口起日" if calendar else scope["date_column"]
        unit += f"，有效对中 {label} 有 {dates['distinct']} 个不同日期（{span[0]} 至 {span[1]}）"
    if dates.get("undated"):
        unit += f"，另有 {dates['undated']} 对无有效日期"
    labels = {}
    for item in scope.get("definitions", ()):
        if "formula" in item:
            labels[item["name"]] = item["formula"]
            continue
        args = ", ".join(str(item[k]) for k in ("column", "denominator", "other", "value") if k in item)
        labels[item["name"]] = f"{item['op']}({args})" + (f" / {item['divisor']}" if "divisor" in item else "")
    operands = ", ".join(labels.get(spec[k], spec[k]) for k in ("column", "other"))
    value = _number(calc["value"]) if calc["value"] is not None else f"不可计算（{calc['reason']}）"
    note = ""
    if calc.get("exact_linear") is True:
        note = ("两对不同的点总能确定一条直线，不能据此判断关系稳定。" if calc["valid"] == 2 else
                "按登记数值逐对核实，所有有效点都在同一条直线上。")
        if line := calc.get("observed_line"):
            note += (f"按操作数顺序记为 x、y，观测点均满足 y = ({line['slope']}) × x + ({line['intercept']})。"
                     "只描述这些点。")
    elif calc.get("exact_linear") is False:
        note = "数值近似完全相关，按登记数值核实并非严格共线。"
    counts = scope.get("constant_valid_counts", {})
    if calc["value"] is not None and all(spec[k] in counts for k in ("column", "other")):
        x, y = (counts[spec[k]] for k in ("column", "other"))
        note += (f"两列每组有效数分别固定为 {x}、{y}。同一批有效记录上，求和与均值互换"
                 "仅按正常数缩放，不改变 Pearson 相关。")
    return (f"{unit}。PEARSON({operands}) = {value}，输入 {basis['input_rows']} 行，"
            f"有效 {calc['valid']} 对，缺失 {calc['missing']} 对，其他排除 {calc['excluded']} 对。{note}")


def _repeat_facts(stats):
    repeated = stats["repeated_entities"]
    facts = {"repeat": f"按 {_label(stats['entity'])} 去重，共 {stats['entities']} 个非空标识，"
                       f"其中 {repeated} 个出现至少两次，共涉及 {stats['rows_of_repeated_entities']} 条记录"}
    if "category" in stats and stats["entities"]:
        crossed = stats["observed_multi_category_entities"]
        facts["crossAll"] = (f"按全部非空 {_label(stats['entity'])} 去重，已观察到跨 {_label(stats['category'])} "
                             f"的占 {crossed}/{stats['entities']}（{crossed / stats['entities']:.1%}），"
                             f"另有 {stats['unknown_membership']} 个重复标识类别信息不足。")
    if not repeated or "category" not in stats:
        return facts
    crossed = stats["observed_multi_category_entities"]
    facts["cross"] = (f"在 {repeated} 个重复出现的 {_label(stats['entity'])} 中，"
                      f"{crossed} 个观测到多种 {_label(stats['category'])}（{crossed}/{repeated}，{crossed / repeated:.1%}）")
    if stats["unknown_membership"]:
        facts["cross"] += f"，另有 {stats['unknown_membership']} 个类别信息不足"
    paths = stats.get("repeat_paths")
    if paths and not stats["ambiguous_order_entities"] and not stats["omitted_path_groups"]:
        details = [" → ".join(map(_label, item["path"])) + f"（{item['entities']}）" for item in paths]
        facts["paths"] = (f"按 {_label(stats['time'])} 排序，{repeated} 个重复出现的 {_label(stats['entity'])} "
                          f"的 {_label(stats['category'])} 路径为" + "、".join(details))
    return facts


def model_observations(stats):
    """Present existing scores beside their populations, without changing registered facts."""
    if isinstance(stats, dict) and {"design", "outcome", "unit_key", "groups", "n", "p_two_sided"} <= stats.keys():
        shown = {k: stats[k] for k in ("groups", "basis", "unit_key", "outcome", "target", "design", "stopping",
                                       "assignment_basis", "followup", "window", "srm", "stratum", "n", "events",
                                       "rates", "test", "p_two_sided") if k in stats}
        notes = []
        if "srm" in stats:
            notes.append("srm 的 n 是分流人数，first_probability 是第一组计划概率，p 只检验分流。")
        if "stratum" in stats:
            notes.append("各层 shares 以各组已知分层总数为分母，非层内分流概率。")
        if "rates" in stats:
            notes.append("结局率按组用 events 除以有效 n。")
        if stats.get("stopping", "unknown") == "unknown":
            notes.append("停止规则未知，常规推断仅作固定样本条件对照。")
        else:
            notes.append("stopping 是计算采用的假设，实际停试依据须另核，不能据此推定触发阈值。")
        if notes:
            shown["reading"] = "".join(notes)
        return {**shown, **{k: v for k, v in stats.items() if k not in shown}}
    if not isinstance(stats, dict) or not {"prediction", "baseline", "split_options", "excluded_by_role"} <= stats.keys():
        return stats
    options = stats["split_options"]
    scope = {"train": stats["train"], "holdout": stats["holdout"], "excluded_by_role": stats["excluded_by_role"],
             "unlabelled": stats.get("unlabelled"), "split_options": options}
    notes = [f"训练 {stats['train']} 条。留出 {stats['holdout']} 条，模型及简单基准按有真值的留出记录评分。"
             "留出无可用真值计入 unlabelled，不参与评分。"]
    if options.get("mature"):
        notes.append("immature 是训练切点未成熟，留出真值以观察日为准。" if stats.get("split") in ("time", "future_new")
                     else "按观察日核标签成熟。")
    if stats.get("split") == "future_new":
        notes.append("returning 是切点后回访老客。")
    if not options.get("available"):
        notes.append("未逐行核特征到达时间，late=0 不证明没有迟到。")
    if any(stats.get("unknown", {}).values()):
        notes.append("未见类别均按参照编码。样本或切分改变后的误差差异不能量出类别净影响或证明主因。")
    shown = {k: stats[k] for k in ("version", "task", "target", "split", "positive", "classes") if k in stats}
    shown.update(scope, reading="".join(notes))
    for key in ("prediction", "baseline"):
        score = stats[key]
        if not score.get("classes") or "positive" not in stats or len(stats["classes"]) != 2:
            continue
        def role(label):
            if label not in stats["classes"]:
                return "训练未见"
            return "正类" if label == stats["positive"] else "负类"
        shown[key] = {**score, "classes": [dict(row, role=role(row["label"])) for row in score["classes"]]}
    return {**shown, **{k: v for k, v in stats.items() if k not in shown}}


def _holdout_table(stats):
    if not {"prediction", "baseline", "task", "holdout", "split_options"} <= stats.keys():
        return ""
    scores = stats["prediction"], stats["baseline"]
    n = scores[0].get("n")
    if not n or scores[1].get("n") != n:
        return ""
    keys = ("accuracy", "macro_f1") if stats["task"] == "classification" else ("mae", "rmse", "r2")
    def cell(v):
        return _number(v) if type(v) in (int, float) else "—"
    rows = [f"| {k} | {cell(scores[0].get(k))} | {cell(scores[1].get(k))} |" for k in keys]
    return "\n".join([f"同一留出集（可评分 {n} 条）", "", "| 指标 | 本模型 | 简单基准 |", "| --- | --- | --- |", *rows])


def inline_facts(meta, observations):
    stats = meta.get("stats") or {}
    facts = {}
    if "distinct_rows" in stats and "exact_duplicates" in stats:
        facts["distinct"] = (f"共 {stats['input_rows']} 行，整行完全相同的有 {stats['exact_groups']} 组，"
                             f"每组首条外共 {stats['exact_duplicates']} 行，预计保留 {stats['distinct_rows']} 行，原表未修改。")
    if stats.get("tests") and stats["tests"][0].get("test") == "equal_window":
        a, b = stats["overall"]
        change = stats["changes"][0]
        facts["observed"] = (f"全体人员中，截至观察时已记录事件的比例从 {a['observed']}/{a['all']} 变为 "
                             f"{b['observed']}/{b['all']}，变化 {_number(change['observed_delta_pp'])} 个百分点。")
        if change["mature_delta_pp"] is not None:
            facts["mature"] = (f"只比较各期已观察满 {stats['window']} 天的人员，发生比例从 "
                               f"{a['mature_events']}/{a['mature']} 变为 {b['mature_events']}/{b['mature']}，"
                               f"变化 {_number(change['mature_delta_pp'])} 个百分点。")
        else:
            facts["mature"] = "至少一期没有满窗样本，无法比较满窗率。"
        if any(r["mature"] != r["all"] for r in (a, b)):
            facts["membership"] = (
                f"满窗筛选保留了基期 {a['mature']}/{a['all']} 人、对比期 {b['mature']}/{b['all']} 人。"
                "两期人员不重复，筛选又改变了比较成员。该比较能描述满窗子集的差异，"
                "无法判定差异是否仅由观察时长造成，也无法量出它的贡献。")
        facts["bounds"] = "若现有事件不撤回、满窗记录完整，" + "，".join(
            (f"{label}未决 {r['pending']} 人，最终可能有 {r['min_events']} 至 {r['max_events']} 人发生"
             f"（{r['min_events']}/{r['all']} 至 {r['max_events']}/{r['all']}）"
             if r["pending"] else f"{label}无未决，已发生 {r['observed']} 人")
            for label, r in zip(("基期", "对比期"), (a, b))) + "。"
        if a["pending"] or b["pending"]:
            if windows := stats.get("incomplete_windows"):
                states = [f"{label}未满窗 {row['total']} 人，其中已发生 {row['already_observed']} 人、未决 {row['unresolved']} 人"
                          for label, row in zip(("基期", "对比期"), windows) if row["total"]]
                facts["pending"] = "。".join(states) + "。未决者计入已观察比例的分母和最终范围，不进当前满窗分母。"
            facts["bounds"] += "未决者后续全部不发生或全部发生都与当前记录相容。"
            bounds = stats.get("final_bounds", {})
            if "min_delta_pp" in bounds and "max_delta_pp" in bounds:
                facts["bounds"] += (f"保持当前满窗记录不变，全体最终比例之差（对比期减基期）的范围为 "
                                    f"{_number(bounds['min_delta_pp'])} 至 {_number(bounds['max_delta_pp'])} 个百分点。")
            if bounds.get("can_rise") and bounds.get("can_fall"):
                facts["bounds"] += "两期全部人员的最终比例相比，升降均有可能。"
        if target := stats.get("match_baseline"):
            n = target["additional_events"]
            outcome = ("已达到" if not n else f"还需 {n} 人发生" if target["reachable"]
                       else f"还差 {n} 人，超过未决人数，无法达到")
            comparison = ""
            if target["reachable"]:
                # Equality may be impossible for integer counts. Do not turn a
                # lower bound on events into an assertion of exact equality.
                equal = target["target_events"] * a["all"] == a["observed"] * b["all"]
                if b["observed"] > target["target_events"] or (not n and not equal):
                    comparison = "现有比例已超过基期。"
                elif not equal:
                    comparison = "人数取整后，达到门槛即超过基期，不能恰好相等。"
                elif b["pending"] > n:
                    comparison = f"恰好新增 {n} 人时持平，新增更多时超过。"
                else:
                    comparison = "最多只能持平。"
            facts["threshold"] = (f"若事件不撤回且满窗记录完整，对比期全体 {b['all']} 人要达到基期全体 "
                                  f"{a['observed']}/{a['all']}，至少需 {target['target_events']} 人发生。"
                                  f"已有 {b['observed']} 人发生，未决 {b['pending']} 人，{outcome}。{comparison}这是条件推算，不预测结局。")
        for i, group in enumerate(stats["changes"][1:], 1):
            if group["mature_delta_pp"] is not None:
                left, right = group["mature_counts"]
                facts[f"group{i}"] = (f"{_label(group['group'])} 满窗比例从 {left[0]}/{left[1]} 变为 "
                                      f"{right[0]}/{right[1]}，事件人数变化 {_number(group['event_change'])} 人。")
                if ranges := group.get("event_bounds"):
                    sides = [f"{label} {lo} 至 {hi} 人（共 {total} 人）" for label, (lo, hi, total)
                             in zip(("基期", "对比期"), ranges)]
                    facts[f"group{i}"] += ("若事件不撤回、满窗记录完整，该组最终可能发生人数为"
                                           + "、".join(sides) + "。新增为零也可能，不能确定未满窗造成的变化。")
    period_metrics = stats.get("metrics") if isinstance(stats.get("metrics"), list) else [stats]
    for index, metric in enumerate(period_metrics, 1):
        check = metric.get("product_reconciliation") if isinstance(metric, dict) else None
        if not check:
            continue
        unit = metric.get("metric_unit") or ""
        a, b = check["period_a"], check["period_b"]
        change = check["net_amount_change"]
        change_text = "分子合计净变化未知" if change is None else f"分子合计净变化 {change}{unit}"
        facts[f"product{index}"] = (
            f"基期 {a['scale']} × ({a['unit_value_numerator']} / {a['unit_value_denominator']})"
            f" = {a['amount']}{unit}，对比期 {b['scale']} × "
            f"({b['unit_value_numerator']} / {b['unit_value_denominator']}) = {b['amount']}{unit}"
            f"，{change_text}。")
        if threshold := check.get("break_even"):
            conclusion = "不足以抵消规模下降" if check["offset"] == "insufficient" else "至少抵消了规模下降"
            value = threshold.get("value")
            display = f" ≈ {value:.6f}" if value is not None and 1e-5 <= abs(value) < 1e10 else ""
            facts[f"product{index}"] += (
                f"按对比期规模，持平所需单位值为 {threshold['numerator']}/{threshold['denominator']}{display}，"
                f"实际为 {b['unit_value_numerator']}/{b['unit_value_denominator']}，{conclusion}。")
    if "same_members_within_run" in stats and "adjacent" in stats:
        population = "含零" if stats["zeros"] == "include" else "排零"
        counts = "，".join(f"{_label(col['column'])} 有效 {col['valid_rows']} 行"
                           f"（其中零值 {col['included_zeros']} 行）" for col in stats["columns"])
        members = "相同" if stats["same_members_within_run"] else "不同"
        facts["members"] = f"{population}口径，{counts}。本口径内各列有效成员{members}。"
        for i, change in enumerate(stats["adjacent"], 1):
            if "common_rows" in change:
                facts[f"members{i}"] = (
                    f"{population}口径，{_label(change['from'])} → {_label(change['to'])} "
                    f"共同入选 {change['common_rows']} 行，仅前列 {change['left_only']} 行，"
                    f"仅后列 {change['right_only']} 行。")
            if "change_pp" in change:
                facts[f"change{i}"] = (f"{population}口径，{_label(change['from'])} → {_label(change['to'])} "
                                       f"均值变化 {_number(change['change_pp'])} 个百分点。")
            if change["drop_rank"] is None:
                continue
            if "change_pp" in change:
                facts[f"drop{i}"] = (f"{population}口径，{_label(change['from'])} → {_label(change['to'])} "
                                     f"均值下降 {_number(-change['change_pp'])} 个百分点，相邻降幅第 {change['drop_rank']} 名。")
                continue
            left, right = stats["columns"][i - 1:i + 1]
            facts[f"drop{i}"] = (f"{population}口径，{_label(change['from'])} → {_label(change['to'])} "
                                 f"均值从 {_number(left['value'])} 降至 {_number(right['value'])}，"
                                 f"降幅 {_number(change['drop'])}，相邻降幅第 {change['drop_rank']} 名。")
    if "entity_column" in stats and "exactly_two_entities" in stats:
        facts["entities"] = (f"按 {_label(stats['entity_column'])} 统计，至少两条记录的实体 "
                             f"{stats['repeated_entities']} 个，恰两条的 {stats['exactly_two_entities']} 个。")
        for key, label in (("repeat", "重复实体的全部记录"), ("after_first", "可确定顺序的首笔后记录"),
                           ("second", "可确定顺序的第二笔")):
            text = f"{label}共 {stats[key + '_rows']} 条"
            total = stats.get(key + "_amount")
            if total and total["known_sum"] is not None:
                text += f"，{_label(stats['amount_column'])} 有效 {total['valid_rows']} 条，合计 {total['known_sum']}{stats.get('amount_unit') or ''}"
                if total["unknown_rows"]:
                    text += "（仅已知小计）"
            facts[key] = text + "。"
    basis = meta.get("metric_basis") or {}
    for i, spec in enumerate(basis.get("measures", []), 1):
        if spec.get("op") == "PEARSON" and basis.get("pair_scope"):
            facts[f"calc{i}"] = paired_observation(basis, spec)
            calc = basis["calculations"][spec["name"]]
            if signed := calc.get("centered_products"):
                x, y = signed["means"]
                facts[f"centered{i}"] = (
                    f"同一批 {calc['valid']} 个有效对中，{_label(spec['column'])} 的均值为 {x}，"
                    f"{_label(spec['other'])} 的均值为 {y}。两列分别减去各自均值后，"
                    f"乘积为正的有 {signed['positive']} 对，为负的有 {signed['negative']} 对，"
                    f"为零的有 {signed['zero']} 对。离均差乘积之和为 {signed['sum']}。")
            continue
        if undefined := basis.get("undefined_measures", {}).get(spec["name"]):
            facts[f"undefined{i}"] = undefined
            continue
        calculation = basis.get("calculations", {}).get(spec["name"], {})
        if calculation.get("ratio_scope") == "columns" and "numerator_valid" in calculation:
            a, b = calculation["numerator_sum"], calculation["denominator_sum"]
            value = calculation.get("value")
            expr = (f"{_number(a)} / {_number(b)} = {_number(value)}" if value is not None else "未知")
            facts[f"calc{i}"] = (f"{spec['name']} 按列分别合计，{_label(spec['column'])} 有效 "
                                  f"{calculation['numerator_valid']} 行，{_label(spec['denominator'])} 有效 "
                                  f"{calculation['denominator_valid']} 行，共同有效 {calculation['paired_rows']} 行，{expr}")
            continue
        if calculation.get("ratio_scope") == "full" and calculation.get("paired_rows", 0) < calculation["rows_total"]:
            known = calculation["known_ratio"]
            text = (f"{spec['name']} 的全范围比率未知（共同有效 {calculation['paired_rows']}/{calculation['rows_total']} 行）")
            if (total := calculation["full_denominator_sum"]) is not None and calculation["denominator_sum"] is not None:
                text += f"，已知部分的分母覆盖 {_number(calculation['denominator_sum'])}/{_number(total)}"
            if known is not None:
                text += (f"，共同有效部分为 {_number(calculation['numerator_sum'])} / "
                         f"{_number(calculation['denominator_sum'])} = {_number(known)}")
            facts[f"calc{i}"] = text
            continue
        if calculation.get("value") is None:
            continue
        args = ", ".join(str(spec[k]) for k in ("column", "denominator", "other", "value") if k in spec)
        scale = f" / {spec['divisor']}" if "divisor" in spec else ""
        unit = (meta.get("column_units") or {}).get(spec["name"], "")
        facts[f"calc{i}"] = (f"{spec['op']}({args}){scale} = {_number(calculation['value'])}{unit}"
                             f"（有效 {calculation['valid']} 行，共 {basis['input_rows']} 行）")
        if calculation.get("value_scope") == "known_subtotal":
            facts[f"calc{i}"] += "，仅为已知小计，全范围金额未知"
    if isinstance(stats.get("columns"), list):
        for i, report in enumerate(stats["columns"], 1):
            numeric = report.get("numeric", {}) if isinstance(report, dict) else {}
            if numeric.get("scaled_sum") is not None:
                facts[f"scaled{i}"] = (f"{_label(report['column'])} 有效 {numeric['valid']} 行，"
                                       f"合计 {_number(numeric['sum'])}，除以 {report['sum_divisor']} 后为 "
                                       f"{_number(numeric['scaled_sum'])}，该除数不作用于明细")
                if report.get("original_missing") or report.get("failed"):
                    facts[f"scaled{i}"] += "，仅为已知小计，全范围金额未知"
            if not isinstance(report, dict) or not {"column", "converted", "original_missing", "failed", "new_missing"} <= report.keys():
                continue
            method = (percentage_formula(report) if report.get("target_type") == "percentage_to_float"
                      and report["converted"] else "")
            if method or report["original_missing"] or report["failed"]:
                counts = (f"原缺失 {report['original_missing']} 行，转换成功 {report['converted']} 行，"
                          f"失败 {report['failed']} 行，其中新增缺失 {report['new_missing']} 行")
                facts[f"conversion{i}"] = f"{_label(report['column'])} " + (f"{method}，" if method else "") + counts
    if {"first", "last", "empty_buckets", "output_rows"} <= stats.keys():
        facts["coverage"] = (f"按实际日期 {_label(stats['first'])} 至 {_label(stats['last'])} 划分 "
                             f"{stats['output_rows']} 个日历桶，其中 {stats['empty_buckets']} 个无输入行。"
                             "有记录不证明采集完整，无记录不证明业务量为零")
    if "repeated_entities" in stats and "entity" in stats:
        facts.update(_repeat_facts(stats))
    for i, gap in enumerate(observations.get("gaps", ()), 1):
        positions = []
        for j, row in enumerate(gap["rows_1based"]):
            group = ""
            if gap.get("groups"):
                pairs = "，".join(f"{_label(k)}={_label(v)}" for k, v in gap["groups"][j].items())
                group = f"（{pairs}）"
            positions.append(f"第 {row} 行{group}")
        where = "例如" if len(positions) < gap["count"] else "分别为" if len(positions) > 1 else "位于"
        facts[f"gap{i}"] = (f"结果表中 {_label(gap['column'])} 有 {gap['count']} 行未计算"
                            f"（{gap['reason']}），{where}{'、'.join(positions)}。")
    columns = observations.get("columns") or stats.get("columns")
    if isinstance(columns, dict):
        for index, (column, metric) in enumerate(columns.items(), 1):
            if not isinstance(metric, dict):
                continue
            label = _label(column)
            scope = f"表内 {label} "
            if metric.get("missing") and "valid" in metric:
                scope += f"有 {metric['valid']} 个有效值、{metric['missing']} 个缺失值，仅比较有效记录，"
            if "min_ties" in metric:
                facts[f"range{index}"] = (f"{scope}最低为 {_extreme(metric, 'min')}，"
                                          f"最高为 {_extreme(metric, 'max')}")
            if "first" in metric and "last" in metric:
                start, first = metric["first"]
                end, last = metric["last"]
                if first is not None and last is not None:
                    pairs = metric.get("comparable")
                    detail = (f"可比相邻记录共 {pairs} 对，其中" if pairs is not None else "相邻记录中")
                    ties = f"、持平 {metric['equal']} 次" if metric.get("equal") else ""
                    facts[f"trend{index}"] = (f"{scope}从 {_label(start)} 的 {_number(first)} 到 {_label(end)} 的 {_number(last)}，"
                                              f"{detail}上升 {metric['rises']} 次、下降 {metric['falls']} 次{ties}")
            if metric.get("observed_pairs"):
                from decimal import Decimal
                pairs = metric["observed_pairs"]
                values = [f"{a}→{b} 差 {_number(Decimal(str(y)) - Decimal(str(x)))}"
                          for a, x, b, y, days in pairs if days == 1]
                missing = "、".join(map(_label, metric["missing_values"]))
                facts[f"daily{index}"] = (f"{label} 在 {missing} 有记录但值缺失，不能当作零。"
                                          + ("可比相邻日为" + "，".join(values) if values else "没有可比相邻日")
                                          + "。不跨缺值日计算日变化。")
            if "observed_nonzero" in metric:
                full, subset = metric["all_observed"], metric["observed_nonzero"]
                facts[f"zeros{index}"] = (f"{label} 有 {full['n']} 个数值，其中 {metric['zeros']} 个为零，"
                                          f"含零等权均值为 {_number(full['mean'])}，{subset['n']} 个非零值的均值为 {_number(subset['mean'])}")
                dates = metric.get("zero_rows_sample", [])
                if "calendar" in observations and len(dates) == metric["zeros"]:
                    facts[f"zeros{index}"] += "，零值日期为" + "、".join(map(_label, dates))
            elif metric.get("zeros") and metric.get("valid") and metric.get("mean") is not None:
                # Older distributions only recorded the mean of all valid rows.
                facts[f"zeros{index}"] = (f"{label} 有 {metric['valid']} 个数值，其中 {metric['zeros']} 个为零，"
                                          f"含零等权均值为 {_number(metric['mean'])}")
    safe = {key: text for key, text in facts.items() if len(text) <= 400
            and not any(char in text for char in '\r\n[]|<>') and '``' not in text}
    if table := _holdout_table(stats):
        safe["metrics"] = table
    return safe
