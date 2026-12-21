"""证据写入口：真实执行回执与产物经同一登记落盘，返回可供模型直接使用的短回包。"""

from __future__ import annotations

import json
from time import time

from data_kratos.contracts.clock import now
from data_kratos.contracts.codec import encode
from data_kratos.contracts.errors import Conflict
from data_kratos.contracts.file_refs import file_ref
from data_kratos.contracts.ids import result_ref
from data_kratos.contracts.observations import inline_facts, model_observations
from data_kratos.contracts.table_facts import table_facts
from data_kratos.evidence import _table_exports
from data_kratos.evidence.read_api import _python_diagnostic, _result_source_ids, availability
from data_kratos.storage.api import find_preparation, named_table_ref, put_artifact, read_execution, read_result, register_execution_result

__all__ = ["prepared_columns", "reuse_preparation", "register_result", "register_export", "short_packet", "check_table_target"]

PREVIEW_ROWS = 10


def check_table_target(store, session_id, name, replace_ref):
    if name and named_table_ref(store, session_id, name) != replace_ref:
        raise Conflict("另存目标已存在或换版，请由用户明确替换当前结果", "save_as")


def prepared_columns(store, execution, columns):
    """Read only corresponding fields of available per-column summaries."""
    session = execution["session_id"]
    found = {}
    for record in find_preparation(store, session, execution["receipt"]["column_key"], columns=True):
        stats = record["meta"]["stats"]["columns"]
        needed = (set(columns) - found.keys()) & stats.keys()
        if needed and availability(store, session, record)[0] == "available":
            found.update({name: stats[name] for name in needed})
            if len(found) == len(columns):
                break
    return found


def reuse_preparation(store, execution, clock=None, *, chart_factory=None):
    """Inputs were re-authorized by the caller. Recheck stored products before reusing their bytes."""
    session = execution["session_id"]
    records = find_preparation(store, session, execution["receipt"]["preparation_key"])
    if not records or any(availability(store, session, record)[0] != "available" for record in records):
        return None
    old = read_execution(store, records[0]["execution_id"])
    chart = execution["spec"]["args"].get("chart")
    if not chart:
        records = [r for r in records if r["kind"] != "chart"]
    matching = not chart or any(r["kind"] == "chart" and r["meta"]["chart"] == chart for r in records)
    if matching and old["attempt_id"] == execution["attempt_id"]:
        packet = short_packet(old, records)
    else:
        # Author handles are local to an attempt. Rebind the same immutable artifacts;
        # never copy author handles, claims or approval from a previous answer.
        execution.update(status="completed", finished_at=now())
        execution["receipt"].update(old["receipt"], runtime="reuse", params=execution["spec"]["args"],
                                    reused_from=old["receipt"].get("reused_from", old["execution_id"]))
        records = [r for r in records if r["kind"] != "chart"]
        for record in records:
            ref = result_ref(execution["execution_id"], record["name"])
            record["result_id"] = ref
            for fmt in record["meta"].get("formats", {}).values():
                fmt["parent_ref"] = ref
        if chart_factory:
            parent = next(r["result_id"] for r in records if r["kind"] == "table")
            records.append(_prepare_member(store, execution, chart_factory(parent)))
        register_execution_result(store, execution, records)
        packet = short_packet(execution, [read_result(store, row["result_id"]) for row in records])
    packet.update(reused=True, artifact_shas={}, registered_at=(clock or time)())
    return packet


def _prepare_member(store, execution, item):
    ref = result_ref(execution["execution_id"], item["name"])
    meta = item["meta"]
    if item["kind"] == "table" and "download" in meta:
        table = json.loads(item["data"])
        # Matrix rows are variables, not independent observations on an ordered axis.
        observations = {}
        if meta.get("role") not in ("coefficients", "sample_sizes") and not meta.get("statistical"):
            observations = table_facts(table["columns"], table["rows"], meta.get("metric_basis"),
                                       selection=meta.get("selection"), row_basis=table.get("row_basis"),
                                       excluded=table.get("rate_exclusions"))
        formats = _table_exports.register_formats(store, table, meta["download"], ref, meta["title"])
        meta = {**meta, "formats": formats, "table_facts": {**meta.get("table_facts", {}), **observations}}
        if excluded := table.get("rate_exclusions"):
            shown = len(meta.get("preview", []))
            meta["unscaled_preview_rows"] = {c: [i for i in positions if i <= shown]
                                             for c, positions in excluded.items()}
    if facts := inline_facts(meta, meta.get("table_facts", {})):
        meta = {**meta, "inline_facts": facts}
    return {
        "result_id": ref, "name": item["name"],
        "kind": item["kind"], "artifact_sha": put_artifact(store, item["data"]),
        "depends": list(item.get("depends") or ()), "parents": list(item.get("parents") or ()),
        "meta": meta}


