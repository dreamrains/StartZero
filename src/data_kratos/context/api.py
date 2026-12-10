"""用规范历史、有效修订和授权数据构造模型工作视图。视图是读取投影，不改持久事实。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

from data_kratos.context import _prefix
from data_kratos.contracts.codec import compact
from data_kratos.contracts.errors import Invalid, KratosError, Unavailable
from data_kratos.evidence.read_api import RESUME_PREFIX, authorized_history, request_answer_view, session_answers
from data_kratos.sources.read_api import check_read_access, list_sources
from data_kratos.storage.api import read_history, session_cards

__all__ = ["build_model_view", "model_view", "history_segment", "system_prompt", "prompt_sections", "with_notices", "parse_candidate",
           "history_prefix_view", "save_prefix_index",
           "CLAIM_NONE", "CLAIM_NEW", "NOTICE_PREFIX"]

CLAIM_NONE = "<!--claims:none-->"
CLAIM_NEW = "<!--claims:new-->"
HANDOFF = "<!--handoff:"
NOTICE_PREFIX = "[系统提示] "
CONVERGED_ROWS = 10
HISTORY_PREFIX = "history:"
HISTORY_SNIPPET_CHARS = 160
HISTORY_PAGE_CHARS = 2000

_GOAL = "- 纯咨询、例题和先看方案可直答；方案写字段、粒度、窗口、步骤和限制。附件本身不触发分析。混合请求分别回答咨询和明确要求执行的部分。"
_DEPTH = "- 新业务值、比较、表和图用 run_analysis 计算登记。可并读独立来源详情和方法版本签名；只有错误或改口径时重算。保已核单位，缺值不能推断偏差方向。"
_FINISH = "- Markdown 先交结果与口径。表图用回包的 [[p1]] 式 product_ref。图引用放图题或图注旁，写实际依据、适用条件和反证。指定图种必交，主动图按价值，纯表与撤回按最后要求。"

_RULES = """你是本机的数据分析助手，为用户读取已授权的表并作答。

