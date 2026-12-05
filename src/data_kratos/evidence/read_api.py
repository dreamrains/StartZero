"""证据读入口：按用途和权限解析结果、依赖、成员及可用状态。同一权限下发布、上下文与客户端看到同一事实。"""

from __future__ import annotations

import csv
import io
import json
import re

from data_kratos.contracts.citations import readable_blocks, with_refs
from data_kratos.contracts.errors import Corrupt, Denied, Invalid, KratosError, Missing, Unavailable
from data_kratos.sources.read_api import check_read_access, list_sources, read_version, resolve_source
from data_kratos.storage.api import (get_artifact, list_attempt_results, list_session_answers, read_answer,
                                     read_card, read_execution, read_request_answer, read_result)

__all__ = ["read_ref", "read_members", "availability", "attempt_results", "execution_receipt", "download",
           "answer_view", "request_answer_view", "session_answers", "source_summaries", "authorized_history"]

PAGE_MAX = 200


def read_ref(store, session_id: str, ref: str, *, load: bool = True) -> dict:
    """解析结果引用。缺件、损坏、错会话与撤权各以 ``status`` 如实返回，不伪造可用。"""
    if not ref.startswith("result:"):
        raise Invalid(f"不是结果引用：{ref!r}", ["ref"])
    record = read_result(store, ref)
    if record is None:
        raise Unavailable(f"结果不存在：{ref}")
    if record["session_id"] != session_id:
        raise Denied("other_session", "该结果属于其他会话")
    status, reason = availability(store, session_id, record)
    meta = record["meta"]
    view = {"ref": ref, "kind": record["kind"], "execution_id": record["execution_id"],
            "product_ref": record["product_ref"], "status": status, "reason": reason,
            "depends": record["depends"], "parents": record["parents"],
            "meta": {key: value for key, value in meta.items() if key != "preview"}}
    if record["kind"] == "table":
        view.update(columns=meta["columns"], row_count=meta.get("row_count"), scope=meta.get("scope"))
    if status == "available" and load:
        view["data"] = json.loads(load_artifact(store, record))
    return view


def availability(store, session_id: str, record: dict) -> tuple[str, str]:
    """依赖的任一来源版不可读，结果即不可用；原件缺失或校验不符各自报告。"""
    for source_id in record["depends"]:
        try:
            check_read_access(store, session_id, source_id)
        except Denied as error:
            return "revoked", error.detail
        except Unavailable:
            return "missing", "结果依赖的来源版已不存在"
    for parent in record["parents"]:
        parent_record = read_result(store, parent)
        if parent_record is None:
            return "missing", f"父结果不存在：{parent}"
        status, reason = availability(store, session_id, parent_record)
        if status != "available":
            return status, reason
    try:
        load_artifact(store, record)
    except Missing as error:
        return "missing", str(error)
    except Corrupt as error:
        return "corrupt", str(error)
    return "available", ""


def load_artifact(store, record: dict) -> bytes:
    """按登记的校验摘要读原件。"""
    return get_artifact(store, record["artifact_sha"])


def read_members(store, session_id: str, ref: str, offset: int = 0, limit: int | None = None) -> dict:
    """完整事实组或真实页。只对当前可读且校验通过的结果给数据。"""
    view = read_ref(store, session_id, ref)
    if view["status"] != "available":
        raise Denied(view["status"], view["reason"] or f"结果当前不可用（{view['status']}）")
    if type(offset) is not int or offset < 0:
        raise Invalid("offset 须为非负整数", ["offset"])
    if limit is not None and (type(limit) is not int or not 1 <= limit <= PAGE_MAX):
        raise Invalid(f"limit 须为 1—{PAGE_MAX} 的整数", ["limit"])
    data = view["data"]
    if view["kind"] != "table":
        return {"ref": ref, "kind": view["kind"], "data": data}
    rows = data["rows"][offset:] if limit is None else data["rows"][offset:offset + limit]
    return {"ref": ref, "kind": "table", "columns": data["columns"], "rows": rows, "offset": offset,
            "returned": len(rows), "row_count": view["row_count"], "scope": view.get("scope")}


