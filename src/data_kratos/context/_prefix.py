"""Deterministic locators for a closed historical prefix."""

from __future__ import annotations

import json
from hashlib import sha256

from data_kratos.contracts.codec import compact, encode
from data_kratos.evidence.read_api import RESUME_PREFIX, history_answer_refs
from data_kratos.storage.api import read_history_prefix, save_history_prefix

RECENT_CLOSED = 2
INDEX_TURNS = 4
TERMINAL = {"committed", "stopped", "failed", "cancelled", "superseded"}


def fingerprint(value) -> str:
    return sha256(encode(value)).hexdigest()


def closed_tool_pairs(rows: list[dict]) -> bool:
    waiting = set()
    for row in rows:
        message = row["message"]
        if message["role"] == "tool":
            receipt = row["attempt_id"], message.get("tool_call_id")
            if receipt not in waiting:
                return False
            waiting.remove(receipt)
            continue
        if waiting:
            return False
        calls = message.get("tool_calls") or []
        if calls and message["role"] != "assistant":
            return False
        waiting = {(row["attempt_id"], call.get("id")) for call in calls}
        if len(waiting) != len(calls) or (row["attempt_id"], None) in waiting:
            return False
    return not waiting


def _boundary(history: list[dict], current_seq: int) -> int:
    """Keep the current request, open requests, and the most recent closed requests whole."""
    last = {}
    protected = set()
    for index, row in enumerate(history):
        request_id = row["request_id"]
        last[request_id] = index
        if row["seq"] == current_seq or row["request_state"] not in TERMINAL:
            protected.add(request_id)
    recent = sorted(last.keys() - protected, key=last.__getitem__, reverse=True)[:RECENT_CLOSED]
    protected.update(recent)
    cut = 0
    farthest = -1
    for index, row in enumerate(history):
        request_id = row["request_id"]
        if request_id in protected:
            break
        farthest = max(farthest, last[request_id])
        if farthest == index:
            cut = index + 1
    return cut


def _index(store, session_id: str, raw: list[dict], rows: list[dict]) -> dict:
    turns: dict[str, dict] = {}
    losses = set()
    for original, row in zip(raw, rows, strict=True):
        request_id = row["request_id"]
        turn = turns.setdefault(request_id, {"first": row["seq"], "last": row["seq"]})
        turn["last"] = row["seq"]
        position = f"history:{row['seq']}"
        if row["formal"]:
            visible, unavailable = history_answer_refs(store, session_id, request_id)
            losses.update(unavailable)
            if visible:
                turn.update(answer_history=position, **visible)
        elif row["role"] == "user" and not row["message"]["content"].startswith(RESUME_PREFIX):
            if original["message"].get("input_id"):
                turn.setdefault("revisions", []).append(position)
            else:
                turn.setdefault("question", position)
    return {
        "version": 1, "first": rows[0]["seq"], "last": rows[-1]["seq"],
        "history_sha256": fingerprint(raw), "authorized_sha256": fingerprint(rows),
        "losses": sorted(losses), "turns": list(turns.values()),
    }


def stored_change(saved: tuple[str, str] | None, expected: dict) -> str | None:
    if saved is None:
        return None
    data, digest = saved
    if not isinstance(data, str) or sha256(data.encode("utf-8")).hexdigest() != digest:
        return "invalid_index"
    try:
        prior = json.loads(data)
        if prior["version"] != expected["version"] or prior["first"] != expected["first"]:
            return "invalid_index"
        if prior["last"] < expected["last"]:
            return None  # the protected window moved forward
        if prior["last"] > expected["last"]:
            return "boundary_changed"
        if prior["history_sha256"] != expected["history_sha256"]:
            return "invalid_index"
        if prior["authorized_sha256"] != expected["authorized_sha256"] or prior["losses"] != expected["losses"]:
            return "history_narrowed" if expected["losses"] else "history_changed"
        return None if prior == expected else "invalid_index"
    except (ValueError, KeyError, TypeError):
        return "invalid_index"


def build(store, session_id: str, current_seq: int, raw: list[dict], rows: list[dict]) -> tuple[int, dict | None]:
    cut = _boundary(raw, current_seq)
    if not cut or not closed_tool_pairs(raw[:cut]):
        return 0, None
    return cut, _index(store, session_id, raw[:cut], rows[:cut])


def render(index: dict, *, minimal: bool = False) -> dict:
    """Bound model-facing locators independently of the number of closed turns."""
    turns = []
    for entry in (() if minimal else index["turns"][-INDEX_TURNS:]):
        turn = {**entry}
        if "revisions" in turn:
            turn["revisions"] = turn["revisions"][-2:]
        if "results" in turn:
            turn["results"] = turn["results"][:4]
        turns.append(turn)
    locator = {"first": index["first"], "last": index["last"], "turns": turns}
    if index["losses"]:
        locator["unavailable"] = index["losses"]
    content = ("[已闭合历史索引] 这些轮次已结束。按当前问题定位旧原文和结果。"
               "更早轮次用 inspect(kind=\"history\", query=...) 查找，再按精确引用补读。\n")
    return {"role": "user", "content": content + compact(locator)}


def read(store, session_id: str) -> tuple[str, str] | None:
    return read_history_prefix(store, session_id)


def save(store, session_id: str, index: dict) -> tuple[str, str]:
    data, digest = compact(index), fingerprint(index)
    save_history_prefix(store, session_id, data, digest)
    return data, digest
