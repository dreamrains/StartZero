"""Bind the author's hypotheses and proposed actions to the ordinary reviewed blocks."""
import re

from data_kratos.contracts.errors import KratosError
from data_kratos.evidence.read_api import answer_view, investigation_sources, read_execution

TYPES = {"description": "描述", "statistical": "统计", "causal": "因果", "prediction": "预测"}
CHECK = ("claim", "metric", "scope", "test", "signal", "needs", "limit")
ACTION = ("target", "window", "action", "basis", "verify", "stop")
TESTS = ("support", "against", "tested")
LINKS = (*TESTS, "context")
REF = re.compile(r"p[1-9]\d*|result:[\w.-]+:[\w.-]+")


def _text(value):
    return (isinstance(value, str) and bool(value.strip()) and len(value) <= 1000
            and not any(s in value for s in ("\n", "\r", "[[", "[result:", "<inline_facts", "![", "\x00")))


def valid_refs(values):
    return isinstance(values, list) and len(values) <= 16 and all(
        isinstance(v, str) and REF.fullmatch(v) for v in values)


def _entry(item, check):
    if not isinstance(item, dict):
        return None
    item = item.copy()
    for key in (("gap",) if check else ("stop", "verify")):
        value = item.get(key)
        if isinstance(value, list) and 1 <= len(value) <= 16 and all(map(_text, value)):
            item[key] = ("、" if check else "；").join(value)
    roles = LINKS if check else ("refs",)
    if any(not valid_refs(item.get(k, [])) for k in roles):
        return None
    declared = {ref for k in roles for ref in item.get(k, [])}
    for key in (CHECK if check else ACTION):
        if isinstance(item.get(key), str):
            # Move only duplicate, explicitly declared citations to the link list.
            item[key] = re.sub(r"\[\[(p[1-9]\d*)\]\]", lambda m: "" if m[1] in declared else m[0], item[key]).strip()
        if not _text(item.get(key)):
            return None
    if check:
        selected = item.get("fact_keys", {})
        if not isinstance(selected, dict) or any(
                ref not in declared or not isinstance(keys, list) or not 1 <= len(keys) <= 16
                or any(not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]{0,63}", key) for key in keys)
                for ref, keys in selected.items()):
            return None
        if (set(item) - set(CHECK + LINKS + ("type", "gap", "prior", "fact_keys"))
                or not _text(item.get("type")) or item["type"] not in TYPES
                or ("gap" in item and not _text(item["gap"]))
                or ("prior" in item and (not _text(item["prior"]) or
                    not re.fullmatch(r"ans_\w+#H[1-9]\d*", item["prior"])))):
            return None
    elif (set(item) - set(ACTION + ("when", "refs")) or not isinstance(item.get("when"), list)
          or not 1 <= len(item["when"]) <= 16 or not all(map(_text, item["when"]))):
        return None
    return item


def validate(handoff):
    """Do not lose a valid alternative when an independent record is incomplete."""
    records, invalid = [], False
    for category in ("checks", "actions"):
        entries = handoff.get(category, [])
        if not isinstance(entries, list) or len(entries) > 12:
            invalid = True
            continue
        check = category == "checks"
        for index, raw in enumerate(entries, 1):
            item = _entry(raw, check)
            if item is None:
                invalid = True
                continue
            records.append({**item, "id": ("H" if check else "A") + str(index)})
    return records, invalid


def _previous(store, session, item, inspected):
    if "prior" not in item:
        return None
    answer, key = item["prior"].split("#")
    if answer not in inspected:
        return False
    try:
        view = answer_view(store, session, answer)
    except KratosError:
        return False
    return next((b["investigation"] for b in view["blocks"]
                 if b.get("investigation", {}).get("id") == key), False)


def selection_feedback(candidate, views):
    """Only local handles can be corrected before review. Prior refs are checked at bind time."""
    available = {v["product_ref"]: v["meta"].get("inline_facts", {}) for v in views if v["status"] == "available"}
    issues = []
    for item in candidate.get("investigations", ()):
        for ref, keys in item.get("fact_keys", {}).items():
            if ref.startswith("p") and not set(keys).issubset(available.get(ref, {})):
                issues.append(f"{item['id']} 的 {ref} 仅可选 {list(available.get(ref, {}))[:12]}")
    if issues:
        return "请核对命题的 fact_keys 和引用范围，不要跨结果借用。 " + "。".join(issues[:6])