def attempt_results(store, session_id: str, attempt_id: str) -> list[dict]:
    """当前有效尝试内已登记的全部结果及其可用状态，供发布取证与上下文按引用读取。"""
    return [read_ref(store, session_id, record["result_id"], load=False)
            for record in list_attempt_results(store, session_id, attempt_id)]


def execution_receipt(store, session_id: str, execution_id: str) -> dict:
    """执行回执：实际方法版本、参数、输入绑定、样本与限制。"""
    execution = read_execution(store, execution_id)
    if execution is None:
        raise Unavailable(f"执行不存在：{execution_id}")
    if execution["session_id"] != session_id:
        raise Denied("other_session", "该执行属于其他会话")
    for item in execution["inputs"]:
        if item.get("source_id"):
            check_read_access(store, session_id, item["source_id"])
    return execution


FORMATS = {("table", "csv"): "text/csv; charset=utf-8", ("chart", "html"): "text/html; charset=utf-8"}


def download(store, session_id: str, ref: str, fmt: str) -> dict:
    """从登记的表与结构化图声明产出实际文件。图的数据表只按图记录里的 data_ref 解析，不接受改绑。"""
    view = read_ref(store, session_id, ref)
    if view["status"] != "available":
        raise Denied(view["status"], view["reason"] or f"结果当前不可用（{view['status']}）")
    if (view["kind"], fmt) not in FORMATS:
        raise Invalid(f"{view['kind']} 结果不提供 {fmt} 文件", ["fmt"])
    title = view["meta"].get("title") or ref.rsplit(":", 1)[-1]
    if fmt == "csv":
        return _file(_csv_bytes(view["data"]), "csv", title, FORMATS[view["kind"], fmt])
    chart = view["meta"]["chart"]
    table = read_ref(store, session_id, view["meta"]["data_ref"])
    if table["status"] != "available" or table["kind"] != "table":
        raise Denied(table["status"], "图依赖的数据表当前不可读，未渲染")
    return _file(chart_html(table["data"], chart, title, table.get("scope") or ""), "html", title,
                 FORMATS[view["kind"], fmt])


def _file(data: bytes, extension: str, title: str, media_type: str) -> dict:
    safe = re.sub(r"[\\/:*?\"<>|\r\n]+", "_", title).strip(" .")[:80] or "result"
    return {"data": data, "media_type": media_type, "filename": f"{safe}.{extension}"}


def _csv_bytes(table: dict) -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(table["columns"])
    for row in table["rows"]:
        writer.writerow(["" if value is None else value for value in row])
    return buffer.getvalue().encode("utf-8-sig")


def chart_html(table: dict, chart: dict, title: str, scope: str) -> bytes:
    """应用按已登记数据与图声明渲染 Plotly HTML；脚本内嵌，文件离线可打开。"""
    import plotly.graph_objects as go
    from html import escape

    columns, rows = table["columns"], table["rows"]
    x_index, y_index = columns.index(chart["x"]), columns.index(chart["y"])
    xs = [row[x_index] for row in rows]
    ys = [row[y_index] for row in rows]
    if chart["kind"] == "pie":
        figure = go.Figure(go.Pie(labels=xs, values=ys))
    else:
        groups = sorted({str(row[columns.index(chart["group"])]) for row in rows}, key=_sort_key) if chart.get("group") else [None]
        traces = []
        for group in groups:
            picked = [row for row in rows if group is None or str(row[columns.index(chart["group"])]) == group]
            x_values = [row[x_index] for row in picked]
            y_values = [row[y_index] for row in picked]
            if chart["kind"] == "bar":
                traces.append(go.Bar(x=x_values, y=y_values, name=group))
            else:
                traces.append(go.Scatter(x=x_values, y=y_values, name=group, mode="markers" if chart["kind"] == "scatter" else "lines+markers"))
        figure = go.Figure(traces)
        if xs and all(isinstance(value, str) for value in xs):
            figure.update_xaxes(type="category")  # 文本刻度（如按天）逐项标出，不当成时间轴
    figure.update_layout(title={"text": title}, xaxis_title=chart["x"], yaxis_title=chart["y"],
                         template="plotly_white", margin={"l": 48, "r": 24, "t": 56, "b": 40})
    plot = figure.to_html(full_html=False, include_plotlyjs=True, default_height="420px")
    page = ("<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'><title>" + escape(title)
            + "</title></head><body style='font-family: system-ui, \"Microsoft YaHei\", sans-serif; max-width: 960px; margin: 24px auto;'>"
            + plot + ("<p style='color:#555'>" + escape(scope) + "</p>" if scope else "") + "</body></html>")
    return page.encode("utf-8")


