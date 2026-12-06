"""候选展开、审核材料、裁决解释与可提交组成。模型实发、重算和正式写入由其他属主负责。"""

from __future__ import annotations

import json
import re

from data_kratos.contracts.citations import citations
from data_kratos.contracts.errors import KratosError
from data_kratos.evidence.read_api import (attempt_results, execution_revisions, read_execution, read_members,
                                           read_ref, source_preview, source_refs, source_summaries)

__all__ = ["prepare_candidate", "review_messages", "parse_verdict", "apply_verdict", "direct_delivery",
           "product_only", "compose", "source_dependencies", "REVIEW_SYSTEM", "NO_REVIEW"]

REVIEW_SYSTEM = """你是数据分析答复的审核模型。对照原问、候选答复的分块内容和证据，逐块裁决。
证据都是本轮实际执行并登记的结果，或是此前已发布、本轮按原身份明确复用的结果及其父依赖。
证据里没有的数值、已证因果或收益不能写成已确认事实；与证据冲突的陈述必须处理。
每项证据带 sources（它实际依赖的源版）和 parents（父结果）。未选入候选的证据可能改变结论，须一并核对。
表只给了部分行：profile 是各列的非空数和数值列的最小、最大值，rows 是首部行、候选谈到的行和最值所在的行。
sources 是这些源版的概况；其中的 description 是本次分析实际采用的已确认说明及其修订，口径以它为准。
executions 是产生这些证据的实际执行：limits 是方法或样本的适用限制；failed 是声明失败、没有登记的结果。
每块给出一个 action：
- keep：数值、来源、方法和结论与证据及原问一致。
- limit：内容有价值但表述过强或超出证据。在 text 里基于已有证据原位改写，保留成立的限定内容，并就近写明缺少的支持或适用条件。改写时沿用证据短号，不要引入新数值。
- remove：数值或来源错误、无依据的已证因果或收益、引用了不存在的产物。
用户要求的每一项，证据能支持的必须保留；算不出、缺数据或登记失败的，在 missing 里各用一句话说明具体缺项。
已核事实、带明确限制的有用洞察和通用说明可以保留。候选里的 [E数字] 对应同号证据。
confirmation 若给出，是宿主本轮向用户发出的确认卡及用户的答复，它确定本次请求采用的口径，与原问同等有效：
口径与用户答复一致的陈述按已确认处理，不要因为原问本身没有写明而改弱或列为缺项；它不是数据证据，数值仍须有证据支持。

只输出一个 JSON 对象，不要输出其他文字：
{"verdicts": [{"id": "b1", "action": "keep", "reason": "简短理由", "text": ""}], "missing": ["具体缺项"]}
verdicts 必须覆盖每一个候选块；action 为 limit 时 text 不能为空。"""

AUDIT_ROWS = 30  # 被引表固定给出的首部行；候选实际谈到的行和最值行不受此限
MATCHED_ROWS = 30
EXTREME_ROWS = 20
ACTIONS = ("keep", "limit", "remove")
UNREADABLE = "引用的产物不存在或当前不可读"
NO_REVIEW = {"state": "none", "call_id": None}
PRODUCTS = ("table", "chart", "value", "summary")
NUMBER = re.compile(r"-?\d[\d,]*(?:\.\d+)?")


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
    """展开候选：成块、解析作者引用，核对每个引用的登记身份与可用状态，并列出审核所需的证据。

    作者引用先对应本轮登记的产物；原样读回旧答时沿用旧答里的引用，按其原引用对应到旧产物。
    证据是本轮登记的可用产物，加上候选明确引用的旧产物及其父依赖；只浏览而未引用的旧结果不算。
    候选没有写任何引用时，按它谈到的数值、名称和行数找出支撑结论的实际计算，同一执行的结果一并供给。
    """
    candidate = attempt["facts"].get("candidate") or {"body": "", "claimed_new": None}
    late = set(attempt["facts"].get("late_results") or [])  # 整轮时限用尽后才登记的结果没有正式入口
    own = {item["product_ref"]: item for item in attempt_results(store, session_id, attempt["attempt_id"])
           if item["product_ref"] and item["ref"] not in late}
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
    talk = "\n".join(block["text"] for block in blocks)
    cited = {cite for block in blocks for cite in block["cites"]}
    # 本轮登记的产物：被引的（``used`` 记它是否作为审核依据），以及与依据同源、同父结果而可能改变结论的
    evidence = [{"reused": False, "key": key, "view": view, "cited": key in cited, "used": key in cited}
                for key, view in own.items() if view["status"] == "available"]
    if talk and not any(block["refs"] for block in blocks):  # 漏写引用：按候选实际谈到的内容找支撑它的计算
        named = _named_executions(store, session_id, [item["view"] for item in evidence], talk)
        for item in evidence:
            item["used"] = named is None or item["view"]["execution_id"] in named
    cited_refs = {ref for block in blocks for ref in block["refs"]}
    old = [view for view in reused if view["ref"] in cited_refs]
    lineage = {dep for item in evidence if item["used"] for dep in item["view"]["depends"]}
    lineage |= {parent for item in evidence if item["used"] for parent in item["view"]["parents"]}
    evidence = [item for item in evidence if item["used"] or _related(item["view"], lineage)]
    for view in _with_parents(store, session_id, old):  # 明确复用的旧产物及其父依赖
        if view["status"] == "available":
            evidence.append({"reused": True, "key": view["ref"], "view": view, "cited": view["ref"] in cited_refs})
    for number, item in enumerate(evidence, 1):
        item["number"] = number
        if not item["reused"]:
            item["cites"] = [item["key"]]
        else:  # 旧结果只把候选沿原答引用用到它的那些作者引用归到自己名下
            item["cites"] = [cite for cite, target in carried.items()
                             if item["cited"] and target == item["view"]["ref"]]
    facts = attempt["facts"]
    return {
        "blocks": blocks, "products": own, "reused": reused, "evidence": evidence, "broken_blocks": broken,
        "resolve": resolve,
        "deliverable": any(view["status"] == "available" for view in own.values()),
        "needs_audit": bool(facts["data_seen"] or candidate.get("claimed_new") == "new"
                            or any(cite in own for block in blocks for cite in block["cites"])),
        "truncated": bool(candidate.get("truncated"))}


