"""Summarize the requested source versions without guessing additivity."""

from fractions import Fraction
import re

from data_kratos.analysis import _observations, _transform, _types
from data_kratos.contracts.errors import Invalid

ID = "total.sources@1"
MONTH = re.compile(r"[0-9]{4}-(0[1-9]|1[0-2])")
PARAMS = {
    "sources": {"type": "array", "required": True, "description": "列全所求原始来源版本，含缺源。inputs 可绑定原表或其直接 convert.types@1 金额转换表，保持币种、月份和业务键原样"},
    "fixed_subjects": {"type": "array", "description": "用户指定即使换版也沿用的 sources 子集，默认跟随当前版本。"},
    "amount_column": {"type": "string", "required": True, "description": "各来源的金额列"},
    "unit_column": {"type": "string", "required": True, "description": "各来源金额实际币种列"},
    "month_column": {"type": "string", "required": True, "description": "各来源的 YYYY-MM 期间列"},
    "global_key": {"type": "string", "description": "优先填已确认全局唯一标识本次业务记录的同名列，即使用户声明互斥也要核查。局部编号、行号或猜测的键不填。"},
    "disjoint": {"type": "string", "description": "记录互斥。选 global_key 时交程序核查。否则用户已明示 yes、已告知重叠 no、待用户裁定 ask、无法确认 unknown。"},
    "additive": {"type": "string", "description": "按定义对独立记录可求和或用户明确可加 yes，明确不可加 no，待用户裁定 ask，无法确认 unknown。"},
    "additive_measure": {"type": "string", "description": "逐字取各源同一金额列 description.columns 中的完整 meaning，勿缩写。未明确时只交小计。"},
    "rounding": {"type": "object", "description": "仅在用户明确指定时填 {places, rule, stage}。"
                 "rule 为 half_up 或 half_even；stage 为 per_source 或 grand_total。省略时按原精度汇总。"},
}
COLUMNS = ("amount_column", "unit_column", "month_column")


def validate(args, _):
    # Old combined flags cannot establish either premise.
    args = {key: value for key, value in args.items() if key != "confirmed_additive"}
    unknown = [key for key in args if key not in PARAMS]
    if unknown:
        raise Invalid(f"{ID} 不支持参数 {', '.join(unknown)}，请按当前方法签名传参", ["args", unknown[0]])
    refs = args.get("sources")
    if (not isinstance(refs, list) or not 2 <= len(refs) <= 16
            or not all(isinstance(ref, str) and re.fullmatch(r"source:.+:v[1-9][0-9]*", ref) for ref in refs)
            or len(set(refs)) != len(refs)):
        raise Invalid("sources 须为 2—16 个不同的确切原始来源版本", ["args", "sources"])
    fixed = args.get("fixed_subjects", [])
    if not isinstance(fixed, list) or any(ref not in refs for ref in fixed) or len(set(fixed)) != len(fixed):
        raise Invalid("fixed_subjects 须为 sources 中不重复的精确引用", ["args", "fixed_subjects"])
    columns = [args.get(key) for key in COLUMNS]
    if not all(isinstance(col, str) and col.strip() for col in columns) or len(set(columns)) != len(columns):
        raise Invalid("须提供实际金额、币种和月份三个不同列 ID", ["args"])
    if "global_key" in args and (not isinstance(args["global_key"], str)
                                 or not args["global_key"].strip() or args["global_key"] in columns):
        raise Invalid("global_key 须为独立的业务标识列", ["args", "global_key"])
    if "additive_measure" in args and not isinstance(args["additive_measure"], str):
        raise Invalid("请选择已确认的可加指标", ["args", "additive_measure"])
    for key in CONDITIONS:
        if args.get(key, "unknown") not in ("yes", "no", "unknown", "ask"):
            raise Invalid(f"{key} 须为 yes、no、unknown 或 ask", ["args", key])
    if "rounding" in args:
        rounding = args["rounding"]
        if (not isinstance(rounding, dict) or set(rounding) != {"places", "rule", "stage"}
                or type(rounding["places"]) is not int or rounding["places"] < 0
                or rounding["rule"] not in ("half_up", "half_even")
                or rounding["stage"] not in ("per_source", "grand_total")):
            raise Invalid("舍入须声明有效位数、half_up 或 half_even，以及 per_source 或 grand_total", ["args", "rounding"])
    return args


