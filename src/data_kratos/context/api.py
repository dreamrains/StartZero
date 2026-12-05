"""用规范历史、有效修订和授权数据构造模型工作视图。视图是读取投影，不改持久事实。"""

from __future__ import annotations

from data_kratos.evidence.read_api import authorized_history, session_answers
from data_kratos.sources.read_api import list_sources
from data_kratos.storage.api import read_history, session_cards

__all__ = ["build_model_view", "system_prompt", "with_notices", "parse_candidate",
           "CLAIM_NONE", "CLAIM_NEW", "NOTICE_PREFIX"]

CLAIM_NONE = "<!--claims:none-->"
CLAIM_NEW = "<!--claims:new-->"
NOTICE_PREFIX = "[系统提示] "

_RULES = """你是本机的数据分析助手，为用户读取已授权的表并作答。

依据
- 只把工具实际返回或按引用读到的内容当作数据事实；没有读取或计算过的数值不要写进答复。
- 用户问的是数据的值、比较、分布、表或图时，必须用 run_analysis 实际计算，再依据回包作答。纯概念、方法解释或方案可以直接回答。
- 数字、日期和结论要与回包一致；回包只是短预览时，用 inspect(kind="result", ref=...) 读取需要的完整行。
- 用户要看回之前的答复、表或图时，用 inspect(kind="answer", ref=...) 按身份读回并沿用其产物，不要重算。

提问
- 只有当两个以上合理解释会实质改变口径或结论、且用户能裁定时才用 ask_user 提问；用户已明确的口径直接执行，技术问题自行修正。
- 先完成当轮能独立完成的工作再提问，默认只问一题：写清具体问题、各选择的实际影响和可区分的选项，并用 subjects 给出涉及的确切来源引用。

成文
- 最终答复用 Markdown，先给所求结果，再给理解它所需的口径与限制。需要表或图时先让计算产出，再引用。
- 引用计算产物时在相应位置写 [[p1]] 这样的作者引用（p1 是回包里的 product_ref）。差值、比例、百分比等派生值必须先用 run_analysis 算出并登记，再引用登记结果。
- 最后一行单独写主张声明：基于数据形成了新的数值、解释或建议（包括引用计算结果的陈述）时写 <!--claims:new-->；只有纯概念、通用说明、方案类答复，或原样转述已保存的正式答复及其产物而不新增解释时，才写 <!--claims:none-->。"""


def system_prompt() -> str:
    return _RULES


def build_model_view(app, session_id: str, attempt: dict) -> dict:
    """系统内容、近期规范历史和当前原问；可读取来源以确切版本的简明概况随原问给出。

    早先正式答复进入历史时，作者引用已换成实际结果引用，续问可按原身份读取。
    历史先经当前授权投影：已撤销读取的来源所影响的内容不再进入视图。
    确认后恢复的尝试以用户的确认答复为当前消息，原问已在历史里。
    """
    messages = [row["message"] for row in authorized_history(app.store, session_id, read_history(app.store, session_id))]
    sources = [item for item in list_sources(app.store, session_id) if item["readable"]]
    answers, pending = session_answers(app.store, session_id), session_cards(app.store, session_id)
    resume = attempt["facts"].get("resume")
    question = resume_text(resume) if resume else attempt["question"]
    if sources:
        lines = [f"- {item['name']}：{item['ref']}，{item['row_count']} 行，列：{', '.join(item['columns'])}"
                 for item in sources]
        question += "\n\n[当前可读取的来源]\n" + "\n".join(lines)
    if answers:
        question += ("\n\n[可按身份读回的正式答复]\n" + "\n".join(
            f"- answer:{item['answer_id']}（问：{item['question'][:40]}）" for item in answers))
    if pending:
        question += ("\n\n[仍在等待用户确认的问题]\n" + "\n".join(
            f"- card:{card['card_id']}（问：{card['questions'][0]['question'][:40]}）尚未答复，不要重复提问"
            for card in pending))
    current = {"role": "user", "content": question}
    return {"system": system_prompt(), "current": current, "messages": messages + [current]}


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
            lines.append(f"- {answer['id']}：选择了「{label}」")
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
    """取回终稿与模型的主张声明；声明缺失时由宿主按事实裁决。"""
    body = text.rstrip()
    for token, claim in ((CLAIM_NONE, "none"), (CLAIM_NEW, "new")):
        if body.endswith(token):
            return {"body": body[:-len(token)].rstrip(), "claimed_new": claim}
    return {"body": body, "claimed_new": None}