def _related(view: dict, lineage: set) -> bool:
    """未选入候选的本轮产物，与候选所用证据同源版或同父结果时可能关系到结论。"""
    return bool((set(view["depends"]) | set(view["parents"])) & lineage)


def _named_executions(store, session_id: str, views: list[dict], talk: str) -> set | None:
    """候选没有写引用时，找出它谈到的本轮结果所在的执行；一处都没有命中时返回 None，即无法判断，全部相关。"""
    wanted = _numbers_in(talk)
    found = {view["execution_id"] for view in views if _talked_about(store, session_id, view, talk, wanted)}
    return found or None


def _talked_about(store, session_id: str, view: dict, talk: str, wanted: set) -> bool:
    """候选是否谈到这一结果：点了它的名称，写了它的数值或这张表的行数，或点名了表里的文本。"""
    meta = view["meta"]
    title = meta.get("title") or meta.get("label")
    if title and title in talk:
        return True
    if view["kind"] == "value":
        return type(meta.get("value")) in (int, float) and meta["value"] in wanted
    if view["kind"] == "table":
        return view["row_count"] in wanted or any(_named(row, talk) for row in read_members(store, session_id, view["ref"])["rows"])
    return False


def _with_parents(store, session_id: str, views: list[dict]) -> list[dict]:
    """明确复用的旧产物及其父结果链：父结果仍在且属于本会话的才列入。"""
    found, pending = list(views), [parent for view in views for parent in view["parents"]]
    while pending:
        ref = pending.pop()
        if any(item["ref"] == ref for item in found):
            continue
        try:
            view = read_ref(store, session_id, ref, load=False)
        except KratosError:
            continue
        found.append(view)
        pending += view["parents"]
    return found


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
    """审核输入：原问、完整候选与相关证据，每项带实际源版和父依据。

    表按需要供料：被引的表给首部行，并按候选谈到的数值、文本和各数值列的最值补入实际所在行；
    未引的表只给列概况与命中的行。来源说明按本次分析实际采用的修订给出。
    """
    evidence, numbers = [], {}
    talk = "\n".join(block["text"] for block in prepared["blocks"])
    sources = source_refs(store, {dep for item in prepared["evidence"] for dep in item["view"]["depends"]})
    for item in prepared["evidence"]:
        view, meta = item["view"], item["view"]["meta"]
        for cite in item["cites"]:
            numbers[cite] = f"E{item['number']}"
        entry = {"id": f"E{item['number']}", "kind": view["kind"], "cited": item["cited"],
                 "title": meta.get("title") or meta.get("label") or view["ref"],
                 "sources": [sources[dep] for dep in view["depends"] if dep in sources], "parents": list(view["parents"])}
        if item["reused"]:
            entry["reused"] = "此前已发布的结果，本轮按原身份读回" if item["cited"] else "所复用旧结果的父依据"
        if view["kind"] == "table":
            evidence.append({**entry, **_table_evidence(store, session_id, view, talk, item["cited"])})
        elif view["kind"] == "value":
            entry.update(label=meta.get("label"), value=meta.get("value"), unit=meta.get("unit"), scope=meta.get("scope"),
                         **({"unit_declared": meta["unit_declared"]} if meta.get("unit_declared") else {}),
                         **({"unit_basis": meta["unit_basis"]} if meta.get("unit_basis") else {}),
                         **({"denominator": meta["denominator"]} if meta.get("denominator") else {}))
            evidence.append(entry)
        elif view["kind"] == "summary":
            entry.update(stats=meta.get("stats"), scope=meta.get("scope"))
            evidence.append(entry)
        elif view["kind"] == "chart":
            entry.update(chart=meta.get("chart"), data_ref=meta.get("data_ref"))
            evidence.append(entry)
    evidence += _preview_evidence(store, session_id, attempt, len(evidence))  # 据来源预览作答时，审核要能核对那些行值
    candidate = [{"id": block["id"], "text": re.sub(r"\[\[(p\d+)\]\]", lambda m: f"[{numbers.get(m.group(1), '?')}]", block["text"])}
                 for block in prepared["blocks"] if block["id"] not in prepared["broken_blocks"]]
    # 来源概况只给证据实际依赖的源版，以及本轮读过详情、据此作答的来源
    relevant = set(sources) | set(attempt["facts"].get("inspected") or [])
    adopted = execution_revisions(store, [item["view"]["ref"] for item in prepared["evidence"]])
    for source_id, revision in (attempt["facts"].get("descriptions") or {}).items():
        adopted.setdefault(source_id, revision)  # 没有计算结果回指的来源按本次读到的修订
    summaries = source_summaries(store, session_id, relevant, adopted)
    executions = [_execution_limits(read_execution(store, execution_id)) for execution_id in dict.fromkeys(
        item["view"]["execution_id"] for item in prepared["evidence"])]
    basis = {"question": attempt["question"], "candidate": candidate, "evidence": evidence, "citations": numbers,
             **({"sources": summaries} if summaries else {}), **({"executions": executions} if executions else {}),
             **({"confirmation": _confirmation(attempt)} if attempt["facts"].get("resume") else {})}
    return [{"role": "system", "content": REVIEW_SYSTEM},
            {"role": "user", "content": json.dumps(basis, ensure_ascii=False)}]


