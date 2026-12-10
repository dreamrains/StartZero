"""候选展开、审核材料、裁决解释与可提交组成。模型实发、重算和正式写入由其他属主负责。"""

from __future__ import annotations

from collections import Counter, defaultdict
import json
import re

from data_kratos.contracts.citations import (RESULT_FILE_REFERENCE, RESULT_REFERENCE, citations, marker_values,
                                            replace_citations, replace_markers, with_refs)
from data_kratos.contracts.errors import KratosError
from data_kratos.evidence.read_api import (AUDIT_BASIS_LOST, FILE_PAGE_GAP, answer_sources, answer_view, attempt_results, delivery_after_loss,
                                           execution_coverage, execution_revisions, file_page_available, published_result_answers,
                                           file_page_sources, read_execution, read_members, read_ref, readable_blocks,
                                           result_files, retained_review_content, review_note_digest, source_preview,
                                           source_refs, source_summaries, visible_delivery_item)

__all__ = ["parse_candidate", "prepare_candidate", "has_review_subjects", "review_messages", "parse_verdict", "apply_verdict", "direct_delivery",
           "product_only", "compose", "resolve_delivery", "withhold_author", "align_handoff",
           "REVIEW_SYSTEM", "NO_REVIEW"]

REVIEW_SYSTEM = """你是数据分析答复的审核模型。对照原问、候选答复的分块内容和证据，逐块裁决。
结合原问、有效确认、候选原文和所求项核对实际业务交付。限定、补正和具体缺项沿候选及用户指定的语言表达。只核本次供给，无工具、补算、制图、独立翻译或重新询问。
证据都是本轮实际执行并登记的结果，或是此前已发布、本轮按原身份明确复用的结果及其父依赖。
证据里没有的数值、已证因果或收益不能写成已确认事实；与证据冲突的陈述必须处理。
每项证据带 sources（它实际依赖的源版）和 parents（父结果）。未选入候选的证据可能改变结论，须一并核对。
表的 profile 是各列的非空数和数值列的最小、最大值。rows 按登记的读取范围、适用的表首和最值行供给；omitted 是本次未送审的结果行数。只在完整记录对照、逐条回执或其他实际记录级证据直接证实时，才在理由、正文或缺项中点名漏计、重计的记录及其金额、分组。某条记录未出现在有省略的摘录里不能证明它未计入。只有总行数短缺时，说明能核到的行数缺口，具体记录、金额和分组保持未知。
row_offsets 是 rows 各项在登记结果中从零开始的行位。摘录跳过的行表示没有送审。日期差异、连续性或业务断档只在所供实际记录或覆盖凭据直接证实时才能判断。不能把不相邻的行位当成连续记录。
summary_only 表示候选没有精确引用，只提供本轮登记摘要与实际读过的页。只能核这些材料直接支持的主张，证据不足时限定原段或写具体缺项。
file_page 是本轮实际读取的文件字符区间，offset 含端点、end_offset 不含端点。只核该页内容能够支持的陈述。
sources 是这些源版的概况；其中的 description 是本次分析实际采用的已确认说明及其修订。同一源版有多套修订时，按 execution_ids 分别核每次执行的口径。
原问或确认回复中明确给出的单位按用户口径核对，可在正文注明出处。unit_declared 是模型申报值，空 unit 表示产物没有已核的列单位。
executions 是产生这些证据的实际执行：limits 是方法或样本的适用限制；failed 是声明失败、没有登记的结果。
coverage 限于 input_ref 对应的源版或确切父表。核全量和每条恰好一次时，区分输入行、计入行、返回组及送审摘录。分组排名按实际 order_by 和 group_limit 核对。汇总数相等不能证实输入记录都恰计一次。父表覆盖不能替代原始来源覆盖。过滤与排除原因只用证据可确认的条件；原因未知时说明未知。
filters 中的 column_lineage 把 where 使用的列名映射到 input_ref 对应表的实际输入列。核筛选口径时按实际输入列判断，重命名后的列名和结果数值相等不能证明筛选使用了原问指定的列。
变换的 result_column_lineage 把 result_ref 的输出列映射到同次 input_ref 的输入列。子执行的输入是父表时，按子 input_ref 匹配父 result_ref，再沿父执行的映射核对原列。缺少映射的父表只能核对该表本地列，原列身份未知。
parameter_rejections 是宿主在执行前拒绝的实际工具调用，可核对参数错误及未执行的说明。
每块给出一个 action：
- keep：数值、来源、方法和结论与证据及原问一致。
- limit：内容有价值但表述过强或超出证据。在 text 里基于已有证据原位改写，保留成立的限定内容，并就近写明缺少的支持或适用条件。改写时沿用证据短号，不要引入新数值。
- remove：数值或来源错误、无依据的已证因果或收益、引用了不存在的产物。
对照原问和有效修订核 items，保留有证据支持的所求项，也检查候选漏报的明确所求。不要补写终稿交接字段。
按原问核实际表、图和文件。正文里的「见附件」或原始结果定位符没有建立正式引用。所求产物已有适格证据且可与该段准确对应时，在同次 limit 改写中用它的 [E数字] 关联；缺适格产物或无法绑定时写入 missing。无关的试作失败不写入 missing。
candidate 中带 file 的审查项对应 items 中实际可用的文件。按原问逐项核对 ref 的来源、处理和 format，沿该审查项的 id 给 keep 或 remove。同结果的不同格式独立裁决。正文裁决只作用于该段，文件裁决不生成正文。文件的 remove reason 和 items 已记录的 missing 由发布按项展示，missing 不重复。候选漏报的实际所求仍须列明。
candidate 中带 result 的审查项是作者用精确引用独立交付的表、数值或摘要。核对 ref、登记类型、父源、范围与所求。适格时对此项给 keep，实际缺口时给 remove 并说明缺失。该项的裁决不会生成正文，也不代替对正文或实际文件的裁决。
已核事实、带明确限制的有用洞察和通用说明可以保留。候选里的 [E数字] 对应同号证据。
同次审核核对探索图、图旁说明和关联正文。图的数据与计算可核但归因不足时，保留图及原证据短号，写明来源口径、所欠条件和可成立的观察。若已有反证，就近披露。原问要求确定原因而证据不够时明确列为缺项。
分组计数只支持总差对应哪些组。如果正文把组别差值写成已证实的业务原因（例如依据两期笔数断言「下降由该渠道造成」），保留实际分组差值，并在同一处写明证据能否确定原因。
confirmation 若给出，是宿主本轮向用户发出的确认卡及用户的答复，它确定本次请求采用的口径，与原问同等有效：
口径与用户答复一致的陈述按已确认处理，不要因为原问本身没有写明而改弱或列为缺项；它不是数据证据，数值仍须有证据支持。
revisions 若给出，是已送入本轮分析的用户补充原话，按顺序核对最后仍有效的所求与口径。

missing 只记录原问或最后有效修订所求、应用本次裁决后仍未交付的部分。即使保留了部分结果，或 limit 的 text 已说明缺口，实际未交付的所求仍须列明。仅收窄表述且所求均已交付时没有缺项。
原问明确要求联合总额或差值，而登记表只含分源并列值时，保留可交的并列表，在 missing 记录缺少的联合量及已知原因。
逐条区分未交付的目标与它的原因状态。已核原因随该缺口说明，无法确认时写「原因未知」。用户只要求如实说明数据范围或限制时，明确披露原因未知已经交付这项说明，不能再把原因说明列为未交付。只有用户明确要求查明原因、裁决后仍不能确定时，才把查明原因列为所求缺项。
所有所求项已交付时必须返回 "missing": []。已交付的判断写在 reason，必要的适用限制随 text 说明。仅用于内部取材、排除异源或交叉核对的步骤不构成所求交付。合法筛选排除的记录、按要求只取前 N 时未展示的组、可选展示建议和未要求的总计同样不写入 missing。
missing 是非空字符串组成的数组。每个缺项用一条字符串同时承载所求及缺口，不使用对象。比如原问明确要求汇总整个期间，而结果缺四月记录时，使用 "missing": ["全期间汇总缺少四月原始记录，原因未知。"]。

只输出一个 JSON 对象，不要输出其他文字：
{"verdicts": [{"id": "b1", "action": "keep", "reason": "所求表已按实际口径交付", "text": ""}], "missing": []}
verdicts 必须覆盖每一个候选块；action 为 limit 时 text 不能为空。missing 必须显式给出数组。"""