def subtotal(item, args):
    frame = item["frame"]
    amount, unit, month = (args[key] for key in COLUMNS)
    if not {amount, unit, month} <= set(frame.columns) or frame.empty:
        raise Invalid("缺少金额、币种或期间列，或原表为空")
    amounts = _types.normalized_values(frame[amount])
    _types.require_number_format(frame[amount], ["args", "amount_column"])
    if not all(isinstance(value, str) and value.strip() for value in frame[unit]):
        raise Invalid("缺少实际币种")
    units = {value.strip() for value in frame[unit]}
    if len(units) != 1:
        raise Invalid("表内币种不同，须先分别汇总")
    if not all(isinstance(value, str) and MONTH.fullmatch(value) for value in frame[month]):
        raise Invalid("部分成员的月份缺失或无法确认")
    months = sorted(set(frame[month]))
    if len(months) != 1:
        raise Invalid("单次汇总须绑定同一月份的明细")
    # A retained original can itself be numeric even though it failed the
    # selected conversion. Use the recorded positions, not the cell type.
    failed = set(item.get("conversion_failures", {}).get(amount, ()))
    numeric = [_types.INVALID if i in failed else _types.number(v) for i, v in enumerate(amounts, 1)]
    good = [value for value in numeric if value is not _types.INVALID]
    # Sum the original operands together across sources, before rendering any subtotal.
    total = sum(map(_observations.exact, good)) if good else None
    description = item.get("description") or {}
    definition = description.get("columns", {}).get(amount, {})
    currency, = units
    declared = _transform.units_for(frame, item).get(amount)
    if declared and declared != currency:
        raise Invalid("实际币种与已确认说明不同")
    money = _observations.number(total)
    if total is not None and money is None:
        raise Invalid("金额合计超出可表示范围")
    stats = {"source": item["ref"], "period": months[0], "currency": currency, "rows": len(frame),
             "valid_amounts": len(good), "zeros": good.count(0), "missing": amounts.count(None),
             "excluded": len(amounts) - len(good) - amounts.count(None),
             "amount": money, "grain": description.get("grain") or None,
             "definition": definition.get("meaning") or None, "description_revision": item.get("description_revision"),
             "formula": f"SUM({amount})", "limits": []}
    if len(good) < len(frame):
        stats["limits"].append("金额有缺失或排除，仅保留已知小计")
    return stats, total


CONDITIONS = {
    "disjoint": ("各来源记录互不重叠", "存在重复记录，需要去重依据"),
    "additive": ("该指标可以跨来源相加", "该指标不能跨来源直接相加"),
}


def sum_limits(scopes, frames, prior):
    """A measured overlap is about members. Only additivity follows the selected metric."""
    complete = {item["ref"]: item["description_revision"] for item in scopes.values() if not item["excluded_rows"]}
    pending = {}
    for scope in prior:
        if not scope["sources"].items() <= complete.items():
            continue
        if scope.get("key_check", {}).get("shared_keys"):
            pending.setdefault("disjoint", set()).add("no")
        if len(scope["sources"]) != len(scopes):
            continue
        month = scope["month_column"]
        if not all(month in frames[name] and item["observed_start"][:7] == item["observed_end"][:7]
                   and all(isinstance(v, str) and v == item["observed_start"][:7] for v in frames[name][month])
                   for name, item in scopes.items()):
            continue
        for key, decision in scope["conditions"].items():
            if key == "additive" and any(item["metric_column"] != scope["amount_column"] for item in scopes.values()):
                continue
            value = decision["value"]
            if value != "yes":
                pending.setdefault(key, set()).add(value)
    return [f"不满足{yes}" if "no" in pending[key] else f"未确认{yes}"
            for key, (yes, _) in CONDITIONS.items() if key in pending]


