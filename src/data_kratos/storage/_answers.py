"""正式提交与读回的存储操作实现。存储只比对前置条件与唯一性，不解释业务内容。"""

from __future__ import annotations

import json
from hashlib import sha256

from data_kratos.contracts.errors import Conflict, Invalid, Unavailable
from data_kratos.storage import _artifacts, _branches, _engine
from data_kratos.storage._engine import Store

_JSON = ("blocks", "notes", "products", "review")


def commit_answer(store: Store, answer: dict, expected_state: str, expired=None) -> str:
    """唯一提交入口：同一事务内核尝试状态与所依据来源的当前授权，再写正式答复、尝试终态与规范历史。

    返回 applied、exists（同请求已有同一正式答复）changed（前置条件变化）或 expired（写前到期）。
    """
    digest = _engine.digest_of(answer)
    with store._write() as conn:
        existing = conn.execute("SELECT digest FROM answers WHERE request_id = ?", [answer["request_id"]]).fetchone()
        if existing is not None:
            if existing["digest"] != digest:
                raise Conflict("该请求已有不同的正式答复", answer["request_id"])
            return "exists"
        attempt = conn.execute("SELECT state FROM attempts WHERE attempt_id = ?",
                               [answer["attempt_id"]]).fetchone()
        if attempt is None or attempt["state"] != expected_state:
            return "changed"
        for source_id in answer["source_ids"]:
            if conn.execute("SELECT 1 FROM effective_source_revocations WHERE source_id = ?", [source_id]).fetchone():
                return "changed"
        if expired and expired():
            return "expired"
        conn.execute(
            "INSERT INTO answers(answer_id, request_id, attempt_id, session_id, status, delivery, blocks, notes,"
            " products, review, digest, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            [answer["answer_id"], answer["request_id"], answer["attempt_id"], answer["session_id"],
             answer["status"], answer["delivery"], _engine.canonical(answer["blocks"]),
             _engine.canonical(answer["notes"]), _engine.canonical(answer["products"]),
             _engine.canonical(answer["review"]), digest, answer["created_at"]])
        # Products already point at immutable result bytes and per-format hashes.
        # Freeze source identities here too, even for answers with only prose.
        conn.execute("INSERT INTO answer_deliveries(answer_id,source_ids) VALUES (?,?)",
                     [answer["answer_id"], _engine.canonical(answer["source_ids"])])
        facts = dict(answer["facts"], answer_id=answer["answer_id"], delivery=answer["delivery"])
        conn.execute("UPDATE attempts SET state = 'committed', facts = ?, finished_at = ? WHERE attempt_id = ?",
                     [_engine.canonical(facts), answer["created_at"], answer["attempt_id"]])
        conn.execute("INSERT INTO history(session_id, attempt_id, request_id, role, payload, created_at)"
                     " VALUES (?,?,?,?,?,?)",
                     [answer["session_id"], answer["attempt_id"], answer["request_id"], "assistant",
                      _engine.canonical({"role": "assistant", "content": answer["history"]}), answer["created_at"]])
    return "applied"


def delete_answer(store, session_id, answer_id):
    with store._write() as conn:
        _branches.require_live(conn, session_id)
        row = conn.execute(
            "SELECT a.request_id FROM answers a WHERE a.answer_id=? AND (a.session_id=? OR EXISTS ("
            " SELECT 1 FROM branch_answers b WHERE b.answer_id=a.answer_id AND b.session_id=?))",
            (answer_id, session_id, session_id)).fetchone()
        if row is None:
            raise Unavailable("该会话没有此答复")
        conn.execute("INSERT INTO answer_deliveries VALUES (?, '[]', ?) ON CONFLICT(answer_id)"
                     " DO UPDATE SET deleted_at=coalesce(deleted_at,excluded.deleted_at)", (answer_id, _engine.now()))
        conn.execute("DELETE FROM history_prefixes WHERE session_id IN ("
                     "SELECT session_id FROM answers WHERE answer_id=? UNION "
                     "SELECT session_id FROM branch_answers WHERE answer_id=?)", (answer_id, answer_id))
    return {"answer_id": answer_id, "deleted": True}