def _sort_key(value):
    return (value != "", value)


def answer_view(store, session_id: str, answer_id: str) -> dict:
    """正式答复的授权投影：块与产物按当前权限裁去受影响部分，保留独立部分与原答复身份。"""
    record = read_answer(store, answer_id)
    if record is None:
        raise Unavailable(f"正式答复不存在：{answer_id}")
    if record["session_id"] != session_id:
        raise Denied("other_session", "该答复属于其他会话")
    return _project(store, session_id, record)


def request_answer_view(store, session_id: str, request_id: str) -> dict | None:
    record = read_request_answer(store, request_id)
    if record is None:
        return None
    if record["session_id"] != session_id:
        raise Denied("other_session", "该答复属于其他会话")
    return _project(store, session_id, record)


def session_answers(store, session_id: str, limit: int = 5) -> list[dict]:
    """会话内最近正式答复的定位信息：身份、原问和交付状态。"""
    return list_session_answers(store, session_id, limit)


def source_summaries(store, session_id: str) -> list[dict]:
    """本轮可读来源的概况：名称、精确版本、行数、列与已确认说明，供审核核对有关来源的陈述。"""
    summaries = []
    for item in list_sources(store, session_id):
        if item["readable"]:
            view = read_version(store, session_id, item["ref"])
            summaries.append({"ref": item["ref"], "name": item["name"], "row_count": item["row_count"],
                              "columns": item["columns"], "description": view.description})
    return summaries


def _project(store, session_id: str, record: dict) -> dict:
    """公开视图只带审核状态与扣留数量，审核理由等内部记录不外露。"""
    cache: dict[str, tuple[str, str]] = {}

    def usable(ref):
        if ref not in cache:
            cache[ref] = availability(store, session_id, read_result(store, ref))
        return cache[ref][0] == "available"

    blocks = readable_blocks(record["blocks"], record["products"], usable)
    products = [ref for ref in record["products"] if usable(ref)]
    withheld = len(record["blocks"]) - len(blocks) + len(record["products"]) - len(products)
    return {"answer_id": record["answer_id"], "request_id": record["request_id"],
            "attempt_id": record["attempt_id"], "status": record["status"], "delivery": record["delivery"],
            "created_at": record["created_at"], "body": "\n\n".join(
                [block["text"] for block in blocks] + record["notes"]),
            "blocks": blocks, "products": products, "product_views": [
                read_ref(store, session_id, ref, load=False) for ref in products],
            "review": {"state": (record["review"] or {}).get("state"),
                       "withheld": len((record["review"] or {}).get("withheld") or [])},
            "redacted": withheld > 0,
            "citations": {cite: ref for block in record["blocks"] for cite, ref in zip(block["cites"], block["refs"])}}


WITHHELD = "这部分内容依赖的数据已撤销读取或不可读，本轮未提供。"


RESUME_PREFIX = "[确认答复] 卡 "


