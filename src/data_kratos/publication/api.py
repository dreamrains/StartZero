"""候选展开、审核材料、裁决解释与可提交组成。模型实发、重算和正式写入由其他属主负责。"""

from __future__ import annotations

import json
import re

from data_kratos.contracts.citations import citations
from data_kratos.contracts.errors import KratosError
from data_kratos.evidence.read_api import (attempt_results, read_members, read_ref, source_summaries)

__all__ = ["prepare_candidate", "review_messages", "parse_verdict", "apply_verdict", "direct_delivery",
           "product_only", "compose", "source_dependencies", "REVIEW_SYSTEM", "NO_REVIEW"]

REVIEW_SYSTEM = """你是数据分析答复的审核模型。对照原问、候选答复的分块内容和证据，逐块裁决。
证据都是本轮实际执行并登记的结果，或是此前已发布、本轮按原身份读回的结果。
证据里没有的数值、已证因果或收益不能写成已确认事实；与证据冲突的陈述必须处理。
sources 是宿主给出的本轮可读来源概况，可用于核对来源名称、版本、行数、列及已确认的来源说明。
每块给出一个 action：
- keep：数值、来源、方法和结论与证据及原问一致。
- limit：内容有价值但表述过强或超出证据。在 text 里基于已有证据原位改写，保留成立的限定内容，并就近写明缺少的支持或适用条件。改写时沿用证据短号，不要引入新数值。
- remove：数值或来源错误、无依据的已证因果或收益、引用了不存在的产物。
用户要求的每一项，证据能支持的必须保留；算不出或缺数据的，在 missing 里各用一句话说明具体缺项。
已核事实、带明确限制的有用洞察和通用说明可以保留。候选里的 [E数字] 对应同号证据。
confirmation 若给出，是宿主本轮向用户发出的确认卡及用户的答复，它确定本次请求采用的口径，与原问同等有效：
口径与用户答复一致的陈述按已确认处理，不要因为原问本身没有写明而改弱或列为缺项；它不是数据证据，数值仍须有证据支持。

只输出一个 JSON 对象，不要输出其他文字：
{"verdicts": [{"id": "b1", "action": "keep", "reason": "简短理由", "text": ""}], "missing": ["具体缺项"]}
verdicts 必须覆盖每一个候选块；action 为 limit 时 text 不能为空。"""

AUDIT_ROWS = 30
UNREADABLE = "引用的产物不存在或当前不可读"
NO_REVIEW = {"state": "none", "call_id": None}
PRODUCTS = ("table", "chart", "value", "summary")


def _blocks(body: str) -> list[str]:
    """按空行成块；代码围栏内不拆分，控制声明不成块。"""
    blocks, current, fence = [], [], False
    for line in re.sub(r"<!--claims:\w+-->", "", body).splitlines():
        if line.lstrip().startswith("```"):
            fence = not fence
        if not line.strip() and not fence:
            if current:
                blocks.append("\n".join(current).strip())
                current = []
            continue
        current.append(line)
    if current:
        blocks.append("\n".join(current).strip())
    return [block for block in blocks if block]


def prepare_candidate(store, session_id: str, attempt: dict) -> dict:
    """展开候选：成块、解析作者引用，核对每个引用的登记身份与可用状态，并列出本轮按身份读回的旧产物。

    作者引用先对应本轮登记的产物；原样读回旧答时沿用旧答里的引用，按其原引用对应到旧产物。
    """
    candidate = attempt["facts"].get("candidate") or {"body": "", "claimed_new": None}
    own = {item["product_ref"]: item for item in attempt_results(store, session_id, attempt["attempt_id"])
           if item["product_ref"]}
    carried = attempt["facts"].get("carried") or {}
    reused = _reused(store, session_id, attempt["facts"].get("reused") or [], own)
    by_ref = {view["ref"]: view for view in reused}
    blocks = []
    for index, text in enumerate(_blocks(candidate["body"])):
        cites = citations(text)
        refs = []
        for cite in cites:
            view = own.get(cite) or by_ref.get(carried.get(cite))
            refs.append(view["ref"] if view is not None else None)
        blocks.append({"id": f"b{index + 1}", "text": text, "cites": cites, "refs": refs})
    status = {view["ref"]: view["status"] for view in (*own.values(), *reused)}
    resolve = {cite: by_ref[ref]["ref"] for cite, ref in carried.items()
               if ref in by_ref and by_ref[ref]["status"] == "available"}
    resolve.update({key: view["ref"] for key, view in own.items()})
    broken = [block["id"] for block in blocks
              if any(ref is None or status[ref] != "available" for ref in block["refs"])]
    evidence = []
    for origin, items in ((False, own.items()), (True, ((None, view) for view in reused))):
        for key, view in items:
            if view["status"] != "available":
                continue
            evidence.append({"number": len(evidence) + 1, "reused": origin, "key": key or view["ref"],
                             "view": view, "cites": [key] if origin is False else [
                                 cite for cite, target in carried.items() if target == view["ref"]]})
    facts = attempt["facts"]
    return {
        "blocks": blocks, "products": own, "reused": reused, "evidence": evidence, "broken_blocks": broken,
        "resolve": resolve,
        "deliverable": any(view["status"] == "available" for view in own.values()),
        "needs_audit": bool(facts["data_seen"] or candidate.get("claimed_new") == "new"
                            or any(cite in own for block in blocks for cite in block["cites"])),
        "truncated": bool(candidate.get("truncated"))}