def check_key(inputs, column):
    """Compare full typed columns. Store coverage and counts, not individual identifiers."""
    evidence = {"column": column, "members": [], "limits": []}
    issues = evidence["limits"]
    seen, overlap, kinds, meanings = set(), set(), set(), set()
    for item in inputs:
        frame = item["frame"]
        description = (item.get("description") or {}).get("columns", {}).get(column, {})
        meaning = description.get("meaning", "")
        if column not in frame or not meaning.strip() or not item.get("description_revision"):
            issues.append(f"{item['ref']} 缺少业务键列或已确认的键定义")
            continue
        meanings.add((meaning, description.get("unit", "")))
        keys = set()
        missing = duplicate = 0
        for value in _types.normalized_values(frame[column]):
            if value is None or isinstance(value, str) and not value.strip():
                missing += 1
                continue
            key = _types.scalar_key(value)
            kinds.add(key[0])
            if key[0] is None:
                continue
            if key in keys:
                duplicate += 1
            else:
                keys.add(key)
        overlap.update(seen.intersection(keys))
        seen.update(keys)
        evidence["members"].append({"source": item["ref"], "rows": len(frame), "distinct": len(keys),
                                    "missing": missing, "duplicate_rows": duplicate})
        if missing or duplicate:
            issues.append(f"{item['ref']} 业务键缺失 {missing} 行、源内重复 {duplicate} 行")
    if len(meanings) > 1:
        issues.append("各来源的业务键定义或单位不同")
    elif len(meanings) == 1:
        evidence["definition"] = next(iter(meanings))[0]
    if len(kinds) > 1 or None in kinds:
        issues.append("业务键类型不一致或不支持，无法直接比较")
    if len(meanings) == 1 and len(kinds) == 1 and None not in kinds and len(evidence["members"]) == len(inputs):
        evidence["shared_keys"] = len(overlap)
        if overlap:
            issues.append(f"跨来源有 {len(overlap)} 个相同业务键，不能按互斥记录合计")
    return evidence


def decide(params, parts, evidence, limits, key_check=None):
    """Only an answer to a host-generated question decides its bound condition."""
    decisions = {}
    for key in CONDITIONS:
        value = params.get(key, "unknown")
        if value == "yes" and not (evidence and evidence.get("question", "").strip()):
            value = "unknown"
        decisions[key] = {"value": value, "origin": "author"}
    current = scope_of(params, parts)
    if evidence and evidence.get("changed_sources") and decisions["disjoint"]["value"] == "yes":
        decisions["disjoint"] = {"value": "unknown", "origin": "changed_sources"}
    if evidence:
        for card in evidence.get("confirmations", []):
            if not (scope := card.get("calculation")):
                continue
            if scope["sources"] != current["sources"] or scope["period"] != current["period"]:
                continue
            for answer in card["reply"]["answers"]:
                if answer["id"] == "additive" and scope != current:
                    continue
                if "text" not in answer and "option_id" in answer:
                    decisions[answer["id"]] = {"value": answer["option_id"], "origin": card["card_id"]}
    if key_check:
        selected = decisions["disjoint"]
        if key_check["limits"]:
            limits.extend(key_check["limits"])
            if selected["value"] == "yes" and key_check.get("shared_keys"):
                limits.append("互斥声明与实际键重叠冲突，需核实业务键适用范围")
            decisions["disjoint"] = {"value": "no" if key_check.get("shared_keys") else "unknown",
                                     "origin": "key_check", "prior": selected}
        elif selected["value"] == "no" or (selected["value"] == "unknown" and selected["origin"] not in
                                           ("author", "changed_sources")):
            limits.append("所选键未重叠，但与已知重复或未决答复不一致，需核实业务键适用范围")
        else:
            decisions["disjoint"] = {"value": "yes", "origin": "key_check"}
    if not params.get("additive_measure") or any(p["definition"] != params["additive_measure"] for p in parts):
        limits.append("未选定与各来源已确认定义一致的可加指标，仅保留各来源结果。")
    if parts and any(item["value"] != "yes" for item in decisions.values()):
        limits.extend(_incompatibilities(parts))
    for key, (yes, no) in CONDITIONS.items():
        state = decisions[key]["value"]
        if decisions[key]["origin"] == "key_check":
            continue
        if state == "no":
            origin = "作者据本问选择" if decisions[key]["origin"] == "author" else "用户答卡选择"
            limits.append(f"{origin}“{no}”，不是数据测量结果。")
        elif state == "unknown":
            limits.append(f"未确认{yes}")
    questions = []
    if not limits:
        first = parts[0]
        scope = (f"{first['period']}，{first['grain']}，{first['definition']}（{first['currency']}），"
                 + "、".join(params["sources"]))
        for key, (yes, no) in CONDITIONS.items():
            if decisions[key]["value"] == "ask":
                questions.append(dict(id=key, question=f"{scope}。能否确认{yes}？",
                    impact="只有记录互不重叠且指标可加，才会沿用各来源小计计算总计。否则只保留小计。",
                    options=[dict(id="yes", label=yes), dict(id="no", label=no),
                             dict(id="unknown", label="无法确认")]))

    return decisions, questions