def authorized_history(store, session_id: str, rows: list[dict]) -> list[dict]:
    """规范历史的授权投影：回包、正式答复或确认卡依赖的来源版已撤销读取、结果已不可读时，相关内容不进入模型视图。

    持久记录不改写。被扣留的回包以说明闭合，发出它的那条工具调用消息一并扣留；其余内容原样保留。
    """
    cache: dict[str, bool] = {}

    def readable(source_id: str) -> bool:
        if source_id not in cache:
            try:
                check_read_access(store, session_id, source_id)
                cache[source_id] = True
            except KratosError:
                cache[source_id] = False
        return cache[source_id]

    def available(ref: str) -> bool:
        """来源版按当前授权，结果沿依赖与父结果判可用。"""
        if ref not in cache:
            try:
                if ref.startswith("source:"):
                    cache[ref] = readable(resolve_source(store, session_id, ref)["source_id"])
                else:
                    cache[ref] = read_ref(store, session_id, ref, load=False)["status"] == "available"
            except KratosError:
                cache[ref] = False
        return cache[ref]

    def problem(packet: dict) -> bool:
        """回包依赖的对象里有不可用的。"""
        refs = [item["ref"] for item in [*(packet.get("results") or []), *(packet.get("sources") or [])]
                if isinstance(item, dict) and isinstance(item.get("ref"), str)]
        if isinstance(packet.get("ref"), str):
            refs.append(packet["ref"])
        if isinstance(packet.get("answer_id"), str):
            record = read_answer(store, packet["answer_id"])
            refs += record["products"] if record else []
        if isinstance(packet.get("card_id"), str):  # 提问的题目与选项是模型据数据写的
            card = read_card(store, packet["card_id"])
            refs += [binding["ref"] for binding in card["bindings"]] if card else []
        return any(not available(ref) for ref in refs)

    withheld: set[object] = set()
    for row in rows:
        message = row["message"]
        if message.get("role") != "tool":
            continue
        try:
            packet = json.loads(message.get("content") or "")
        except ValueError:
            continue
        if isinstance(packet, dict) and problem(packet):
            withheld.add(message.get("tool_call_id"))
    view = []
    for row in rows:
        message = row["message"]
        content = str(message.get("content") or "")
        if message.get("role") == "tool" and message.get("tool_call_id") in withheld:
            message = {"role": "tool", "tool_call_id": message.get("tool_call_id"), "content": json.dumps(
                {"error": "Denied", "withheld": True, "message": WITHHELD}, ensure_ascii=False)}
        elif message.get("role") == "assistant" and message.get("tool_calls"):
            if any(call.get("id") in withheld for call in message["tool_calls"]):
                message = {"role": "assistant", "content": WITHHELD, "tool_calls": [
                    {"id": call.get("id"), "type": "function", "function": {
                        "name": call["function"]["name"], "arguments": '{"withheld": true}'}}
                    for call in message["tool_calls"]]}
        elif message.get("role") == "assistant":
            redacted = _redacted(store, session_id, row, available)
            if redacted is not None:
                message = {**message, "content": redacted}
        elif content.startswith(RESUME_PREFIX):  # 卡上的题目与选项是模型据数据写的
            card = read_card(store, content[len(RESUME_PREFIX):].split(" ", 1)[0])
            if card and not all(readable(binding["source_id"]) for binding in card["bindings"]):
                message = {**message, "content": f"{RESUME_PREFIX}{card['card_id']} 的提问与答复所涉来源已撤销读取，未提供。"}
        view.append({**row, "message": message})
    return view


def _redacted(store, session_id: str, row: dict, available) -> str | None:
    """进入历史的正式答复有块不可读时，只留仍可读的块；全部可读时为 None（原样）。"""
    record = read_request_answer(store, row["request_id"]) if row.get("request_id") else None
    if record is None or record["session_id"] != session_id:
        return None
    kept = readable_blocks(record["blocks"], record["products"], available)
    if len(kept) == len(record["blocks"]):
        return None
    body = "\n\n".join([with_refs(block["text"], dict(zip(block["cites"], block["refs"]))) for block in kept]
                       + record["notes"])
    return (body + "\n\n" if body else "") + "（部分内容依赖的数据已撤销读取或不可读，未提供。）"