- Answer in the language requested by the user, or the current question's language. For an English question over Chinese data, write English. Keep source field names. Use the same answer language for questions, options, charts and gaps; tools and system notices do not set it.
{goal}
{depth}
- 用 inspect(kind="answer", ref=...) 读旧答。原样读回只复制原正文及引用，不加前言、标题或解释，claim 为 none。改写具体业务内容（含翻译）保原值、口径和产物，零重算，claim 为 new。只导出用 run_analysis(mode="export") 绑定原表和 formats，交文件或失败原因。
- 用户可裁定且会影响结果的歧义，用 ask_user 默认只问一题，给影响、不同选项和精确 subjects。先做独立项。口径明确直接执行，技术问题自行处理。
{finish}"""

_STANDARD_HANDOFF = """- 单独在最后一行给交接，例如 <!--handoff:{"claim":"new","items":[{"id":"trend","label":"每日订单","kind":"chart","required":true,"block":"b1","ref":"p2","chart_kind":"line"}]}-->。
- 新写或改写具体业务主张用 claim=new。纯咨询用 none，假设数字仍属咨询。items 按最后有效所求与补充列，撤回项退出。id 唯一，label 具体，required 区分必交与可选。
- 表、值、摘要、独立文件填精确 ref，kind 沿实际回包。文字填 block，图填 ref、关联 block 和 chart_kind。按空行分块，从 b1 起，代码围栏内不切。文件填 format（csv、xlsx、json、html）。无登记产物填 missing 及原因。
- 只要文件并要求留空正文时只给末行，例如 <!--handoff:{"claim":"none","items":[{"id":"csv","label":"原表 CSV","kind":"file","required":true,"ref":"p1","format":"csv"}]}-->。
- 纯咨询保解释正文并交文字项，例如 <!--handoff:{"claim":"none","items":[{"id":"explanation","label":"概念解释","kind":"text","required":true,"block":"b1"}]}-->。"""


_COMPACT_HANDOFF = """- 最后一行给交接，例如 <!--handoff:{"version":2,"claim":"new","items":[{"label":"每日订单","kind":"chart","required":true,"ref":"p2","chart_kind":"line"}]}-->。宿主分配项号，items 不填 id。
- 新写或改写具体业务主张用 claim=new。纯咨询和假设用 none。只列仍有效的所求项，给具体 label 和 required，撤回项退出。
- kind 表达所求项类型。表、值、摘要、图和文件用确切 ref，图保所求 chart_kind，文件保所求 format。图注唯一引用时可省 block，多处引用需明确关联段。文字项填 block。按空行分块，从 b1 起，代码围栏内不切。
- 未交项填 missing 和具体原因。只要文件并要求正文留空时只给末行，例如 <!--handoff:{"version":2,"claim":"none","items":[{"label":"原表 CSV","kind":"file","required":true,"ref":"p1","format":"csv"}]}-->。
- 纯咨询仍写解释正文并提交文字项，例如 <!--handoff:{"version":2,"claim":"none","items":[{"label":"概念解释","kind":"text","required":true,"block":"b1"}]}-->。"""


def system_prompt(*, compact_handoff: bool = False, goal_first: bool = False) -> str:
    goal, depth, finish = _GOAL, _DEPTH, _FINISH
    if goal_first:
        goal = ("- 先按用户当前要求确定要交的内容和深度。问概念、举例或先看方案就解释或写方案"
                "（字段、粒度、窗口、步骤和限制），有附件也一样。混合请求分别交解释和明确要求的实际结果。")
        depth = ("- 把已明确的业务要求做到可交付：用 run_analysis 核实并登记需要的值、比较、表和图。"
                 "可并读独立来源详情和方法签名。只有错误或改口径才重算。保已核单位，缺值不能证明偏差方向。")
        finish = ("- 交齐有效所求，Markdown 先给结果和口径；未能完成的项写明实际差距。"
                  "用回包的 [[p1]] 式 product_ref 关联表图，图引用紧邻图题或图注。"
                  "保实际依据、适用条件与反证。交指定图种，主动图按价值，纯表和撤回按最后要求。")
    handoff = _COMPACT_HANDOFF if compact_handoff else _STANDARD_HANDOFF
    return _RULES.format(goal=goal, depth=depth, finish=finish) + "\n" + handoff


def prompt_sections(prompt: str) -> tuple[str, str | None, int | None]:
    """按实发系统消息识别现有两种交接段。"""
    for version, handoff in ((1, _STANDARD_HANDOFF), (2, _COMPACT_HANDOFF)):
        prefix, delimiter, tail = prompt.rpartition("\n" + handoff)
        if delimiter and not tail:
            return prefix, handoff, version
    return prompt, None, None


def build_model_view(app, session_id: str, attempt: dict) -> dict:
    """本轮的系统内容与当前消息：原问，或确认后的用户答复。

    当前消息进入规范历史；可读来源、可读回答复等待答概况不写进历史，由每次派发的 ``model_view`` 按当时权限渲染。
    确认后恢复的尝试以用户的确认答复为当前消息，原问已在历史里。
    """
    resume = attempt["facts"].get("resume")
    return {"system": system_prompt(),
            "current": {"role": "user", "content": resume_text(resume) if resume else attempt["question"]}}


def model_view(app, session_id: str, current_seq: int, converge: bool = False) -> list[dict]:
    """一次派发的消息：当前授权下的规范历史投影，当前消息带上此刻可读的来源、可读回的答复与待答的卡。

    ``converge`` 是基础收敛：近期活动窗口之前已闭合的长回包改为真实预览加原引用，工具调用及其对应返回仍成对。
    最近几次按需读取属于当前工作，原样保留——模型正是要读这些行。
    """
    raw = read_history(app.store, session_id)
    history = authorized_history(app.store, session_id, raw)
    return _model_messages(history, current_seq, _history_notes(app, session_id, raw, history), converge)


def _history_notes(app, session_id: str, raw: list[dict], visible: list[dict]) -> str:
    narrowed = {row["request_id"] for recorded, row in zip(raw, visible, strict=True)
                if row["formal"] and recorded["message"]["content"] != row["message"]["content"]}
    return context_notes(app, session_id, narrowed=narrowed)


def _model_messages(history: list[dict], current_seq: int, notes: str, converge: bool) -> list[dict]:
    recent = _recent(history) if converge else set()
    view = []
    for row in history:
        message = row["message"]
        if converge and message.get("role") == "tool" and row["seq"] not in recent:
            message = _shortened(message)
        if row["seq"] == current_seq:
            message = {**message, "content": message["content"] + notes}
        view.append(message)
    return view


@dataclass(frozen=True)
class PrefixView:
    original: list[dict]
    baseline: list[dict]
    cut: int
    locator: dict | None
    range_locator: dict | None
    index: dict | None
    index_change: str | None
    snapshot: str
    saved: tuple[str, str] | None
    paired: bool


def history_prefix_view(app, session_id: str, current_seq: int) -> PrefixView:
    """Reconstruct a candidate and its proof from the current authorized canonical history."""
    raw = read_history(app.store, session_id)
    rows = authorized_history(app.store, session_id, raw)
    notes = _history_notes(app, session_id, raw, rows)
    original = _model_messages(rows, current_seq, notes, converge=False)
    baseline = _model_messages(rows, current_seq, notes, converge=True)
    paired = _prefix.closed_tool_pairs(raw)
    cut, index = _prefix.build(app.store, session_id, current_seq, raw, rows) if paired else (0, None)
    saved = _prefix.read(app.store, session_id)
    change = _prefix.stored_change(saved, index) if index else None
    snapshot = _prefix.fingerprint({"history": raw, "authorized": original, "index": index})
    return PrefixView(original, baseline, cut, _prefix.render(index) if index else None,
                      _prefix.render(index, minimal=True) if index else None, index, change, snapshot, saved, paired)


def save_prefix_index(app, session_id: str, index: dict) -> tuple[str, str]:
    return _prefix.save(app.store, session_id, index)


def history_segment(store, session_id: str, *, ref=None, query=None, limit=None, offset=0, max_chars=None) -> dict:
    """定位本会话的原始用户消息，或按位置分页读原话与已保存答复。"""
    if type(offset) is not int or offset < 0:
        raise Invalid("历史 offset 须为非负整数", ["offset"])
    if ref is None:
        if not isinstance(query, str) or not query.strip() or len(query) > HISTORY_SNIPPET_CHARS:
            raise Invalid("历史 query 须为 1–160 字符的原文查找词", ["query"])
        if max_chars is not None or (limit is not None and (type(limit) is not int or not 1 <= limit <= 10)):
            raise Invalid("历史候选 limit 须为 1–10，max_chars 仅用于精确分页")
        return _history_search(store, session_id, query.strip(), offset, 5 if limit is None else limit)
    position = ref.removeprefix(HISTORY_PREFIX) if isinstance(ref, str) and ref.startswith(HISTORY_PREFIX) else ""
    if not position.isascii() or not position.isdecimal() or len(position) > 18 or position.startswith("0"):
        raise Invalid("历史 ref 须为 history:<消息位置>", ["ref"])
    if query is not None or limit is not None:
        raise Invalid("按历史 ref 补读时只指定 offset 和 max_chars")
    size = HISTORY_PAGE_CHARS if max_chars is None else max_chars
    if type(size) is not int or not 1 <= size <= HISTORY_PAGE_CHARS:
        raise Invalid("历史 max_chars 须为 1–2000", ["max_chars"])
    seq = int(position)
    row = next(iter(read_history(store, session_id, after_seq=seq - 1, limit=1)), None)
    if not row or row["seq"] != seq:
        raise Unavailable("当前会话没有该历史消息")
    original = row["message"]
    linked = {}
    if _original_question(row):
        text = original["content"]
        if original.get("input_id"):
            linked["input_id"] = original["input_id"]
    elif _saved_answer(row):
        answer = request_answer_view(store, session_id, row["request_id"])
        if not answer or answer["attempt_id"] != row["attempt_id"]:
            raise Unavailable("该消息没有可读的正式答复")
        text = answer["body"]
        linked = {key: answer[key] for key in ("answer_id", "redacted", "citations")}
        linked["products"] = [{"ref": result} for result in answer["products"]]
    else:
        raise Unavailable("该位置须通过对应的确认或工具入口读取")
    if offset > len(text):
        raise Invalid("历史 offset 超出原文长度", ["offset"])
    end = min(offset + size, len(text))
    page = {"history_ref": ref, "role": row["role"], "request_id": row["request_id"],
            "offset": offset, "next_offset": end if end < len(text) else None}
    return {**page, **linked, "body" if "answer_id" in linked else "content": text[offset:end]}


def _original_question(row: dict) -> bool:
    return row["role"] == "user" and not row["message"]["content"].startswith(RESUME_PREFIX)


def _saved_answer(row: dict) -> bool:
    return row["formal"]


def _history_search(store, session_id: str, query: str, offset: int, limit: int) -> dict:
    matches = []
    history = read_history(store, session_id)
    answers = {row["request_id"]: f"{HISTORY_PREFIX}{row['seq']}" for row in history if _saved_answer(row)}
    pattern = re.compile(re.escape(query), re.IGNORECASE)
    for row in reversed(history):
        if not _original_question(row):
            continue
        text = row["message"]["content"]
        # 按原位置截取，即使大小写折叠改变了字符数。
        match = pattern.search(text)
        if not match:
            continue
        start = max(0, match.start() - HISTORY_SNIPPET_CHARS // 4)
        matches.append({"history_ref": f"{HISTORY_PREFIX}{row['seq']}", "request_id": row["request_id"],
                        "offset": start, "excerpt": text[start:start + HISTORY_SNIPPET_CHARS],
                        **({"answer_history_ref": answer} if (answer := answers.get(row["request_id"])) else {})})
    end = offset + limit
    return {"candidates": matches[offset:end], "offset": offset, "next_offset": end if end < len(matches) else None}


RECENT_PAGES = 2  # 收敛时原样保留的最近按需读取：刚读的一页和随后翻到的一页


def _recent(history: list[dict]) -> set[int]:
    """近期活动窗口：最近几次可缩短的长回包在历史里的位置。"""
    long_packets = [row["seq"] for row in history
                    if row["message"].get("role") == "tool" and _is_long(row["message"])]
    return set(long_packets[-RECENT_PAGES:])


def _is_long(message: dict) -> bool:
    try:
        packet = json.loads(message.get("content") or "")
    except ValueError:
        return False
    rows = packet.get("rows") if isinstance(packet, dict) else None
    return isinstance(rows, list) and len(rows) > CONVERGED_ROWS and isinstance(packet.get("ref"), str)


def _shortened(message: dict) -> dict:
    """已闭合的长回包改为真实预览：只留前若干行并注明省略，完整结果仍按原引用读取。"""
    if not _is_long(message):
        return message
    packet = json.loads(message["content"])
    rows = packet["rows"]
    offset = packet.get("offset", 0)
    kind = "source" if packet["ref"].startswith("source:") else "result"
    packet = {**packet, "rows": rows[:CONVERGED_ROWS], "returned": CONVERGED_ROWS,
              "next_offset": offset + CONVERGED_ROWS, "converged": {
                  "omitted": len(rows) - CONVERGED_ROWS,
                  "note": f'本页仅供前 {CONVERGED_ROWS} 行。用 inspect(kind="{kind}") 按原 ref 和行偏移继续读取。'}}
    if "line_numbers" in packet:
        packet["line_numbers"] = packet["line_numbers"][:CONVERGED_ROWS]
    return {**message, "content": compact(packet)}


def context_notes(app, session_id: str, *, narrowed: frozenset[str] | set[str] = frozenset()) -> str:
    """随当前消息给出的概况：早先正式答复进入历史时作者引用已换成实际结果引用，续问可按原身份读取。"""
    sources = [item for item in list_sources(app.store, session_id) if item["readable"]]
    answers = session_answers(app.store, session_id)

    def offered(card: dict) -> bool:  # 卡上的题目是模型据数据写的：绑定的来源版仍可读时才提示
        return all(_readable(app.store, session_id, binding["source_id"]) for binding in card["bindings"])

    pending = [card for card in session_cards(app.store, session_id) if offered(card)]
    notes = ""
    if sources:
        notes += "\n\n[当前可读取的来源]\n" + "\n".join(
            f"- {item['name']}：{item['ref']}，{item['row_count']} 行，列：{', '.join(item['columns'])}" for item in sources)
    if answers:
        notes += ("\n\n[可按身份读回的正式答复]\n" + "\n".join(
            f"- answer:{item['answer_id']}" + (f"（问：{item['question'][:40]}）" if item["request_id"] not in narrowed else "")
            for item in answers))
    if pending:
        notes += ("\n\n[仍在等待用户确认的问题]\n" + "\n".join(
            f"- card:{card['card_id']}（问：{card['questions'][0]['question'][:40]}）尚未答复，不要重复提问"
            for card in pending))
    return notes


def _readable(store, session_id: str, source_id: str) -> bool:
    try:
        check_read_access(store, session_id, source_id)
        return True
    except KratosError:
        return False


def resume_text(resume: dict) -> str:
    """确认后的当前消息：卡上实际问题与用户的答复原话，和已闭合的工具响应区分。"""
    questions = {item["id"]: item for item in resume["questions"]}
    lines = [f"{RESUME_PREFIX}{resume['card_id']} 曾提问："]
    lines += [f"- {item['question']}（{item['impact']}）选项：" + " / ".join(
        f"{option['id']}={option['label']}" for option in item["options"]) for item in resume["questions"]]
    lines.append("用户的答复：")
    for answer in resume["reply"]["answers"]:
        item = questions[answer["id"]]
        if "option_id" in answer:
            label = next((option["label"] for option in item["options"] if option["id"] == answer["option_id"]),
                         answer["option_id"])
            lines.append(f"- {answer['id']}：选择了「{label}」（option_id={answer['option_id']}）")
        elif "option_ids" in answer:
            labels = {option["id"]: option["label"] for option in item["options"]}
            selections = "、".join(f"「{labels[option]}」（option_id={option}）" for option in answer["option_ids"])
            if selections:
                lines.append(f"- {answer['id']}：选择了{selections}")
            if "text" in answer:
                lines.append(f"- {answer['id']} 补充原话：{answer['text']}")
        else:
            lines.append(f"- {answer['id']}：{answer['text']}")
    if resume.get("bindings"):
        lines.append("本次确认沿用的精确来源：" + "、".join(binding["ref"] for binding in resume["bindings"]) + "。")
    if resume.get("kind") == "superseded":
        sources = "本次确认列出的精确来源" if resume.get("bindings") else "当前来源"
        lines.append(f"原尝试绑定的来源已换到当前版本，用户选择按当前版本继续。请读取{sources}，"
                     "按用户答复的口径完成上面的原请求。")
    else:
        lines.append("请按用户答复的口径继续完成上面的原请求。")
    lines.append("确认卡只记录选择。若选择改变窗口或口径，先核对是否已有该范围的登记结果；缺少时用工具实际计算再提交。")
    return "\n".join(lines)


def with_notices(messages: list[dict], notices: list[str]) -> list[dict]:
    """收尾提示作为独立用户消息进入视图，不改写已闭合的工具响应。"""
    return messages + [{"role": "user", "content": NOTICE_PREFIX + notice} for notice in notices]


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