def definition_changes(params, original, current):
    """Only compare the grain and fields used to define this calculation."""
    old, new = original or {}, current or {}
    changes = {}
    if old.get("grain") != new.get("grain"):
        changes["grain"] = new.get("grain")
    columns = {}
    for key in (*COLUMNS, "global_key"):
        column = params.get(key)
        if column and old.get("columns", {}).get(column) != new.get("columns", {}).get(column):
            columns[column] = new.get("columns", {}).get(column)
    if columns:
        changes["columns"] = columns
    return changes


def scope_of(params, parts):
    return {"sources": {p["source"]: p["description_revision"] for p in parts},
            "period": parts[0]["period"] if parts else None,
            **{key: params.get(key) for key in (*COLUMNS, "additive_measure")}}


def _incompatibilities(parts):
    issues = []
    for key, reason in (("period", "各来源的月份不同"), ("currency", "各来源的币种不同"),
                        ("grain", "缺少共同确认的记录粒度"), ("definition", "缺少共同确认的金额定义")):
        observed = {part[key] for part in parts}
        if len(observed) != 1 or None in observed:
            issues.append(reason)
    if any(part["limits"] for part in parts):
        issues.append("部分来源金额不可确定")
    return issues


def combine(parts, totals, rounding=None):
    if issues := _incompatibilities(parts):
        return None, issues
    value = sum(totals, Fraction())
    if rounding and rounding["stage"] == "grand_total":
        value = _round(value, rounding)
    amount = _observations.number(value)
    if amount is None:
        return None, ["总额超出可表示范围"]
    formula = "SUM(各来源原精度金额小计)"
    if rounding:
        formula = ("SUM(ROUND(各来源原精度金额小计))" if rounding["stage"] == "per_source"
                   else f"ROUND({formula})")
    return {"period": parts[0]["period"], "currency": parts[0]["currency"],
            "total_count": sum(part["rows"] for part in parts), "total_amount": amount,
            "grain": parts[0]["grain"], "definition": parts[0]["definition"],
            "formula": formula, **({"rounding": rounding} if rounding else {}), "limits": []}, []


def apply_source_rounding(part, value, rounding):
    if value is not None and rounding and rounding["stage"] == "per_source":
        rounded = _round(value, rounding)
        rounded_amount = _observations.number(rounded)
        if rounded_amount is None:
            raise Invalid("按指定口径舍入后的金额超出可表示范围")
        part = {**part, "unrounded_amount": part["amount"], "amount": rounded_amount, "rounding": rounding,
                "formula": f"ROUND({part['formula']})"}
        return part, rounded
    return part, value


def _round(value, spec):
    # The smallest decimal operand representable by the input parser has 324 fractional places.
    if spec["places"] >= 324:
        return value
    scale = 10 ** spec["places"]
    scaled = abs(value) * scale
    quotient, remainder = divmod(scaled.numerator, scaled.denominator)
    doubled = 2 * remainder
    if doubled > scaled.denominator or (doubled == scaled.denominator and
                                        (spec["rule"] == "half_up" or quotient % 2)):
        quotient += 1
    return Fraction(-quotient if value < 0 else quotient, scale)