def _preview_evidence(store, session_id: str, attempt: dict, number: int) -> list[dict]:
    """本轮模型实际读到的来源预览行，作为审核证据：按读到的位置从当前仍可读的来源取行。

    预览行没有登记的结果身份，候选也无从引用它们；不取历史回包原文，来源已撤销读取时这里自然取不到。
    """
    found = []
    for page in attempt["facts"].get("previews") or []:
        try:
            preview = source_preview(store, session_id, page["source_id"], page["limit"])
        except KratosError:
            continue
        number += 1
        found.append({"id": f"E{number}", "kind": "preview", "cited": False, "title": f"{preview['name']} 的前 {len(preview['rows'])} 行",
                      "sources": [preview["ref"]], "parents": [], "columns": preview["columns"], "rows": preview["rows"],
                      "row_count": preview["row_count"], "offset": 0})
    return found


def _table_evidence(store, session_id: str, view: dict, talk: str, cited: bool) -> dict:
    """一张表的审核供料：列概况，以及首部行（被引时）、候选点名的行、候选谈到的行和各数值列最值所在的行，保持原顺序。

    候选点名的行先占名额：重复出现的小数字不能把它们挤出审核。
    """
    full = read_members(store, session_id, view["ref"])
    columns, rows = full["columns"], full["rows"]
    wanted = _numbers_in(talk)
    head = set(range(min(AUDIT_ROWS, len(rows)))) if cited else set()
    named = [index for index, row in enumerate(rows) if _named(row, talk)]
    numbered = [index for index, row in enumerate(rows) if _numbered(row, wanted)]
    matched = []
    for index in [*named, *numbered]:
        if len(matched) >= MATCHED_ROWS:
            break
        if index not in head and index not in matched:
            matched.append(index)
    matched.sort()
    extremes = sorted(_extremes(columns, rows) - head - set(matched))[:EXTREME_ROWS]
    page = sorted(head | set(matched) | set(extremes))
    return {"columns": columns, "row_count": view["row_count"], "scope": view.get("scope"),
            "profile": _profile(columns, rows),
            "rows": [dict(zip(columns, rows[index])) for index in page],
            "sampled": {"head": len(head), "matched": len(matched), "extremes": len(extremes)},
            "omitted": max(view["row_count"] - len(page), 0)}


def _named(row: list, talk: str) -> bool:
    """候选写到了这一行的文本（如日期、编号）。"""
    return any(isinstance(cell, str) and len(cell) >= 2 and cell in talk for cell in row)