def _reused(store, session_id: str, refs: list[str], own: dict) -> list[dict]:
    """本轮按身份读回且仍存在的旧产物；本轮自己的产物不算读回。"""
    known = {view["ref"] for view in own.values()}
    reused = []
    for ref in refs:
        if ref in known:
            continue
        try:
            view = read_ref(store, session_id, ref, load=False)
        except KratosError:
            continue
        known.add(ref)
        reused.append(view)
    return reused


def review_messages(store, session_id: str, prepared: dict, attempt: dict) -> list[dict]:
    """审核输入：原问、完整候选、本轮登记及按身份读回的全部可用结果（含候选未选入的）及其短号。"""
    evidence, numbers = [], {}
    for item in prepared["evidence"]:
        view, meta = item["view"], item["view"]["meta"]
        for cite in item["cites"]:
            numbers[cite] = f"E{item['number']}"
        entry = {"id": f"E{item['number']}", "kind": view["kind"],
                 "title": meta.get("title") or meta.get("label") or view["ref"]}
        if item["reused"]:
            entry["reused"] = "此前已发布的结果，本轮按原身份读回"
        if view["kind"] == "table":
            page = read_members(store, session_id, view["ref"], 0, AUDIT_ROWS)
            entry.update(columns=view["columns"], row_count=view["row_count"], scope=view.get("scope"),
                         rows=[dict(zip(page["columns"], row)) for row in page["rows"]],
                         omitted=max(view["row_count"] - len(page["rows"]), 0))
        elif view["kind"] == "value":
            entry.update(label=meta.get("label"), value=meta.get("value"), unit=meta.get("unit"), scope=meta.get("scope"))
        elif view["kind"] == "summary":
            entry.update(stats=meta.get("stats"), scope=meta.get("scope"))
        elif view["kind"] == "chart":
            entry.update(chart=meta.get("chart"), data_ref=meta.get("data_ref"))
        evidence.append(entry)
    candidate = [{"id": block["id"], "text": re.sub(r"\[\[(p\d+)\]\]", lambda m: f"[{numbers.get(m.group(1), '?')}]", block["text"])}
                 for block in prepared["blocks"] if block["id"] not in prepared["broken_blocks"]]
    sources = source_summaries(store, session_id)
    basis = {"question": attempt["question"], "candidate": candidate, "evidence": evidence, "citations": numbers,
             **({"sources": sources} if sources else {}), **({"confirmation": _confirmation(attempt)} if attempt["facts"].get("resume") else {})}
    return [{"role": "system", "content": REVIEW_SYSTEM},
            {"role": "user", "content": json.dumps(basis, ensure_ascii=False)}]


def _confirmation(attempt: dict) -> dict:
    """确认卡恢复的尝试：卡上的问题与用户答复。选了选项记选项原文，自由回复记用户原话。"""
    resume = attempt["facts"]["resume"]
    labels = {option["id"]: option["label"] for question in resume["questions"] for option in question["options"]}
    replies = [{"id": item["id"], "choice": labels[item["option_id"]]} if "option_id" in item
               else {"id": item["id"], "text": item["text"]} for item in resume["reply"]["answers"]]
    confirmation = {"questions": [{"id": item["id"], "question": item["question"],
                                   "options": [labels[option["id"]] for option in item["options"]]}
                                  for item in resume["questions"]],
                    "reply": replies}
    if resume.get("kind") == "superseded":
        confirmation["note"] = "卡绑定的来源已换到当前版本，用户选择按当前版本继续"
    return confirmation


def parse_verdict(text: str) -> dict | None:
    """取回复里的一个 JSON 对象；没有或不成形时返回 None。"""
    start = text.find("{")
    if start < 0:
        return None
    depth = 0
    for index in range(start, len(text)):
        depth += text[index] == "{"
        depth -= text[index] == "}"
        if depth == 0:
            try:
                verdict = json.loads(text[start:index + 1])
            except ValueError:
                return None
            return verdict if isinstance(verdict, dict) and isinstance(verdict.get("verdicts"), list) else None
    return None