AUDIT_ROWS = 30  # 被引表固定给出的首部行；实际读到的行和最值行按各自规则取材
EXTREME_ROWS = 20
ACTIONS = ("keep", "limit", "remove")
CLAIM_NONE = "<!--claims:none-->"
CLAIM_NEW = "<!--claims:new-->"
HANDOFF = "<!--handoff:"
UNREADABLE = "引用的产物不存在或当前不可读"
NO_REVIEW = {"state": "none", "call_id": None}
PRODUCTS = ("table", "chart", "value", "summary")
EVIDENCE_REF = re.compile(r"\[E\d+\]")
CHART_IMAGE_ALIAS = re.compile(r"^!\[([^\[\]\r\n]*)\]\((p[0-9]+)\)[ \t]*(?=\r?$)")
FILE_HANDOFF_GAP = "导出文件未完成有效交接，未提供下载。"
FILE_REVIEW_GAP = "本次审核未明确保留该文件。"


def _file_page_key(page: dict) -> tuple:
    return tuple(page[key] for key in ("ref", "sha256", "offset", "returned_chars"))


def _blocks(body: str) -> list[str]:
    """按空行成块；代码围栏内不拆分，控制声明不成块。"""
    blocks, current, fence = [], [], False
    for line in body.splitlines():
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


def parse_candidate(text: str) -> dict:
    """读取终稿末尾的交接标记，并兼容同一行紧接正文的有效 JSON。"""
    body = text.rstrip()
    before, marker, tail = body.rpartition(HANDOFF)
    own_line = not before.rsplit("\n", 1)[-1].strip()
    if marker and (own_line or tail.endswith("-->")) and not sum(
            line.lstrip().startswith("```") for line in before.splitlines()) % 2:
        try:
            handoff = json.loads(tail[:-3]) if tail.endswith("-->") else None
        except ValueError:
            handoff = None
        if own_line or isinstance(handoff, dict):
            claim = handoff.get("claim") if isinstance(handoff, dict) else None
            compact_handoff = (isinstance(handoff, dict) and set(handoff) == {"version", "claim", "items"}
                               and type(handoff["version"]) is int and handoff["version"] == 2)
            valid_shape = isinstance(handoff, dict) and (set(handoff) == {"claim", "items"} or compact_handoff)
            items = (_handoff_items(handoff.get("items"), compact_handoff)
                     if valid_shape and claim in ("new", "none") else None)
            return {"body": before.rstrip(), "claimed_new": claim if claim in ("new", "none") else None,
                    "items": items, **({"handoff_error": True} if items is None else {}),
                    **({"handoff_version": 2} if compact_handoff and items is not None else {})}
    for token, claim in ((CLAIM_NONE, "none"), (CLAIM_NEW, "new")):
        if body.endswith(token):
            return {"body": body[:-len(token)].rstrip(), "claimed_new": claim, "items": None}
    return {"body": body, "claimed_new": None, "items": None}


def _handoff_items(items, compact_handoff: bool = False) -> list[dict] | None:
    if not isinstance(items, list) or not items:
        return None
    fields = {"id", "label", "kind", "required", "block", "ref", "chart_kind", "format", "missing"}
    ids = set()
    normalized = []
    for index, item in enumerate(items, 1):
        if not isinstance(item, dict) or (compact_handoff and "id" in item):
            return None
        if compact_handoff:
            item = {**item, "id": f"item{index}"}
        if (set(item) - fields
                or not all(isinstance(value, str) and value.strip()
                           for name, value in item.items() if name != "required")
                or not item.get("id") or not item.get("label") or item["id"] in ids
                or type(item.get("required")) is not bool):
            return None
        kind = item.get("kind")
        if (kind not in ("text", "table", "chart", "file", "value", "summary")
                or ("chart_kind" in item and kind != "chart")
                or ("format" in item) != (kind == "file")
                or (kind == "file" and item["format"] not in ("csv", "xlsx", "json", "html"))
                or (kind == "text" and "ref" in item)):
            return None
        if "missing" not in item and (kind != "text" and "ref" not in item
                                      or (kind == "text" or kind == "chart" and not compact_handoff) and "block" not in item):
            return None
        ids.add(item["id"])
        normalized.append(item)
    return normalized