def _selections(item, available):
    selected = {}
    for key, keys in item.get("fact_keys", {}).items():
        view = available.get(key)
        facts = (view or {}).get("meta", {}).get("inline_facts", {})
        if not view or view["status"] != "available" or not set(keys).issubset(facts):
            return None
        selected.setdefault(view["ref"], {}).update({k: facts[k] for k in keys})
    return selected


def bind(store, session, records, own, reused, inspected, request_id):
    """Resolve exact evidence before review. Never infer semantic support from the sign."""
    available = {**own, **reused, **{v["ref"]: v for v in own.values()}}
    output = []
    for item in records:
        prior = _previous(store, session, item, inspected)
        selected = _selections(item, available)
        if prior is False or selected is None:
            output.append(None)
            continue
        links, seen = [], set()
        for role in (*LINKS, "refs"):
            for key in item.get(role, []):
                view = available.get(key)
                if not view or view["status"] != "available" or view["kind"] not in ("table", "summary", "value", "chart"):
                    break
                if (role, view["ref"]) in seen:
                    continue
                seen.add((role, view["ref"]))
                execution = read_execution(store, view["execution_id"])
                actual = role
                if "claim" in item and (item.get("type") != "description" or item.get("gap") or
                        execution["spec"].get("method") in ("illustrate.example@1", "illustrate.mechanism@1")):
                    # This catalog has no identification, significance or predictive test.
                    # The referenced observations remain available to the one semantic review.
                    actual = "context"
                links.append({"role": actual, "ref": view["ref"], "execution": view["execution_id"],
                              **({"facts": selected[view["ref"]]} if view["ref"] in selected else {}),
                              "method": execution["spec"].get("method") or execution["mode"],
                              "sources": investigation_sources(store, session, view["ref"]), "parents": view["parents"]})
            else:
                continue
            break
        else:
            record = {k: v for k, v in item.items() if k not in (*LINKS, "refs", "fact_keys")}
            record.update(request_id=request_id, links=links, revision=1)
            if prior:
                record.update(revision=prior["revision"] + 1, origin=prior.get("origin", prior["request_id"]))
            if "claim" in item:
                record["links"] = list({(l["ref"], l["role"]): l for l in links}.values())
                roles = {l["role"] for l in links}
                record["status"] = ("不可检验" if item.get("gap") else
                                    "争议" if {"support", "against"} <= roles else
                                    "支持" if "support" in roles else "反驳" if "against" in roles else "未决")
            output.append(record)
            continue
        output.append(None)
    return output


def render(record):
    labels = {"support": "支持", "against": "反证", "tested": "已检查", "context": "背景资料", "refs": "依据"}
    refs = " ".join(f"{labels[l['role']]} [{l['ref']}]" + "".join(
        " " + phrase for phrase in l.get("facts", {}).values()) for l in record["links"])
    if "claim" in record:
        update = f"（修订自 {record['prior']}）" if record.get("prior") else ""
        roles = {link["role"] for link in record["links"]}
        phase = "已检验" if roles & set(TESTS) else "拟检验"
        if roles == {"context"}:
            phase = "现有材料仅供背景，尚不能核定该命题。检验设计"
        gap = f" 数据缺口为{record['gap']}。" if record.get("gap") else ""
        return (f"**{record['id']} · {TYPES[record['type']]} · {record['status']}**{update} {record['claim']}\n"
                f"{record['metric']} · {record['scope']}。{phase} {record['test']}。区分信号为{record['signal']}。"
                f"所需条件为{record['needs']}。{gap} 限制为{record['limit']}。 {refs}").strip()
    return (f"**{record['id']} · 建议，尚未执行** {record['target']}，{record['window']}。\n"
            f"仅在{' 且 '.join(record['when'])}时，{record['action']}。条件依据为{record['basis']}。"
            f"验证方法为{record['verify']}。停止条件为{record['stop']}。 {refs}").strip()
