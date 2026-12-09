"""用规范历史、有效修订和授权数据构造模型工作视图。视图是读取投影，不改持久事实。"""

from __future__ import annotations

import json

from data_kratos.contracts.codec import compact
from data_kratos.contracts.errors import KratosError
from data_kratos.evidence.read_api import authorized_history, session_answers
from data_kratos.sources.read_api import check_read_access, list_sources
from data_kratos.storage.api import read_history, session_cards

__all__ = ["build_model_view", "model_view", "system_prompt", "with_notices", "parse_candidate",
           "CLAIM_NONE", "CLAIM_NEW", "NOTICE_PREFIX"]

CLAIM_NONE = "<!--claims:none-->"
CLAIM_NEW = "<!--claims:new-->"
HANDOFF = "<!--handoff:"
NOTICE_PREFIX = "[系统提示] "
CONVERGED_ROWS = 10

_RULES = """你是本机的数据分析助手，为用户读取已授权的表并作答。

- 依原问、有效前文及确认答复理解任意语言。答复、确认题与选项、图题、图注及缺项优先用用户指定的语言，否则随原问和上下文。源字段保原文。
- 纯咨询、例题和先看方案可直答；方案写字段、粒度、窗口、步骤和限制。附件本身不触发分析。混合请求分别回答咨询和明确要求执行的部分。
- 新的业务值、比较、表、图及派生值通过 run_analysis 计算并登记。已知方法 ID 时直接取版本签名；同一轮可一起读取独立的来源详情和签名。成功登记后沿用该结果，发现错误或口径变更再计算。只写实测事实，保已核单位，未知缺值不推断偏差方向。
- 用 inspect(kind="answer", ref=...) 读回旧答及产物。仅改语言或详略时沿用原值、口径、证据和产物身份，不重算。只导出用 run_analysis(mode="export") 绑定原表和 formats，交文件或实际失败原因。
- 业务歧义会实质改变结果且用户能裁定时，先做独立事项，再以 ask_user 默认只问一题，给实际影响、可区分的选项及 subjects 的精确来源。例：扣除范围未定时先确认净额扣券或还扣渠道费。口径明确则直接执行，技术问题自行处理。
- Markdown 先交所求结果和必要口径。表和图都用 [[p1]] 形式引用回包里的 product_ref。写图时把 [[p2]] 放在图题或图注旁，应用按引用显示已登记的图。原始 result ID 或 Markdown 图片地址不能替代正式引用。指定图和图种必交，主动图仅在有价值时采用，纯表与撤回按最后有效要求。图在关联块引用并写实际依据、所欠条件、可成立的观察及相关反证。
- 单独在最后一行给交接，例如 <!--handoff:{"claim":"new","items":[{"id":"trend","label":"每日订单","kind":"chart","required":true,"block":"b1","ref":"p2","chart_kind":"line"}]}-->。
- claim 为 new 表示新写或改写的具体业务值、解释或建议，原样读回和纯咨询等用 none。items 列有效所求项和已采用的补充，撤回项退出。id 唯一，label 具体，required 区分必交与可选，kind 用 text、table、chart、file、value 或 summary。
- 表、值、摘要与独立文件只填精确 ref，无需填写 block；登记结果的 kind 取实际回包。文字项用 block，证据引用写在正文。图在带说明的正文块引用，图项填该 block。正文按空行分块，从 b1 开始，代码围栏内不切分。指定图种填 chart_kind，文件填 format（csv、xlsx、json、html）。未实际登记的产物填 missing 和具体原因。
- 用户只要文件、要求正文留空时，只给末行交接。文件项用 ref 和 format，省去 block 和说明性正文，例如 <!--handoff:{"claim":"none","items":[{"id":"csv","label":"原表 CSV","kind":"file","required":true,"ref":"p1","format":"csv"}]}-->。
- 纯概念咨询用正式文字项关联解释段落，不提交空 items。若解释在首段，末行为 <!--handoff:{"claim":"none","items":[{"id":"explanation","label":"概念解释","kind":"text","required":true,"block":"b1"}]}-->。示例中的假设数字不构成新业务主张。实际取业务值或基于实际证据提出新主张时，按业务交接和审核条件处理。"""


def system_prompt() -> str:
    return _RULES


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
    notes = context_notes(app, session_id)
    history = authorized_history(app.store, session_id, read_history(app.store, session_id))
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


def context_notes(app, session_id: str) -> str:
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
            f"- answer:{item['answer_id']}（问：{item['question'][:40]}）" for item in answers))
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
    lines = [f"[确认答复] 卡 {resume['card_id']} 曾提问："]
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
    if resume.get("kind") == "superseded":
        lines.append("原尝试绑定的来源已换到当前版本，用户选择按当前版本继续。请重新读取当前来源，按用户答复的口径"
                     "完成上面的原请求。")
    else:
        lines.append("请按用户答复的口径继续完成上面的原请求。")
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
            items = (_handoff_items(handoff.get("items"))
                     if isinstance(handoff, dict) and set(handoff) == {"claim", "items"}
                     and claim in ("new", "none") else None)
            return {"body": before.rstrip(), "claimed_new": claim if claim in ("new", "none") else None,
                    "items": items, **({"handoff_error": True} if items is None else {})}
    for token, claim in ((CLAIM_NONE, "none"), (CLAIM_NEW, "new")):
        if body.endswith(token):
            return {"body": body[:-len(token)].rstrip(), "claimed_new": claim, "items": None}
    return {"body": body, "claimed_new": None, "items": None}


def _handoff_items(items) -> list[dict] | None:
    if not isinstance(items, list) or not items:
        return None
    fields = {"id", "label", "kind", "required", "block", "ref", "chart_kind", "format", "missing"}
    ids = set()
    for item in items:
        if (not isinstance(item, dict) or set(item) - fields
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
                                      or kind in ("text", "chart") and "block" not in item):
            return None
        ids.add(item["id"])
    return items