def align_handoff(candidate: dict, *, ref_aliases: dict | None = None) -> tuple[dict, str]:
    """按作者给出的精确引用对齐图的标记和交接位置。"""
    if candidate.get("handoff_error"):
        return candidate, "末行交接字段不符合合同。文字项只填 block；登记品用 ref，图种和文件格式沿相应字段。"
    if not candidate.get("items"):
        return candidate, ""
    file_refs = {item["ref"]: item["ref"].removeprefix("file:") for item in candidate["items"]
                 if item["kind"] == "file" and item.get("ref", "").startswith("file:result:")}
    if file_refs:
        body = replace_markers(candidate["body"], RESULT_FILE_REFERENCE,
                               lambda match: f"[{file_refs[match[1]]}]" if match[1] in file_refs else match[0])
        items = [{**item, "ref": file_refs[item["ref"]]}
                 if item["kind"] == "file" and item.get("ref") in file_refs else item for item in candidate["items"]]
        candidate = {**candidate, "body": body, "items": items}
    ref_aliases = ref_aliases or {}
    body = candidate["body"]
    chart_aliases = {ref_aliases.get(item["ref"], item["ref"]) for item in candidate["items"]
                     if item["kind"] == "chart" and "ref" in item and "missing" not in item}
    if chart_aliases:
        images = Counter()

        def collect(match):
            images[match[2]] += 1
            return match[0]

        replace_markers(body, CHART_IMAGE_ALIAS, collect)
        unique = {alias for alias, count in images.items() if count == 1}
        convertible = (unique & chart_aliases) - set(citations(body))
        if convertible:
            body = replace_markers(body, CHART_IMAGE_ALIAS, lambda match: (
                f"{match[1]} [[{match[2]}]]".lstrip() if match[2] in convertible else match[0]))
            candidate = {**candidate, "body": body}
    blocks = {f"b{index}": {ref_aliases.get(ref, ref) for ref in (*citations(text), *marker_values(text, RESULT_REFERENCE))}
              for index, text in enumerate(_blocks(candidate["body"]), 1)}
    has_markers = any(blocks.values())
    feedback, items = [], []
    for item in candidate["items"]:
        block, ref = item.get("block"), item.get("ref")
        if item["kind"] == "text" and "missing" not in item and block not in blocks:
            feedback.append(f"文字项 {item['id']} 关联的 {block} 没有正文；请给出正文及准确段号，或写明实际缺项。")
        alias = ref_aliases.get(ref, ref)
        infer_chart_block = (candidate.get("handoff_version") == 2 and item["kind"] == "chart"
                             and not block and "missing" not in item)
        if ref and (infer_chart_block or block and alias not in blocks.get(block, ())):
            found = [key for key, refs in blocks.items() if alias in refs]
            if len(found) == 1 and "missing" not in item:
                item = {**item, "block": found[0]}
            elif found and item["kind"] in ("table", "value", "summary") and "missing" not in item:
                # 独立结果的精确引用已在正文；重复引用无需再指定展示段。
                item = {key: value for key, value in item.items() if key != "block"}
            elif infer_chart_block and found:
                feedback.append(f"图项 {item['id']} 在 {'、'.join(found)} 多处引用 {ref}，请填写实际图注所在的 block。")
            elif found:
                feedback.append(f"项 {item['id']} 指向 {block}，正文中的 {ref} 实际出现在 {'、'.join(found)}。")
            elif item["kind"] == "file" and "missing" not in item:
                feedback.append(f"文件项 {item['id']} 指向 {block}，该块没有 {ref} 的正式引用。"
                                "如按原问独立交文件，省略 block；原问要求正文留空时只给末行交接。")
            elif (block and item["kind"] in ("table", "value", "summary") and ref.startswith("result:")
                  and "missing" not in item and not has_markers):
                feedback.append(f"项 {item['id']} 声明关联正文 {block}，正文没有正式引用标记。"
                                f"将 [{ref}] 放在实际承载该结果的段落，并校对 block。")
        items.append(item)
    return {**candidate, "items": items}, " ".join(feedback)


