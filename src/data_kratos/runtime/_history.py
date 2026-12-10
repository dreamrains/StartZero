"""Select and revalidate the history projection for a physical analysis request."""

from __future__ import annotations

from data_kratos.context.api import history_prefix_view, save_prefix_index
from data_kratos.runtime import _dispatch


def pressure(capacity: dict) -> str | None:
    if capacity.get("soft_exceeded"):
        return "soft_target"
    if capacity.get("bytes_exceeded"):
        return "bytes_target"
    if capacity.get("near_limit"):
        return "near_limit"
    if capacity["decision"] == "unconfirmed":
        return "capacity_unconfirmed"
    return None


def improves(candidate: dict, before: dict, cause: str) -> bool:
    if candidate["decision"] != before["decision"]:
        return candidate["decision"] == "ok"
    key = "input_bytes" if cause in ("bytes_target", "capacity_unconfirmed") else "input_tokens"
    return candidate[key] is not None and before[key] is not None and candidate[key] < before[key]


def _measurement(capacity: dict) -> dict:
    return {key: capacity.get(key) for key in ("input_tokens", "input_bytes", "decision", "limit", "soft_exceeded",
                                               "bytes_exceeded", "near_limit")}


def select_prefix(app, session_id, current_seq, render, measure, outgoing, capacity, retry):
    """Choose between the verified prefix and the currently authorized short-packet baseline."""
    cause = pressure(capacity)
    view = history_prefix_view(app, session_id, current_seq)
    index, saved = view.index, view.saved
    baseline = render(view.original)
    measured = capacity if baseline == outgoing else measure(baseline)
    tail = view.original[view.cut:]
    if view.original != view.baseline:
        shorter = render(view.baseline)
        checked = capacity if shorter == outgoing else measure(shorter)
        if improves(checked, measured, cause):
            baseline, measured, tail = shorter, checked, view.baseline[view.cut:]
    fallback = view.index_change or retry
    summary = {"trigger": cause, "projection": "baseline", "before": _measurement(measured)}
    outgoing = baseline
    if not view.paired:
        measured = {**measured, "decision": "unsafe_history", "reason": "规范历史中有未闭合的工具调用"}
        fallback = "tool_pair_incomplete"
    elif index:
        candidate = render([view.locator, *tail])
        checked = measure(candidate)
        minimal = False
        if checked["decision"] != "ok":
            smaller = render([view.range_locator, *tail])
            rechecked = measure(smaller)
            if improves(rechecked, checked, cause):
                candidate, checked, minimal = smaller, rechecked, True
        if index["losses"] and not fallback:
            fallback = "history_narrowed"
        unsafe_previous = fallback and fallback != "revision_changed"
        choose_prefix = improves(checked, measured, cause) and not (unsafe_previous and measured["decision"] == "ok")
        if choose_prefix:
            outgoing, measured = candidate, checked
            summary["projection"] = "prefix"
            summary["range_only"] = minimal
        if choose_prefix or view.index_change:
            saved = save_prefix_index(app, session_id, index)
        summary.update(first=index["first"], last=index["last"], turns=len(index["turns"]),
                       candidate=_measurement(checked), unavailable=index["losses"])
        if summary["projection"] == "prefix":
            summary["index_sha256"] = saved[1]
    else:
        fallback = fallback or "no_closed_prefix"
    if fallback:
        summary["fallback"] = fallback
    if "converged" in capacity:
        measured = {**measured, "converged": capacity["converged"]}

    def validate():
        current = history_prefix_view(app, session_id, current_seq)
        if current.saved != saved:
            raise _dispatch.DispatchDeclined("analysis_view_changed", "index_changed")
        if current.snapshot != view.snapshot:
            raise _dispatch.DispatchDeclined("analysis_view_changed", "history_changed")

    return outgoing, {**measured, "history_prefix": summary}, validate