def apply_verdict(prepared: dict, verdict: dict) -> dict | None:
    """把裁决映射回实际引用。坏引用只扣留依赖它的块；有任何块缺裁决时整体视为不可用。"""
    rulings = {}
    for item in verdict["verdicts"]:
        if isinstance(item, dict) and "id" in item:
            rulings[str(item["id"]).strip().lower().lstrip("b")] = item
    back = {f"[E{item['number']}]": f"[{item['view']['ref']}]" if item["reused"] else f"[[{item['key']}]]"
            for item in prepared["evidence"]}
    kept, withheld = [], []
    gaps = [str(note)[:300] for note in verdict.get("missing") or [] if str(note).strip()]
    for block in prepared["blocks"]:
        if block["id"] in prepared["broken_blocks"]:  # 坏引用块不送审，按实际原因扣留，不需要裁决
            withheld.append({"id": block["id"], "reason": UNREADABLE})
            continue
        ruling = rulings.get(block["id"][1:])
        if ruling is None:
            return None
        action, reason = str(ruling.get("action", "")).lower(), str(ruling.get("reason", ""))[:300]
        if action == "limit":
            limited = _restore(str(ruling.get("text") or "").strip(), back, prepared["resolve"])
            if limited:
                cites = citations(limited)  # 改写后的正文以它自己仍成立的引用为准
                block = {**block, "text": limited, "cites": cites,
                         "refs": [prepared["resolve"][p] for p in cites if p in prepared["resolve"]]}
            else:
                action = "remove"
        if action in ("keep", "limit"):
            kept.append({"id": block["id"], "text": block["text"], "cites": block["cites"],
                         "refs": block["refs"], "action": action})
        else:
            withheld.append({"id": block["id"], "reason": reason})
    return {"blocks": kept, "withheld": withheld, "gaps": gaps[:20]}


def _restore(text: str, back: dict, resolve: dict) -> str:
    """审核改写里的证据短号换回作者引用或实际结果引用；不成立的作者引用不留标记。"""
    text = re.sub(r"\[E[^\]]*\]", lambda m: back.get(m.group(0), ""), text)
    return re.sub(r"\[\[(p\d+)\]\]", lambda m: m.group(0) if m.group(1) in resolve else "", text)


def direct_delivery(prepared: dict) -> dict:
    """直答：不经审核，但引用不存在的块同样不进正式答复。"""
    kept = [{"id": block["id"], "text": block["text"], "cites": block["cites"],
             "refs": [ref for ref in block["refs"] if ref], "action": "keep"}
            for block in prepared["blocks"] if block["id"] not in prepared["broken_blocks"]]
    withheld = [{"id": block_id, "reason": UNREADABLE} for block_id in prepared["broken_blocks"]]
    return {"blocks": kept, "withheld": withheld, "gaps": []}


def product_only(prepared: dict, note: str) -> dict:
    """开放正文留内部，只交本次尝试已登记且当前可读的产物：审核不可用或硬停时的有限交付。"""
    return {"blocks": [], "withheld": [{"id": block["id"], "reason": note} for block in prepared["blocks"]],
            "gaps": [], "note": note}


def compose(delivery: dict, prepared: dict, status: str, review: dict) -> dict:
    """可提交组成：保留块、实际引用及按身份读回的产物、具名缺项与已知扣留。"""
    own = [view["ref"] for view in prepared["products"].values() if view["status"] == "available"]
    notes = [delivery["note"]] if delivery.get("note") else []
    if delivery["blocks"]:
        refs = []
        for block in delivery["blocks"]:
            refs += [ref for ref in block["refs"] if ref not in refs]
        refs += [item["view"]["ref"] for item in prepared["evidence"] if item["reused"] and item["view"]["ref"] not in refs]
        if delivery["withheld"]:
            notes.append(f"（有 {len(delivery['withheld'])} 段内容经核对未保留。）")
    else:
        refs = own  # 没有正文可交时，本次尝试登记且仍可读的产物仍可独立交付
        if delivery["withheld"] and not notes:
            notes = ["答复正文经核对未保留。"]
    if delivery["gaps"]:
        notes.append("未完成项：\n" + "\n".join(f"- {gap}" for gap in delivery["gaps"]))
    complete = not delivery["withheld"] and not delivery["gaps"] and not notes
    delivered = bool(delivery["blocks"] or refs)
    return {"blocks": delivery["blocks"], "notes": notes, "products": refs, "status": status,
            "delivery": ("full" if complete else "partial") if delivered else "none", "review": review}


def source_dependencies(store, session_id: str, refs: list[str]) -> list[str]:
    """产物沿真实依赖回指的来源版；父结果递归追溯。"""
    found, pending = [], list(refs)
    while pending:
        ref = pending.pop()
        if ref in found:
            continue
        found.append(ref)
        view = read_ref(store, session_id, ref, load=False)
        pending += view["parents"]
        found += [source_id for source_id in view["depends"] if source_id not in found]
    return [item for item in found if item.startswith("src_")]