def delivered_result(store, session_id, ref):
    """Only direct members of a live delivery qualify. Parent lineage confers no access."""
    with store._read() as conn:
        return conn.execute(
            "SELECT 1 FROM answers a JOIN answer_deliveries d USING(answer_id)"
            f" WHERE {_branches.ANSWER_SCOPE} AND d.deleted_at IS NULL"
            " AND EXISTS (SELECT 1 FROM json_each(a.products) WHERE value=?) LIMIT 1",
            (session_id, session_id, ref)).fetchone() is not None


def list_session_answers(store: Store, session_id: str, limit: int = 5, *, inherited: bool = False,
                         before_request_id: str | None = None, answer_id: str | None = None) -> list[dict]:
    """会话内最近的正式答复及其原问，供续问按身份定位；``asked_at`` 是请求提出的时刻，供界面排列回合。"""
    if inherited:
        scope = ("a.answer_id IN (SELECT answer_id FROM branch_answers WHERE session_id = ?)"
                 " AND a.answer_id NOT IN (SELECT answer_id FROM answer_deliveries WHERE deleted_at IS NOT NULL)")
        order, args = "r.rowid", [session_id, limit]
    else:
        scope = _branches.ANSWER_SCOPE
        order, args = "a.rowid DESC", [session_id, session_id, limit]
    if answer_id is not None:
        scope = f"({scope}) AND a.answer_id = ?"
        args.insert(-1, answer_id)
    if before_request_id is not None:
        # 队列可重排。实时审核还没有本轮答复，重建时只取正式提交在本轮之前的答复。
        scope = (f"({scope}) AND NOT EXISTS (SELECT 1 FROM answers boundary"
                 " WHERE boundary.request_id = ? AND boundary.rowid <= a.rowid)")
        args.insert(-1, before_request_id)
    with store._read() as conn:
        rows = conn.execute(
            "SELECT a.answer_id, a.request_id, a.attempt_id, a.session_id, a.status, a.delivery, a.created_at, r.created_at AS asked_at,"
            " json_extract(r.payload, '$.question') AS question"
            " FROM answers a JOIN requests r ON r.request_id = a.request_id"
            f" WHERE {scope} ORDER BY {order} LIMIT ?", args).fetchall()
    return [dict(row) for row in rows]


def read_answer(store: Store, answer_id: str) -> dict | None:
    with store._read() as conn:
        row = conn.execute("SELECT a.*,d.source_ids FROM answers a LEFT JOIN answer_deliveries d USING(answer_id) WHERE a.answer_id = ? AND d.deleted_at IS NULL", [answer_id]).fetchone()
    return _answer(row) if row else None


def read_request_answer(store: Store, request_id: str) -> dict | None:
    with store._read() as conn:
        row = conn.execute("SELECT a.*,d.source_ids FROM answers a LEFT JOIN answer_deliveries d USING(answer_id) WHERE a.request_id = ? AND d.deleted_at IS NULL", [request_id]).fetchone()
    return _answer(row) if row else None


def result_origin_answer_id(store: Store, session_id: str, result_id: str) -> str | None:
    """旧链接只定位生成该结果的请求及尝试，不能借用后续引用它的答复。"""
    with store._read() as conn:
        row = conn.execute(
            "SELECT a.answer_id FROM results r"
            " JOIN executions e ON e.execution_id = r.execution_id"
            " JOIN answers a ON a.request_id = e.request_id"
            " WHERE r.result_id = ? AND r.session_id = ?"
            " AND e.session_id = r.session_id AND a.session_id = r.session_id"
            " AND e.attempt_id = r.attempt_id AND a.attempt_id = r.attempt_id",
            [result_id, session_id]).fetchone()
    return row["answer_id"] if row else None


def answers_using_results(store: Store, session_id: str, refs: set[str]) -> list[dict]:
    if not refs:
        return []
    with store._read() as conn:
        rows = conn.execute(
            f"SELECT a.* FROM answers a WHERE {_branches.ANSWER_SCOPE} AND EXISTS ("
            " SELECT 1 FROM json_each(a.products) p WHERE p.value IN (SELECT value FROM json_each(?)))"
            " ORDER BY a.created_at DESC, a.rowid DESC",
            [session_id, session_id, _engine.canonical(sorted(refs))]).fetchall()
    return [_answer(row) for row in rows]


