"""证据写入口：真实执行回执与产物经同一登记落盘，返回可供模型直接使用的短回包。"""

from __future__ import annotations

import json
from time import time

from data_kratos.contracts.clock import now
from data_kratos.contracts.codec import encode
from data_kratos.contracts.file_refs import file_ref
from data_kratos.contracts.ids import result_ref
from data_kratos.evidence import _table_exports
from data_kratos.storage.api import put_artifact, read_execution, read_result, register_execution_result

__all__ = ["register_result", "register_export", "short_packet"]

PREVIEW_ROWS = 10


def register_result(store, execution: dict, results: list[dict],
                    artifacts: dict[str, bytes] | None = None, clock=None) -> dict:
    """``results`` 每项带 ``name``、``kind``、``data``（原件字节）、``depends``（源版身份）、``parents``、``meta``。

    ``artifacts`` 是随回执留存但不作为产物的原件（代码、诊断等）。原件先落盘，回执与成员同一事务登记；
    登记完成后才返回短回包。
    """
    prepared = []
    for item in results:
        ref = result_ref(execution["execution_id"], item["name"])
        meta = item["meta"]
        if item["kind"] == "table" and "download" in meta:
            formats = _table_exports.register_formats(store, json.loads(item["data"]), meta["download"], ref, meta["title"])
            meta = {**meta, "formats": formats}
        prepared.append({
            "result_id": ref, "name": item["name"],
            "kind": item["kind"], "artifact_sha": put_artifact(store, item["data"]),
            "depends": list(item.get("depends") or ()), "parents": list(item.get("parents") or ()),
            "meta": meta})
    register_execution_result(store, execution, prepared)
    registered_at = (clock or time)()  # 登记事务提交的时刻：运行据它裁决准时还是晚到，不看回包何时返回
    packet = short_packet(read_execution(store, execution["execution_id"]),
                          [read_result(store, item["result_id"]) for item in prepared])
    packet["artifact_shas"] = {name: put_artifact(store, data) for name, data in (artifacts or {}).items()}
    packet["registered_at"] = registered_at
    return packet


def register_export(store, execution, table, title, parent_ref, *, depends, parents, clock=None):
    files = _table_exports.register_formats(store, table, execution["spec"]["formats"], parent_ref, title)
    successes = sum(item["status"] == "available" for item in files.values())
    execution["status"] = "completed" if successes == len(files) else ("partial" if successes else "failed")
    execution["finished_at"] = now()
    execution["receipt"]["formats"] = files
    meta = {"title": title, "parent_ref": parent_ref, "scope": table.get("scope", ""), "formats": files}
    member = {"name": "export", "kind": "export", "data": encode(meta), "meta": meta,
              "depends": depends, "parents": parents}
    return register_result(store, execution, [member], clock=clock)


def short_packet(execution: dict, records: list[dict]) -> dict:
    """短回包：短值或真实预览、必要口径和准确引用。完整原件已登记，按引用补读。"""
    packet = {"execution_id": execution["execution_id"], "status": execution["status"],
              "mode": execution["mode"], "results": []}
    if "method" in execution["receipt"]:
        packet["method"] = execution["receipt"]["method"]
    if execution.get("error"):
        packet["error"] = execution["error"]
    if execution["receipt"].get("failed_members"):
        packet["failed"] = execution["receipt"]["failed_members"]
    for record in records:
        meta = record["meta"]
        ref = record["result_id"]
        entry = {"ref": ref, "file_ref": file_ref("result", ref.removeprefix("result:"))}
        if record["product_ref"]:
            entry["product_ref"] = record["product_ref"]
        kind = record["kind"]
        if kind == "table":
            preview, count = meta.get("preview", []), meta["row_count"]
            formats = meta.get("formats")
            entry.update(kind="table", columns=meta["columns"], preview=preview, row_count=count,
                         returned=len(preview), next_offset=len(preview) if len(preview) < count else None,
                         scope=meta.get("scope"), downloads=["csv"] if formats is None else
                         [fmt for fmt, file in formats.items() if file["status"] == "available"])
            if meta.get("column_units"):
                entry["column_units"] = meta["column_units"]
        elif kind == "export":
            entry.update(kind="export", title=meta["title"], parent_ref=meta["parent_ref"],
                         formats=list(meta["formats"].values()))
        elif kind == "chart":
            entry.update(kind="chart", title=meta.get("title"), data_ref=meta.get("data_ref"), downloads=["html"])
        elif kind == "value":
            entry.update(kind="value", label=meta.get("label"), value=meta.get("value"),
                         unit=meta.get("unit"), scope=meta.get("scope"))
            if meta.get("unit_declared"):  # 模型声明的单位在来源说明和用户口径里都没有依据：按未知登记，声明留在回执
                entry.update(unit_declared=meta["unit_declared"],
                             unit_note="来源说明和用户口径都没有给出这个单位，单位按未知登记")
            if meta.get("denominator"):
                entry["denominator"] = meta["denominator"]
        elif kind == "summary":
            entry.update(kind="summary", title=meta.get("title"), stats=meta.get("stats"), scope=meta.get("scope"))
        else:
            entry.update(kind=kind, note=meta.get("note", ""))
        packet["results"].append(entry)
    return packet