def register_result(store, execution: dict, results: list[dict],
                    artifacts: dict[str, bytes] | None = None, clock=None, *, table_save=None, model_data=None) -> dict:
    """``results`` 每项带 ``name``、``kind``、``data``（原件字节）、``depends``（源版身份）、``parents``、``meta``。

    ``artifacts`` 是随回执留存但不作为产物的原件（代码、诊断等）。原件先落盘，回执与成员同一事务登记；
    登记完成后才返回短回包。
    """
    if model_data is not None:
        digest = put_artifact(store, model_data)
        for item in results:
            if item["name"] in ("predictions", "members") or item["name"] == "membership" and not any(r["name"] == "predictions" for r in results):
                item["meta"]["model_sha"] = digest
    prepared = [_prepare_member(store, execution, item) for item in results]
    named_table = None
    if table_save is not None:
        table = next(item for item in prepared if item["kind"] == "table")
        failed = [{"name": file["format"], "message": file["error"]}
                  for file in table["meta"]["formats"].values() if file["status"] == "failed"]
        if failed:
            if table_save["name"]:
                failed.append({"name": table_save["name"], "message": "文件保存未完成，未更新另存目标"})
            execution["status"] = "partial"
            execution["receipt"]["failed_members"] = failed
        elif table_save["name"]:
            table["meta"]["saved_as"] = table_save["name"]
            sources = set(table["depends"]) | _result_source_ids(store, execution["session_id"], *table["parents"], strict=True)
            named_table = {**table_save, "result_id": table["result_id"], "source_ids": sorted(sources)}
    recovered = None
    try:
        if named_table:
            register_execution_result(store, execution, prepared, named_table=named_table)
        else:
            register_execution_result(store, execution, prepared)
    except Exception as error:
        # The transaction may have committed before the acknowledgement was lost.
        # Do not replay a write. Only the exact method execution can supply its own receipt.
        if (execution["mode"] != "method" or execution["status"] != "completed"
                or named_table or not prepared or isinstance(error, Conflict)):
            raise
        stored = read_execution(store, execution["execution_id"])
        if not stored or any(stored[key] != execution[key] for key in (
                "session_id", "attempt_id", "request_id", "call_id", "mode", "status", "inputs", "spec")):
            raise
        for item in prepared:
            row = read_result(store, item["result_id"])
            if (not row or row["execution_id"] != stored["execution_id"] or row["artifact_sha"] != item["artifact_sha"]
                    or availability(store, stored["session_id"], row)[0] != "available"):
                raise
        recovered = type(error).__name__
    registered_at = (clock or time)()  # 登记事务提交的时刻：运行据它裁决准时还是晚到，不看回包何时返回
    packet = short_packet(read_execution(store, execution["execution_id"]),
                          [read_result(store, item["result_id"]) for item in prepared])
    packet["artifact_shas"] = {name: put_artifact(store, data) for name, data in (artifacts or {}).items()}
    packet["registered_at"] = registered_at
    if recovered:
        packet["reconciled"] = {"error": recovered, "message": "回执异常，已按本次执行身份核实登记。直接复用，不要重算。"}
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
        error = execution["error"]
        packet["error"] = _python_diagnostic(error) if execution["mode"] == "python" else error
    if execution["receipt"].get("failed_members"):
        packet["failed"] = execution["receipt"]["failed_members"]
    if samples := execution["receipt"].get("selections"):
        packet["selections"] = samples
    # The table and its execution summary can carry the very same calculation.
    # Offer one spelling to the author. Retain both registered originals for readback.
    tables = {r["name"] + "_effects": r["meta"] for r in records
              if r["kind"] == "table" and r["product_ref"] and r["meta"].get("metric_basis")}
    for record in records:
        meta = record["meta"]
        ref = record["result_id"]
        entry = {"ref": ref, "file_ref": file_ref("result", ref.removeprefix("result:"))}
        if record["product_ref"]:
            entry["product_ref"] = record["product_ref"]
            if record["kind"] != "export":
                entry["cite"] = f"[[{record['product_ref']}]]"
        kind = record["kind"]
        for key in ("execution_basis", "value_type", "role"):
            if key in meta:
                entry[key] = meta[key]
        if record["product_ref"] and meta.get("inline_facts"):
            table = tables.get(record["name"]) if kind == "summary" else None
            shared = (table.get("inline_facts", {}) if table and
                      table["metric_basis"] == meta.get("metric_basis") else {})
            facts = {f"[[{record['product_ref']}:{name}]]": text for name, text in meta["inline_facts"].items()
                     if shared.get(name) != text}
            if facts:
                entry["inline_facts"] = facts
        if kind == "table":
            preview, count = meta.get("preview", []), meta["row_count"]
            if meta.get("role") in ("coefficients", "sample_sizes") and packet.get("method") == "correlation.matrix@1":
                preview = []  # The paired summary carries aligned r and n, without preview truncation.
                entry["display"] = "用 cite 引用即默认展开整张矩阵。勿另抄预览或投影。按 ref 用 inspect(result) 读行。"
            formats = meta.get("formats")
            entry.update(kind="table", columns=meta["columns"], preview=preview, row_count=count,
                         returned=len(preview), next_offset=len(preview) if len(preview) < count else None,
                         scope=meta.get("scope"), downloads=["csv"] if formats is None else
                         [fmt for fmt, file in formats.items() if file["status"] == "available"])
            if execution["mode"] == "python":
                entry["definition_origin"] = "Python 作者声明列名和范围；行值按已登记表核对。"
            if meta.get("table_facts"):
                entry["table_facts"] = meta["table_facts"]
            if meta.get("unscaled_preview_rows"):
                entry["unscaled_preview_rows_1based"] = meta["unscaled_preview_rows"]
            if meta.get("metric_basis"):
                entry["metric_basis"] = meta["metric_basis"]
            if meta.get("column_units"):
                entry["column_units"] = meta["column_units"]
            if meta.get("saved_as"):
                entry["saved_as"] = meta["saved_as"]
                entry["saved_ref"] = f"result:saved:{meta['saved_as']}"
        elif kind == "export":
            entry.update(kind="export", title=meta["title"], parent_ref=meta["parent_ref"],
                         formats=list(meta["formats"].values()))
        elif kind == "chart":
            entry.update(kind="chart", title=meta.get("title"), data_ref=meta.get("data_ref"), chart=meta.get("chart", {}), downloads=["html"])
        elif kind == "value":
            entry.update(kind="value", label=meta.get("label"), value=meta.get("value"),
                         unit=meta.get("unit"), scope=meta.get("scope"))
            if meta.get("unit_declared"):
                entry.update(unit_declared=meta["unit_declared"],
                             unit_note="声明单位未能与该结果的实际运算核对")
            entry.update({k: meta[k] for k in ("numerator", "denominator") if k in meta})
        elif kind == "summary":
            stats = meta.get("stats")
            if packet.get("method") == "compare.followup@1" and stats and "changes" in stats:
                # Keep the contrast of contrasts in the registered calculation details.
                stats = {**stats, "changes": [{k: v for k, v in change.items() if k != "delta_gap_pp"}
                                             for change in stats["changes"]]}
            if packet.get("method") == "model.train@1":
                stats = model_observations(stats)
                options = execution["spec"]["args"]
                extra = {k: v for k, v in options.items()
                         if k != "input" and k not in stats and k not in stats.get("split_options", {})}
                if extra:
                    entry["training_options"] = extra
            entry.update(kind="summary", title=meta.get("title"), stats=stats, scope=meta.get("scope"))
        else:
            entry.update(kind=kind, note=meta.get("note", ""))
        packet["results"].append(entry)
    return packet
