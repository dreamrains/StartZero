"""证据写入口：真实执行回执与产物经同一登记落盘，返回可供模型直接使用的短回包。"""

from __future__ import annotations

from data_kratos.contracts.codec import encode
from data_kratos.contracts.ids import result_ref
from data_kratos.storage.api import put_artifact, read_execution, read_result, register_execution_result

__all__ = ["register_result", "short_packet"]

PREVIEW_ROWS = 10


def register_result(store, execution: dict, results: list[dict],
                    artifacts: dict[str, bytes] | None = None) -> dict:
    """``results`` 每项带 ``name``、``kind``、``data``（原件字节）、``depends``（源版身份）、``parents``、``meta``。

    ``artifacts`` 是随回执留存但不作为产物的原件（代码、诊断等）。原件先落盘，回执与成员同一事务登记；
    登记完成后才返回短回包。
    """
    prepared = []
    for item in results:
        prepared.append({
            "result_id": result_ref(execution["execution_id"], item["name"]), "name": item["name"],
            "kind": item["kind"], "artifact_sha": put_artifact(store, item["data"]),
            "depends": list(item.get("depends") or ()), "parents": list(item.get("parents") or ()),
            "meta": item["meta"]})
    register_execution_result(store, execution, prepared)
    packet = short_packet(read_execution(store, execution["execution_id"]),
                          [read_result(store, item["result_id"]) for item in prepared])
    packet["artifact_shas"] = {name: put_artifact(store, data) for name, data in (artifacts or {}).items()}
    return packet


def short_packet(execution: dict, records: list[dict]) -> dict:
    """短回包：短值或真实预览、必要口径和准确引用。完整原件已登记，按引用补读。"""
    packet = {"execution_id": execution["execution_id"], "status": execution["status"],
              "mode": execution["mode"], "results": []}
    if execution.get("error"):
        packet["error"] = execution["error"]
    if execution["receipt"].get("failed_members"):
        packet["failed"] = execution["receipt"]["failed_members"]
    for record in records:
        meta = record["meta"]
        entry = {"ref": record["result_id"]}
        if record["product_ref"]:
            entry["product_ref"] = record["product_ref"]
        kind = record["kind"]
        if kind == "table":
            entry.update(kind="table", columns=meta["columns"], preview=meta.get("preview", []),
                         row_count=meta.get("row_count"), scope=meta.get("scope"), downloads=["csv"])
        elif kind == "chart":
            entry.update(kind="chart", title=meta.get("title"), data_ref=meta.get("data_ref"), downloads=["html"])
        elif kind == "value":
            entry.update(kind="value", label=meta.get("label"), value=meta.get("value"),
                         unit=meta.get("unit"), scope=meta.get("scope"))
        elif kind == "summary":
            entry.update(kind="summary", title=meta.get("title"), stats=meta.get("stats"), scope=meta.get("scope"))
        else:
            entry.update(kind=kind, note=meta.get("note", ""))
        packet["results"].append(entry)
    return packet