def _numbered(row: list, wanted: set) -> bool:
    """候选写到了这一行的数值。"""
    return any(type(cell) in (int, float) and cell in wanted for cell in row)


def _numbers_in(text: str) -> set:
    found = set()
    for token in NUMBER.findall(text):
        try:
            found.add(float(token.replace(",", "")))
        except ValueError:
            continue
    return found


def _extremes(columns: list[str], rows: list[list]) -> set[int]:
    """各数值列最小值、最大值所在的行；常数列没有最值可谈。"""
    found = set()
    for index in range(len(columns)):
        filled = [(row[index], position) for position, row in enumerate(rows) if type(row[index]) in (int, float)]
        if filled and any(value != filled[0][0] for value, _ in filled):
            found.add(min(filled, key=lambda pair: pair[0])[1])
            found.add(max(filled, key=lambda pair: pair[0])[1])
    return found


def _profile(columns: list[str], rows: list[list]) -> dict:
    """各列的非空数；全是数值的列另给最小值与最大值。"""
    profile = {}
    for index, column in enumerate(columns):
        cells = [row[index] for row in rows if row[index] is not None]
        numbers = [cell for cell in cells if type(cell) in (int, float)]
        profile[column] = {"non_null": len(cells), **(
            {"min": min(numbers), "max": max(numbers)} if cells and len(numbers) == len(cells) else {})}
    return profile


def _execution_limits(execution: dict) -> dict:
    """产生证据的实际执行及其适用限制、声明失败的结果。"""
    receipt = execution["receipt"]
    return {"execution_id": execution["execution_id"], "mode": execution["mode"],
            "method": execution["spec"].get("method") if execution["mode"] == "method" else None,
            "status": execution["status"], "limits": list(receipt.get("limits") or []),
            "failed": [{"name": item["name"], "message": item["message"]}
                       for item in receipt.get("failed_members") or []]}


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
    """取回复里的一个 JSON 对象并核形状；没有可解析的完整裁决时返回 None。

    可用裁决与审核合同同一口径：``verdicts`` 是逐块的裁决列表，每项有块 id、已知动作（keep／limit／remove）
    和非空理由，limit 另带非空的改写正文；``missing`` 若给出须是文本列表。
    """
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
            return verdict if _shaped(verdict) else None
    return None


def _shaped(verdict) -> bool:
    def usable(item) -> bool:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"].strip():
            return False
        if item.get("action") not in ACTIONS or not isinstance(item.get("reason"), str) or not item["reason"].strip():
            return False
        if not isinstance(item.get("text", ""), str):
            return False
        return item["action"] != "limit" or bool(item["text"].strip())

    if not isinstance(verdict, dict) or not isinstance(verdict.get("verdicts"), list):
        return False
    if not all(usable(item) for item in verdict["verdicts"]):
        return False
    ruled = [_key(item["id"]) for item in verdict["verdicts"]]
    if len(set(ruled)) != len(ruled):  # 每块一个裁决：同一块出现两次不是可用裁决，不静默取后一条
        return False
    missing = verdict.get("missing", [])
    return isinstance(missing, list) and all(isinstance(note, str) for note in missing)


def _key(block_id: str) -> str:
    return block_id.strip().lower().lstrip("b")


def apply_verdict(prepared: dict, verdict: dict) -> dict | None:
    """把裁决映射回实际引用。坏引用只扣留依赖它的块；有任何块缺裁决时整体视为不可用。"""
    rulings = {_key(item["id"]): item for item in verdict["verdicts"]}
    back = {f"[E{item['number']}]": f"[{item['view']['ref']}]" if item["reused"] else f"[[{item['key']}]]"
            for item in prepared["evidence"]}
    kept, withheld = [], []
    gaps = [note[:300] for note in verdict.get("missing") or [] if note.strip()]
    for block in prepared["blocks"]:
        if block["id"] in prepared["broken_blocks"]:  # 坏引用块不送审，按实际原因扣留，不需要裁决
            withheld.append({"id": block["id"], "reason": UNREADABLE})
            continue
        ruling = rulings.get(block["id"][1:])
        if ruling is None:
            return None
        action, reason = ruling["action"].strip().lower(), ruling["reason"][:300]
        if action == "limit":
            limited = _restore(ruling["text"].strip(), back, prepared["resolve"])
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
    """可提交组成：保留块、它们实际引用的产物、具名缺项与已知扣留。"""
    own = [view["ref"] for view in prepared["products"].values() if view["status"] == "available"]
    notes = [delivery["note"]] if delivery.get("note") else []
    if delivery["blocks"]:
        refs = []
        for block in delivery["blocks"]:
            refs += [ref for ref in block["refs"] if ref not in refs]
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