def prepare_candidate(store, session_id: str, attempt: dict, file_pages: tuple | list = ()) -> dict:
    """展开候选：成块、解析作者引用，核对每个引用的登记身份与可用状态，并列出审核所需的证据。

    作者引用先对应本轮登记的产物；原样读回旧答时沿用旧答里的引用，按其原引用对应到旧产物。
    证据是本轮登记的可用产物，加上候选明确引用的旧产物及其父依赖；只浏览而未引用的旧结果不算。
    候选漏引时只供本轮登记摘要和实际读取证据。
    """
    candidate = attempt["facts"].get("candidate") or {"body": "", "claimed_new": None}
    facts = attempt["facts"]
    late = set(facts.get("late_results") or [])  # 整轮时限用尽后才登记的结果没有正式入口
    own = {item["product_ref"]: item for item in attempt_results(store, session_id, attempt["attempt_id"])
           if item["product_ref"] and item["ref"] not in late}
    carried = dict(facts.get("carried") or {})
    handoff_refs = {item["ref"] for item in candidate.get("items") or [] if item.get("ref")}
    explicit_refs = set(marker_values(candidate["body"], RESULT_REFERENCE))
    requested = explicit_refs.copy()
    requested.update(carried[cite] for cite in set(citations(candidate["body"])) | handoff_refs
                     if cite in carried and cite not in own)
    requested.update(ref for ref in handoff_refs if ref.startswith("result:"))
    prior_answers = published_result_answers(store, session_id, requested - {view["ref"] for view in own.values()})
    published = {ref for answer in prior_answers for ref in answer["products"] if ref in requested}
    prior_aliases = defaultdict(set)
    for original in prior_answers:
        for cite, ref in original["citations"].items():
            if ref in published:
                prior_aliases[cite].add(ref)
    for cite, refs in prior_aliases.items():
        if cite in carried:
            refs.add(carried[cite])
        if len(refs) == 1 and cite not in (facts.get("carried_conflicts") or []):
            carried[cite] = next(iter(refs))
        else:
            carried.pop(cite, None)
    browsed = set(facts.get("browsed_results", facts.get("reused")) or [])
    reused = _reused(store, session_id, sorted(((requested & browsed) | published) - late), own)
    by_ref = {view["ref"]: view for view in reused}
    if any(item["kind"] in PRODUCTS and (explicit_refs or item.get("ref", "").startswith("result:"))
           and (item.get("block") or candidate.get("handoff_version") == 2 and item["kind"] == "chart")
           for item in candidate.get("items") or []):
        # 正文和交接可用同一登记结果的不同写法。沿已知、可读的身份对齐。
        aliases = {view["ref"]: cite for cite, view in own.items() if view["status"] == "available"}
        aliases.update({ref: cite for cite, ref in carried.items() if cite not in own and ref in by_ref})
        candidate, _ = align_handoff(candidate, ref_aliases=aliases)
    body, historical = _result_cites(candidate["body"], own, carried, by_ref)
    seen_pages = facts.get("file_pages", [])
    checked_pages = {_file_page_key(page) for page in file_pages}
    blocks = []
    for index, text in enumerate(_blocks(body)):
        cites = citations(text)
        refs = []
        for cite in cites:
            view = own.get(cite) or by_ref.get(historical.get(cite))
            refs.append(view["ref"] if view is not None else None)
        blocks.append({"id": f"b{index + 1}", "text": text, "cites": cites, "refs": refs,
                       # A result citation does not establish which reads supplied the surrounding prose.
                       **({"file_pages": seen_pages} if seen_pages else {})})
    status = {view["ref"]: view["status"] for view in (*own.values(), *reused)}
    resolve = {cite: ref for cite, ref in historical.items()
               if ref in by_ref and by_ref[ref]["status"] == "available"}
    resolve.update({key: view["ref"] for key, view in own.items()})
    broken = [block["id"] for block in blocks
              if any(ref is None or status[ref] != "available" for ref in block["refs"])]
    lost = [block["id"] for block in blocks if any(_file_page_key(page) not in checked_pages
                                                  for page in block.get("file_pages", []))]
    broken.extend(block_id for block_id in lost if block_id not in broken)
    surviving = [block for block in blocks if block["id"] not in broken]
    cited = {cite for block in surviving for cite in block["cites"]}
    cited_refs = {ref for block in surviving for ref in block["refs"]}
    views = {view["ref"]: view for view in (*own.values(), *reused)}
    items = candidate.get("items")
    if items is not None:
        items = [dict(item) for item in items]
        for item in items:
            if "ref" in item:
                ref = resolve.get(item["ref"], item["ref"])
                if ref in views:
                    item["ref"] = ref
                    actual_kind = views[ref]["kind"]
                    if {item["kind"], actual_kind} == {"value", "summary"}:
                        item["kind"] = actual_kind
    file_gaps = _file_gaps(store, items, views, surviving)
    named = {item["ref"] for item in items or [] if item.get("ref") in views and "missing" not in item
             and item["id"] not in file_gaps}
    standalone = [
        item for item in items or []
        if surviving and item["kind"] in ("table", "value", "summary") and not item.get("block")
        and "missing" not in item and (view := views.get(item.get("ref")))
        and view["status"] == "available" and view["kind"] == item["kind"] and view["ref"] not in cited_refs
    ]
    qualified_file = any(item["kind"] == "file" and item["id"] not in file_gaps for item in items or [])
    summary_only = not (cited_refs or standalone or qualified_file)
    selected = cited_refs | named
    old_business = {ref for ref in (selected & published) if ref in by_ref and by_ref[ref]["kind"] in PRODUCTS}
    verbatim = False
    if old_business and not facts["data_seen"]:
        normalized = _blocks(with_refs(body, resolve))
        for original in prior_answers:
            if old_business <= original["products"]:
                visible = answer_view(store, session_id, original["answer_id"])
                if (old_business <= set(visible["products"])
                        and normalized == _blocks(with_refs(visible["body"], visible["citations"]))):
                    verbatim = True
                    break
    # 本轮登记的产物：被引的（``used`` 记它是否作为审核依据），以及与依据同源、同父结果而可能改变结论的
    evidence = [{"reused": False, "key": key, "view": view, "cited": key in cited,
                 "used": key in cited or summary_only or view["ref"] in named}
                for key, view in own.items() if view["status"] == "available"]
    old = [view for view in reused if view["ref"] in selected and view["status"] == "available"]
    seeds = [item["view"] for item in evidence if item["used"]] + old
    parents = _with_parents(store, session_id, seeds)
    lineage = {member for view in parents if view["status"] == "available"
               for member in (view["ref"], *view["depends"], *view["parents"])}
    evidence = [item for item in evidence if item["used"] or _related(item["view"], lineage)]
    parents = _with_parents(store, session_id, parents + [item["view"] for item in evidence if not item["used"]])
    included = {item["view"]["ref"] for item in evidence}
    for view in parents:  # 当前证据、明确复用的旧产物及其父依赖
        if view["status"] == "available" and view["ref"] not in included:
            evidence.append({"reused": True, "key": view["ref"], "view": view, "cited": view["ref"] in cited_refs})
    for number, item in enumerate(evidence, 1):
        item["number"] = number
        if not item["reused"]:
            item["cites"] = [item["key"]]
        else:  # 旧结果只把候选沿原答引用用到它的那些作者引用归到自己名下
            item["cites"] = [cite for cite, target in historical.items()
                             if item["cited"] and target == item["view"]["ref"]]
        if not item["cites"]:
            cite = next(f"p{index}" for index in range(1, len(resolve) + len(cited) + 2)
                        if f"p{index}" not in resolve and f"p{index}" not in cited)
            resolve[cite] = item["view"]["ref"]
            item["cites"] = [cite]
    exports = [view for view in own.values() if view["kind"] == "export" and view["status"] == "available"]
    return {
        "blocks": blocks, "products": own, "evidence": evidence, "broken_blocks": broken,
        "resolve": resolve, "exports": exports, "items": items, "views": views, "standalone": standalone, "file_gaps": file_gaps,
        "author_basis": candidate.get("input_basis"),
        "file_only": bool(not blocks and items and all(item["kind"] == "file" for item in items)),
        "file_pages": file_pages, "file_pages_lost": bool(lost), "summary_only": summary_only,
        "deliverable": any(view["status"] == "available" for view in own.values()),
        "needs_audit": bool(facts["data_seen"] or (candidate.get("claimed_new") == "new" and not verbatim)
                            or (old_business and items is not None and not verbatim) or standalone
                            or any(cite in own and own[cite]["kind"] in PRODUCTS for block in blocks for cite in block["cites"])),
        "truncated": bool(candidate.get("truncated"))}


def withhold_author(store, prepared: dict) -> None:
    """失权稿件只保可核验的结构化交接，候选原文留内部。"""
    prepared["author_withheld"] = True
    prepared["broken_blocks"] = [block["id"] for block in prepared["blocks"]]
    if prepared["items"] is None:
        return
    blocks = {block["id"]: block["refs"] for block in prepared["blocks"]}
    labels = {"table": "表格", "value": "数值", "summary": "统计摘要", "file": "文件", "text": "正文", "chart": "图表"}
    items = []
    for original in prepared["items"]:
        ref, block, kind = original.get("ref"), original.get("block"), original["kind"]
        item = {**original, "label": labels[kind]}
        if "missing" in item:
            item["missing"] = "所求项未交付。"
        if ref and ref not in prepared["views"]:
            item.pop("ref")
        if kind in ("table", "value", "summary", "file") and block and ref in blocks.get(block, ()):
            item.pop("block")
        items.append(item)
    prepared["items"] = items
    prepared["file_gaps"] = _file_gaps(store, items, prepared["views"], ())


def _result_cites(body: str, own: dict, carried: dict, by_ref: dict) -> tuple[str, dict]:
    """将精确结果身份映射为本轮及已复用的短号。"""
    historical = {cite: ref for cite, ref in carried.items() if cite not in own}
    aliases = {ref: cite for cite, ref in historical.items()}
    aliases.update({view["ref"]: cite for cite, view in own.items()})
    occupied = {*own, *carried, *citations(body)}
    next_id = 1
    for ref in marker_values(body, RESULT_REFERENCE):
        if ref not in aliases:
            while f"p{next_id}" in occupied:
                next_id += 1
            cite = aliases[ref] = f"p{next_id}"
            next_id += 1
            if ref in by_ref:
                historical[cite] = ref
    return replace_markers(body, RESULT_REFERENCE, lambda match: f"[[{aliases[match[1]]}]]"), historical