def record_legacy_file_review(store: Store, receipt: dict) -> str:
    """Import an operator-verified file decision without rewriting the original answer or review."""
    keys = ("answer_id", "review_call_id", "review_reply_sha256", "item_id", "result_ref", "format", "file_sha256", "basis")
    if not isinstance(receipt, dict) or set(receipt) != set(keys) or not all(
            isinstance(receipt[key], str) and receipt[key].strip() for key in keys):
        raise Invalid("旧文件核验收据字段不完整或无效")
    answer_id, call_id, reply_sha, item_id, ref, fmt, file_sha, basis = (receipt[key] for key in keys)
    with store._write() as conn:
        row = conn.execute(
            "SELECT a.status, a.review, a.products, a.blocks, t.facts, m.reply, r.meta FROM answers a"
            " JOIN attempts t ON t.attempt_id = a.attempt_id AND t.state = 'committed'"
            " JOIN model_calls m ON m.attempt_id = a.attempt_id AND m.call_id = ? AND m.purpose = 'review'"
            " JOIN results r ON r.session_id = a.session_id AND r.result_id = ? AND r.kind = 'export'"
            " WHERE a.answer_id = ?", [call_id, ref, answer_id]).fetchone()
        if (row is None or row["status"] != "complete" or ref not in json.loads(row["products"])
                or not any(block.get("action") in ("keep", "limit") and ref in block["refs"]
                           for block in json.loads(row["blocks"]))):
            raise Invalid("收据未定位到已提交旧答复中的审核和导出结果")
        review = json.loads(row["review"])
        text = json.loads(row["reply"]).get("text", "")
        if (review.get("state") != "passed" or review.get("call_id") != call_id or "file_scoped_refs" in review
                or not isinstance(text, str) or sha256(text.encode("utf-8")).hexdigest() != reply_sha):
            raise Invalid("收据与原审核不一致，或答复已有逐文件裁决")
        items = json.loads(row["facts"]).get("delivery_items") or []
        if not any(item["id"] == item_id and item["kind"] == "file" and item["state"] == "delivered"
                   and item.get("ref") == ref and item.get("format") == fmt for item in items):
            raise Invalid("收据与原文件交付项不一致")
        file = json.loads(row["meta"]).get("formats", {}).get(fmt, {})
        if file.get("status") != "available" or file.get("sha256") != file_sha:
            raise Invalid("收据与原文件格式或摘要不一致")
        _artifacts.get(store.root, file_sha)
        cursor = conn.execute(
            "INSERT INTO legacy_file_reviews(answer_id, review_call_id, review_reply_sha256, item_id, result_ref,"
            " format, file_sha256, basis, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT (answer_id, review_call_id, item_id, result_ref, format, file_sha256) DO NOTHING",
            [answer_id, call_id, reply_sha, item_id, ref, fmt, file_sha, basis, _engine.now()])
        return "applied" if cursor.rowcount else "exists"


def read_legacy_file_reviews(store: Store, answer_id: str, call_id: str) -> set[tuple[str, str, str, str]]:
    with store._read() as conn:
        rows = conn.execute(
            "SELECT p.result_ref, p.format, p.item_id, p.file_sha256, p.review_reply_sha256, m.reply"
            " FROM legacy_file_reviews p JOIN model_calls m ON m.call_id = p.review_call_id"
            " WHERE p.answer_id = ? AND p.review_call_id = ?", [answer_id, call_id]).fetchall()
    return {(row["result_ref"], row["format"], row["item_id"], row["file_sha256"]) for row in rows
            if sha256(json.loads(row["reply"])["text"].encode("utf-8")).hexdigest() == row["review_reply_sha256"]}


def _answer(row) -> dict:
    answer = {key: row[key] for key in ("answer_id", "request_id", "attempt_id", "session_id", "status",
                                        "delivery", "created_at")}
    if "source_ids" in row.keys() and row["source_ids"] is not None:
        answer["source_ids"] = json.loads(row["source_ids"])
    for key in _JSON:
        answer[key] = json.loads(row[key])
    return answer