def _related(view: dict, lineage: set) -> bool:
    """未选入候选的本轮产物，与候选所用证据同源版或同父结果时可能关系到结论。"""
    return bool(({view["ref"], *view["depends"], *view["parents"]}) & lineage)


def _with_parents(store, session_id: str, views: list[dict]) -> list[dict]:
    """明确复用的旧产物及其父结果链：父结果仍在且属于本会话的才列入。"""
    found = {view["ref"]: view for view in views}
    pending = [parent for view in views if view["status"] == "available" for parent in view["parents"]]
    while pending:
        ref = pending.pop()
        if ref in found:
            continue
        try:
            view = read_ref(store, session_id, ref, load=False)
        except KratosError:
            continue
        found[ref] = view
        if view["status"] == "available":
            pending.extend(view["parents"])
    return list(found.values())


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

    表在已绑定的证据范围内给实际读过的行页和确定性摘要。来源说明按本次采用的修订给出。
    """
    evidence, numbers = [], {}
    result_pages = attempt["facts"].get("result_pages", [])
    standalone_refs = {item["ref"] for item in prepared["standalone"]}
    sources = source_refs(store, {dep for item in prepared["evidence"] for dep in item["view"]["depends"]})
    for item in prepared["evidence"]:
        view, meta = item["view"], item["view"]["meta"]
        for cite in item["cites"]:
            numbers[cite] = f"E{item['number']}"
        entry = {"id": f"E{item['number']}", "ref": view["ref"], "kind": view["kind"], "cited": item["cited"],
                 "title": meta.get("title") or meta.get("label") or view["ref"],
                 "sources": [sources[dep] for dep in view["depends"] if dep in sources], "parents": list(view["parents"])}
        if item["reused"]:
            entry["reused"] = "此前已发布的结果，本轮按原身份读回" if item["cited"] else "所复用旧结果的父依据"
        if prepared["summary_only"]:
            entry["summary_only"] = True
        if view["kind"] == "table":
            pages = [page for page in result_pages if page["ref"] == view["ref"]]
            if prepared["summary_only"]:
                pages = _read_result_pages(store, session_id, view["ref"], pages)
                evidence.append({**entry, "columns": view["columns"], "row_count": view["row_count"],
                                 "scope": view["scope"], **({"pages": pages} if pages else {})})
            else:
                evidence.append({**entry, **_table_evidence(
                    store, session_id, view, pages, item["cited"] or view["ref"] in standalone_refs)})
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
        elif view["kind"] == "export":
            entry.update(parent_ref=meta["parent_ref"], formats=list(meta["formats"].values()))
            evidence.append(entry)
    evidence += _preview_evidence(store, session_id, attempt, len(evidence))  # 据来源预览作答时，审核要能核对那些行值
    for page in prepared["file_pages"]:
        refs = source_refs(store, file_page_sources(store, session_id, page["ref"]))
        sources.update(refs)
        evidence.append({"id": f"E{len(evidence) + 1}", "kind": "file_page", "cited": False,
                         "title": page["path"], "sources": list(refs.values()),
                         **{key: page[key] for key in ("ref", "sha256", "offset", "end_offset", "content")}})
    candidate = [{"id": block["id"], "text": replace_citations(block["text"], lambda m: f"[{numbers.get(m.group(1), '?')}]")}
                 for block in prepared["blocks"] if block["id"] not in prepared["broken_blocks"]]
    candidate.extend({"id": f"b{index}", "text": item["label"],
                      "file": {key: item[key] for key in ("id", "ref", "format", "missing") if key in item}}
                     for index, item in _file_subjects(prepared))
    candidate.extend({"id": f"b{index}", "text": item["label"],
                      "result": {key: item[key] for key in ("id", "ref", "kind")}}
                     for index, item in _result_subjects(prepared))
    # 来源概况只给证据实际依赖的源版，以及本轮读过详情、据此作答的来源
    relevant = set(sources) | set(attempt["facts"].get("inspected") or [])
    executions = [read_execution(store, execution_id) for execution_id in dict.fromkeys(
        item["view"]["execution_id"] for item in prepared["evidence"])]
    adopted = execution_revisions(executions)
    for source_id, revision in (attempt["facts"].get("descriptions") or {}).items():
        adopted.setdefault(source_id, {revision: []})  # 没有计算结果回指的来源按本次读到的修订
    views = {item["view"]["ref"]: item["view"] for item in prepared["evidence"]}
    summaries = source_summaries(store, session_id, relevant, adopted, result_refs=views)
    tables = {view["execution_id"]: view for view in views.values() if view["kind"] == "table"}
    authorized_refs = {item["ref"] for item in summaries if "source_id" not in item}
    authorized_inherited = {item["source_id"] for item in summaries if "source_id" in item}
    readable_sources = {source_id: ref for source_id, ref in sources.items()
                        if ref in authorized_refs or source_id in authorized_inherited}
    execution_details = []
    for execution in executions:
        details = _execution_limits(execution)
        table = tables.get(execution["execution_id"])
        if table is not None:
            coverage = execution_coverage(execution, table, views, readable_sources)
            if coverage is not None:
                details["coverage"] = coverage
        execution_details.append(details)
    items = prepared["items"]
    if prepared["file_gaps"]:
        items = [({**{key: value for key, value in item.items() if key != "ref"},
                   "missing": prepared["file_gaps"][item["id"]]} if item["id"] in prepared["file_gaps"] else item)
                 for item in items]
    basis = {"question": attempt["question"], "candidate": candidate, "evidence": evidence, "citations": numbers,
             "items": items, "claim": (attempt["facts"].get("candidate") or {}).get("claimed_new"),
             **({"revisions": attempt["facts"]["revisions"]} if attempt["facts"].get("revisions") else {}),
             **({"sources": summaries} if summaries else {}),
             **({"executions": execution_details} if execution_details else {}),
             **({"parameter_rejections": attempt["facts"]["parameter_rejections"]}
                if attempt["facts"].get("parameter_rejections") else {}),
             **({"input_failures": list(attempt["facts"]["input_failures"].values())}
                if attempt["facts"].get("input_failures") else {}),
             **({"confirmation": _confirmation(attempt)} if attempt["facts"].get("resume") else {})}
    return [{"role": "system", "content": REVIEW_SYSTEM},
            {"role": "user", "content": json.dumps(basis, ensure_ascii=False)}]


def _read_result_pages(store, session_id: str, ref: str, recorded: list[dict]) -> list[dict]:
    if not recorded:
        return []
    try:
        rows = read_members(store, session_id, ref)["rows"]
    except KratosError:
        return []
    pages = []
    for fact in recorded:
        start, limit = fact["offset"], fact["limit"]
        end = None if limit is None else start + limit
        pages.append({"offset": start, "rows": rows[start:end]})
    return pages


def _preview_evidence(store, session_id: str, attempt: dict, number: int) -> list[dict]:
    """本轮模型实际读到的来源预览行，作为审核证据：按读到的位置从当前仍可读的来源取行。

    预览行没有登记的结果身份，候选也无从引用它们；不取历史回包原文，来源已撤销读取时这里自然取不到。
    """
    found = []
    for page in attempt["facts"].get("previews") or []:
        offset = page.get("offset", 0)
        try:
            preview = source_preview(store, session_id, page["source_id"], page["limit"], offset)
        except KratosError:
            continue
        number += 1
        found.append({"id": f"E{number}", "kind": "preview", "cited": False, "title": f"{preview['name']} 的来源预览",
                      "sources": [preview["ref"]], "parents": [], "columns": preview["columns"], "rows": preview["rows"],
                      "row_count": preview["row_count"], "offset": offset})
    return found


def _table_evidence(store, session_id: str, view: dict, recorded: list[dict], cited: bool) -> dict:
    """相关小表给全量，其余按实际读取范围、被引首部和数值最值行供给。"""
    full = read_members(store, session_id, view["ref"])
    columns, rows = full["columns"], full["rows"]
    head = set(range(min(AUDIT_ROWS, len(rows)))) if cited or len(rows) <= AUDIT_ROWS else set()
    read = set()
    for fact in recorded:
        start, limit = fact["offset"], fact["limit"]
        end = len(rows) if limit is None else min(len(rows), start + limit)
        read.update(range(start, end))
    read.difference_update(head)
    profile, extreme_rows = _table_profile(columns, rows)
    extremes = sorted(extreme_rows - head - read)[:EXTREME_ROWS]
    page = sorted(head | read | set(extremes))
    omitted = max(view["row_count"] - len(page), 0)
    return {"columns": columns, "row_count": view["row_count"], "scope": view.get("scope"),
            "profile": profile,
            "rows": [dict(zip(columns, rows[index])) for index in page],
            "sampled": {"head": len(head), "read": len(read), "extremes": len(extremes)},
            "omitted": omitted, **({"row_offsets": page} if omitted else {})}


def _table_profile(columns: list[str], rows: list[list]) -> tuple[dict, set[int]]:
    """一次统计各列非空数、纯数值列范围，以及最值首次出现的行。"""
    profile, extremes = {}, set()
    for index, column in enumerate(columns):
        non_null, numeric = 0, 0
        low, high = None, None
        for position, row in enumerate(rows):
            cell = row[index]
            non_null += cell is not None
            if type(cell) in (int, float):
                numeric += 1
                if low is None or cell < low[0]:
                    low = (cell, position)
                if high is None or cell > high[0]:
                    high = (cell, position)
        profile[column] = {"non_null": non_null}
        if low is not None and high is not None:
            if numeric == non_null:
                profile[column].update(min=low[0], max=high[0])
            if low[0] != high[0]:
                extremes.update((low[1], high[1]))
    return profile, extremes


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
    labels = {(question["id"], option["id"]): option["label"]
              for question in resume["questions"] for option in question["options"]}
    replies = [{**item, "choice": labels[item["id"], item["option_id"]]} if "option_id" in item else item
               for item in resume["reply"]["answers"]]
    confirmation = {"card_id": resume["card_id"], "questions": resume["questions"], "reply": replies}
    if resume.get("bindings"):
        confirmation["sources"] = [binding["ref"] for binding in resume["bindings"]]
    if resume.get("kind") == "superseded":
        confirmation["note"] = "卡绑定的来源已换到当前版本，用户选择按当前版本继续"
    return confirmation


def parse_verdict(text: str) -> dict | None:
    """取回复里的一个 JSON 对象并核形状；没有可解析的完整裁决时返回 None。

    可用裁决与审核合同同一口径：``verdicts`` 是逐块的裁决列表，每项有块 id、已知动作（keep／limit／remove）
    和非空理由，limit 另带非空的改写正文；``missing`` 是显式给出的缺项文本列表，无缺项为空列表。
    """
    start = text.find("{")
    if start < 0:
        return None
    try:
        verdict, _ = json.JSONDecoder().raw_decode(text[start:])
    except ValueError:
        return None
    return verdict if _shaped(verdict) else None


def _shaped(verdict) -> bool:
    def usable(item) -> bool:
        if (not isinstance(item, dict) or set(item) - {"id", "action", "reason", "text"}
                or not isinstance(item.get("id"), str) or not item["id"].strip()):
            return False
        if item.get("action") not in ACTIONS or not isinstance(item.get("reason"), str) or not item["reason"].strip():
            return False
        if not isinstance(item.get("text", ""), str):
            return False
        return item["action"] != "limit" or bool(item["text"].strip())

    if (not isinstance(verdict, dict) or set(verdict) - {"verdicts", "missing"}
            or not isinstance(verdict.get("verdicts"), list)):
        return False
    if not all(usable(item) for item in verdict["verdicts"]):
        return False
    ruled = [_key(item["id"]) for item in verdict["verdicts"]]
    if len(set(ruled)) != len(ruled):  # 每块一个裁决：同一块出现两次不是可用裁决，不静默取后一条
        return False
    missing = verdict.get("missing")
    return isinstance(missing, list) and all(isinstance(note, str) and note.strip() for note in missing)


def _key(block_id: str) -> str:
    return block_id.strip().lower().lstrip("b")


def _file_gaps(store, items, views, surviving) -> dict:
    visible = {block["id"]: block for block in surviving}
    gaps = {}
    for item in items or []:
        if item["kind"] == "file":
            available, reason = _item_coverage(store, item, views.get(item.get("ref")), visible.get(item.get("block")), ())
            if not available:
                gaps[item["id"]] = reason
    return gaps


def _file_subjects(prepared: dict):
    files = (item for item in prepared["items"] or [] if item["kind"] == "file")
    return ((index, item) for index, item in enumerate(files, len(prepared["blocks"]) + 1)
            if item["id"] not in prepared["file_gaps"])


def _result_subjects(prepared: dict):
    first = len(prepared["blocks"]) + sum(item["kind"] == "file" for item in prepared["items"] or []) + 1
    return enumerate(prepared["standalone"], first)


def has_review_subjects(prepared: dict) -> bool:
    """Require a surviving candidate, including a separately eligible file or result."""
    return bool(next(_file_subjects(prepared), None) or prepared["standalone"] or any(
        block["id"] not in prepared["broken_blocks"] for block in prepared["blocks"]))


def apply_verdict(prepared: dict, verdict: dict) -> dict | None:
    """把裁决映射回实际引用。坏引用只扣留依赖它的块；有任何块缺裁决时整体视为不可用。"""
    rulings = {_key(item["id"]): item for item in verdict["verdicts"]}
    back = {f"[E{item['number']}]": f"[[{item['cites'][0]}]]" for item in prepared["evidence"] if item["cites"]}
    kept, withheld = [], []
    gaps = [note[:300] for note in verdict.get("missing") or [] if note.strip()]
    files = {}
    for index, item in _file_subjects(prepared):
        ruling = rulings.get(str(index))
        if not ruling or ruling["action"] == "limit":
            files[item["id"]] = FILE_REVIEW_GAP
        else:
            files[item["id"]] = None if ruling["action"] == "keep" else ruling["reason"][:300]
    results = {}
    for index, item in _result_subjects(prepared):
        ruling = rulings.get(str(index))
        results[item["id"]] = (
            None if ruling and ruling["action"] == "keep"
            else ruling["reason"][:300] if ruling and ruling["reason"].strip()
            else "本次审核未明确保留该登记结果。"
        )
    for block in prepared["blocks"]:
        if block["id"] in prepared["broken_blocks"]:  # 坏引用块不送审，按实际原因扣留，不需要裁决
            withheld.append({"id": block["id"], "reason": UNREADABLE})
            continue
        ruling = rulings.get(block["id"][1:])
        if ruling is None:
            return None
        action, reason = ruling["action"].strip().lower(), ruling["reason"][:300]
        if action == "limit":
            limited = _restore(ruling["text"].strip(), back)
            if limited:
                cites = citations(limited)  # 改写后的正文以它自己仍成立的引用为准
                block = {**block, "text": limited, "cites": cites,
                         "refs": [prepared["resolve"][p] for p in cites if p in prepared["resolve"]]}
            else:
                action = "remove"
        if action in ("keep", "limit"):
            kept.append({**block, "action": action})
        else:
            withheld.append({"id": block["id"], "reason": reason})
    return {"blocks": kept, "withheld": withheld, "gaps": gaps[:20], "file_rulings": files, "result_rulings": results}


def _restore(text: str, back: dict) -> str:
    """审核改写里的证据短号换回作者引用或实际结果引用；不成立的作者引用不留标记。"""
    allowed = set(back.values())
    text = replace_citations(text, lambda m: m.group(0) if m.group(0) in allowed else "")
    return replace_markers(text, EVIDENCE_REF, lambda m: back.get(m.group(0), ""))


def direct_delivery(prepared: dict) -> dict:
    """直答：不经审核，但引用不存在的块同样不进正式答复。"""
    kept = [{**block, "refs": [ref for ref in block["refs"] if ref], "action": "keep"}
            for block in prepared["blocks"] if block["id"] not in prepared["broken_blocks"]]
    withheld = [{"id": block_id, "reason": UNREADABLE} for block_id in prepared["broken_blocks"]]
    return {"blocks": kept, "withheld": withheld, "gaps": []}


def product_only(prepared: dict, note: str) -> dict:
    """开放正文留内部，只交本次尝试已登记且当前可读的产物：审核不可用或硬停时的有限交付。"""
    return {"blocks": [], "withheld": [{"id": block["id"], "reason": note} for block in prepared["blocks"]],
            "gaps": [], "note": note}


def compose(store, delivery: dict, prepared: dict, status: str, review: dict) -> dict:
    """可提交组成：保留块、它们实际引用的产物、具名缺项与已知扣留。"""
    reviewed = status == "complete" and review["state"] == "passed"
    blocks = delivery["blocks"]
    result_rulings = delivery.get("result_rulings", {}) if reviewed else {}
    withheld_results = {item["ref"] for item in prepared["standalone"] if result_rulings.get(item["id"])}
    blocks = [_without_refs(block, withheld_results) for block in blocks]
    own = [view["ref"] for view in prepared["products"].values()
           if view["status"] == "available" and view["ref"] not in withheld_results
           and view["kind"] != "export" and (not reviewed or view["kind"] != "chart")]
    notes = [delivery["note"]] if delivery.get("note") else []
    refs = list(dict.fromkeys(ref for block in blocks for ref in block["refs"]))
    items = prepared["items"]
    optional_blocks = {item.get("block") for item in items or [] if not item["required"]}
    required_blocks = {item.get("block") for item in items or [] if item["required"]}
    withheld = [part for part in delivery["withheld"] if part["id"] not in optional_blocks - required_blocks]
    if blocks:
        if withheld:
            notes.append(f"（有 {len(withheld)} 段内容经核对未保留。）")
    elif not prepared["file_only"] and (items is None or status != "complete" or reviewed):
        refs = own  # 没有正文可交时，本次尝试登记且仍可读的产物仍可独立交付
        if withheld and not notes:
            notes = ["答复正文经核对未保留。"]
    if prepared["file_pages_lost"]:
        notes.append(FILE_PAGE_GAP)
    if prepared.get("author_withheld"):
        notes.append(AUDIT_BASIS_LOST)
        review = {**review, "author_withheld": True}
    if prepared.get("author_basis"):
        review = {**review, "author_basis": prepared["author_basis"]}
    gaps = list(delivery["gaps"])
    verified = []
    if items is not None:
        by_block = {block["id"]: block for block in blocks}
        for item in items:
            ref = item.get("ref")
            view = prepared["views"].get(ref)
            block = by_block.get(item.get("block"))
            refusal = prepared["file_gaps"].get(item["id"])
            standalone_approved = item["id"] in result_rulings and result_rulings[item["id"]] is None
            if item["kind"] == "file":
                if reviewed:
                    refusal = refusal or delivery["file_rulings"][item["id"]]
                elif status != "complete" and not refusal:
                    refusal = FILE_REVIEW_GAP
            elif reviewed:
                refusal = result_rulings.get(item["id"])
            fulfilled, reason = ((False, refusal) if refusal else
                                 _item_coverage(store, item, view, block, refs, standalone_approved=standalone_approved))
            if fulfilled and ref and ref not in refs:
                refs.append(ref)
            if not fulfilled and item["required"]:
                gap = item.get("missing") or reason
                # 文件裁决已绑定具体文件项。旧回包若原样重复该裁决，只展示一份。
                if refusal and refusal == gap:
                    gaps = [note for note in gaps if note != refusal]
                gaps.append(f"{item['label']} · {gap}")
            # 只发布经过身份核验的引用；未交付的项保标签与原因。
            shown = {key: value for key, value in item.items() if key not in ("missing", "ref", "block")}
            if fulfilled:
                shown.update({key: item[key] for key in ("ref", "block") if key in item})
            elif item["required"]:
                shown["missing"] = item.get("missing") or reason
            verified.append({**shown, "state": "delivered" if fulfilled else "missing"})
    published_files = {item["ref"] for item in verified if item["kind"] == "file" and item["state"] == "delivered"}
    withheld_exports = {ref for ref, view in prepared["views"].items()
                        if view["kind"] == "export" and ref not in published_files}
    if items is None and (withheld_exports.intersection(refs) or (not blocks and prepared["exports"])):
        notes.append(FILE_HANDOFF_GAP)
    if withheld_exports.intersection(refs):
        refs = [ref for ref in refs if ref not in withheld_exports]
        blocks = [_without_refs(block, withheld_exports) for block in blocks]
    if reviewed:
        scoped = {item.get("ref") for item in items or [] if item["kind"] == "file"}
        review = {**review, "file_scoped_refs": sorted(scoped & prepared["views"].keys()), "note_digests": []}
    if gaps:
        gap_note = "未完成项：\n" + "\n".join(f"- {gap}" for gap in dict.fromkeys(gaps))
        notes.append(gap_note)
        if reviewed:
            review["note_digests"].append(review_note_digest(gap_note))
    delivered = bool(refs or (blocks and (items is None or not gaps))
                     or any(item["state"] == "delivered" for item in verified))
    coverage = "none"
    if delivered:
        reviewed_complete = reviewed and not gaps and not prepared["file_pages_lost"] and any(
            item["required"] and item["state"] == "delivered" for item in verified)
        if reviewed_complete:
            coverage = "full"
        elif withheld or notes:
            coverage = "partial"
        elif items is None:
            coverage = "unknown"
        else:
            coverage = "full"
    return {"blocks": blocks, "notes": notes, "products": refs, "status": status,
            "delivery": coverage, "review": review, "delivery_items": verified}


def _without_refs(block, excluded):
    if not excluded.intersection(block["refs"]):
        return block
    retained = [(cite, ref) for cite, ref in zip(block["cites"], block["refs"], strict=True) if ref not in excluded]
    cites = {cite for cite, _ in retained}
    return {**block, "cites": [cite for cite, _ in retained], "refs": [ref for _, ref in retained],
            "text": replace_citations(block["text"], lambda m: m.group() if m.group(1) in cites else "")}


def _item_coverage(store, item, view, block, refs, *, standalone_approved=False):
    """核终稿声明与实际保留的块、登记品、图种和文件，不解释自然语言标签。"""
    kind = item["kind"]
    if "missing" in item:
        return False, item["missing"]
    if kind == "text":
        return bool(block), "所关联的正文未交付。"
    if view is None or view["status"] != "available":
        return False, view["reason"] if view and view["reason"] else "没有当前可读的登记结果。"
    ref = view["ref"]
    if kind == "chart":
        if view["kind"] != kind or (item.get("chart_kind") and item["chart_kind"] != view["meta"]["chart"]["kind"]):
            return False, "实际登记图与所求图种不符。"
        if not block or ref not in block["refs"]:
            return False, "对应正文块未交付该图的正式引用。"
    elif item.get("block") and (not block or ref not in block["refs"]):
        return False, "对应正文块未交付该结果的正式引用。"
    if kind == "file":
        file = next((file for file in result_files(store, view) if file["format"] == item["format"]), None)
        if not file or file["status"] != "available":
            return False, file.get("error", "所求文件当前不可下载。") if file else "结果未提供所求文件格式。"
    elif kind != view["kind"]:
        return False, "实际登记结果类型与所求不符。"
    if ref not in refs and kind != "file" and not standalone_approved:
        return False, "正式答复未保留该结果。"
    return True, ""


def resolve_delivery(store, session_id: str, composed: dict) -> tuple[dict, list[str]]:
    """提交前按同次审核收窄不可读产物，返回保留范围所依赖的来源版。"""
    views, files, pages = {}, {}, {}

    def view_for(ref):
        if ref not in views:
            try:
                views[ref] = read_ref(store, session_id, ref, load=False)
            except KratosError:
                views[ref] = {"status": "missing"}
        return views[ref]

    def usable(ref):
        return view_for(ref)["status"] == "available"

    def page_usable(page):
        key = (page["ref"], page["sha256"])
        if key not in pages:
            pages[key] = file_page_available(store, session_id, page)
        return pages[key]

    refs = [ref for ref in composed["products"] if usable(ref)]
    blocks = readable_blocks(composed["blocks"], composed["products"], usable)
    review_scope = answer_sources(store, session_id, composed, page_usable)
    review_visible = review_scope is not None
    blocks, notes = retained_review_content(blocks, composed["notes"], composed["review"], review_visible)
    with_files = [block for block in blocks if all(page_usable(page) for page in block.get("file_pages", []))]
    if len(with_files) != len(blocks):
        notes = [FILE_PAGE_GAP]
    if not review_visible:
        notes = notes if AUDIT_BASIS_LOST in notes else [*notes, AUDIT_BASIS_LOST]
    surviving = {block["id"] for block in with_files}
    items, lost_exports, file_gaps = [], set(), []
    for original in composed["delivery_items"]:
        item = visible_delivery_item(original, refs, surviving, review_visible)
        if item is None:
            continue
        ref = item.get("ref")
        if ref and item["kind"] == "file" and item["state"] == "delivered":
            if ref not in files:
                files[ref] = {file["format"]: file for file in result_files(store, views[ref])}
            file = files[ref].get(item["format"], {})
            if file.get("status") != "available":
                reason = file.get("error") or "所求文件当前不可下载。"
                if item["required"]:
                    file_gaps.append(f"{item['label']} · {reason}")
                if views[ref]["kind"] == "export":
                    lost_exports.add(ref)
                item = {**{key: value for key, value in item.items() if key not in ("ref", "block")},
                        "state": "missing", "missing": reason}
        items.append(item)
    lost_exports -= {item["ref"] for item in items if item["kind"] == "file" and item["state"] == "delivered"}
    if lost_exports:
        refs = [ref for ref in refs if ref not in lost_exports]
        with_files = [block for block in with_files if not lost_exports.intersection(block["refs"])]
        surviving = {block["id"] for block in with_files}
        items = [visible for item in items
                 if (visible := visible_delivery_item(item, refs, surviving, review_visible)) is not None]
    content_lost = len(with_files) != len(composed["blocks"]) or len(refs) != len(composed["products"])
    if content_lost:
        note = "部分结果或其依赖当前已不可读，相应内容未提供。"
        notes = notes if note in notes else notes + [note]
    if file_gaps:
        notes = notes + ["未完成项：\n" + "\n".join(f"- {gap}" for gap in file_gaps)]
    if content_lost or file_gaps or not review_visible:
        remaining = bool(with_files or refs or any(item["state"] == "delivered" for item in items))
        delivery = delivery_after_loss(composed["delivery"], composed["delivery_items"], items, remaining)
        composed = {**composed, "delivery": delivery}

    sources, seen, pending = review_scope or set(), set(), list(refs)
    while pending:
        ref = pending.pop()
        if ref in seen:
            continue
        seen.add(ref)
        view = view_for(ref)
        pending.extend(view.get("parents", ()))
        sources.update(view.get("depends", ()))
    for file_ref in {page["ref"] for block in with_files for page in block.get("file_pages", [])}:
        sources.update(file_page_sources(store, session_id, file_ref))
    return {**composed, "products": refs, "blocks": with_files, "notes": notes, "delivery_items": items}, sorted(sources)
