"""证据读入口：按用途和权限解析结果、依赖、成员及可用状态。同一权限下发布、上下文与客户端看到同一事实。"""

from __future__ import annotations

from collections.abc import Iterable
from hashlib import sha256
from itertools import chain
import json
import re

from data_kratos.contracts.citations import citations, replace_citations, with_refs
from data_kratos.contracts.errors import Corrupt, Denied, ExportFailed, Invalid, KratosError, Missing, Unavailable
from data_kratos.contracts.file_refs import file_ref, logical_path, split_file_ref
from data_kratos.contracts.ids import source_ref
from data_kratos.contracts.observations import observation_inputs, source_total_text
from data_kratos.evidence import _table_exports
from data_kratos.evidence._chart_style import (FONT, NEUTRAL, OK, PALETTE, TEXT_2, TEXT_3, WARN, _colour, _guide_position,
                                        _legend, _line, _text, _time_format, _titled)
from data_kratos.sources.read_api import check_read_access, inspect_version, list_sources, read_source_file, resolve_source
from data_kratos.storage.api import (delivered_result, answers_using_results, branch_has_answer, branch_has_result,
                                     get_artifact, get_artifact_text, failed_method_ids, list_attempt_results, list_session_answers, named_table_ref, read_answer,
                                     read_attempt, read_card, read_execution, read_history, read_legacy_file_reviews, read_request_answer,
                                     read_model_request_sha, last_committed_card,
                                     read_result, read_source, read_source_authorization, read_source_description,
                                     result_origin_answer_id, sources_are_readable)

__all__ = ["read_model", "related_limits", "report_snapshot", "read_ref", "read_members", "availability", "attempt_results", "execution_receipt", "investigation_sources", "read_execution", "origin_question", "prior_confirmation", "prior_reconciliation",
           "download", "answer_view", "request_answer_view", "session_answers", "published_result_answers", "source_summaries", "source_refs",
           "failed_method_ids", "prior_model_reports",
           "source_preview", "execution_revisions", "authorized_history", "history_answer_refs", "read_result_file", "file_page_sources",
           "file_page_available", "result_files", "readable_blocks", "execution_coverage",
           "audit_basis", "author_basis", "audit_sources", "answer_sources", "retained_review_content", "delivery_after_loss",
           "review_note_digest", "visible_delivery_item", "prose_ids",
           "reproduction_materials", "reproduction_current", "answer_usage",
           "AUDIT_BASIS_LOST", "FILE_PAGE_GAP", "RESUME_PREFIX"]

PAGE_MAX = 200


def read_ref(store, session_id: str, ref: str, *, load: bool = True, delivered: bool = False) -> dict:
    """解析结果引用。缺件、损坏、错会话与撤权各以 ``status`` 如实返回，不伪造可用。"""
    if not ref.startswith("result:"):
        raise Invalid(f"不是结果引用：{ref!r}", ["ref"])
    identity = named_table_ref(store, session_id, ref.removeprefix("result:saved:")) if ref.startswith("result:saved:") else ref
    record = read_result(store, identity) if identity else None
    if record is None:
        raise Unavailable(f"结果不存在：{ref}")
    retained = delivered and delivered_result(store, session_id, identity)
    return _record_view(store, session_id, record, load=load, retained=retained)


def read_model(store, session_id, ref):
    view = read_ref(store, session_id, ref, load=False)
    if view["status"] != "available":
        raise Denied(view["status"], view["reason"])
    digest = view["meta"].get("model_sha")
    if not digest:
        raise Invalid("该表未绑定模型，请选具体版本的预测或成员表", ["inputs"])
    return get_artifact(store, digest)


def _record_view(store, session_id: str, record: dict, *, load: bool, retained=False) -> dict:
    if not _result_in_scope(store, session_id, record):
        raise Denied("other_session", "该结果属于其他会话")
    if record.get("deleted") and not retained:
        raise Unavailable("此轮分析结果已删除")
    if retained:
        status, reason, artifact = _artifact_status(store, record)
        # Only the data needed to render a member. No access to other parent rows.
        required = [record["meta"][k]["ref"] for k in ("numerator", "denominator") if record["meta"].get(k)]
        if record["kind"] == "chart":
            required = [record["meta"]["data_ref"]]
        for ref_needed in required:
            if status != "available":
                break
            parent = read_result(store, ref_needed)
            if not parent or (record["kind"] == "chart" and parent["kind"] != "table"):
                status, reason = "missing", "结果依赖的交付资源缺失"
            else:
                status, reason, _ = _artifact_status(store, parent)
    else:
        status, reason, artifact = _verified_result(store, session_id, record)
    meta = record["meta"]
    view = {"ref": record["result_id"], "kind": record["kind"], "execution_id": record["execution_id"],
            "product_ref": record["product_ref"], "status": status, "reason": reason,
            "depends": record["depends"], "parents": _parents(record),
            "meta": {key: value for key, value in meta.items() if key != "preview"}}
    if record["kind"] == "table":
        view.update(columns=meta["columns"], row_count=meta.get("row_count"), scope=meta.get("scope"))
    if status == "available" and load:
        view["data"] = json.loads(artifact)
        if record["kind"] == "value":  # 按引用读回与短回包、审核、产物概况同一事实：单位给登记的有效值
            view["data"] = {**view["data"], "unit": meta.get("unit", ""),
                            **({"unit_declared": meta["unit_declared"]} if meta.get("unit_declared") else {})}
    return view


def availability(store, session_id: str, record: dict, *, ancestors: frozenset[str] = frozenset()) -> tuple[str, str]:
    """依赖的任一来源版不可读，结果即不可用；原件缺失或校验不符各自报告。"""
    status, reason, _ = _verified_result(store, session_id, record, ancestors)
    return status, reason


def _verified_result(store, session_id: str, record: dict, ancestors: frozenset[str] = frozenset()) -> tuple[str, str, bytes | None]:
    status, reason = _dependency_status(store, session_id, record, ancestors)
    if status != "available":
        return status, reason, None
    return _artifact_status(store, record)


def _artifact_status(store, record):
    try:
        return "available", "", load_artifact(store, record)
    except Missing as error:
        return "missing", str(error), None
    except Corrupt as error:
        return "corrupt", str(error), None


def _parents(record: dict) -> list[str]:
    parent = (record["meta"].get("denominator") or {}).get("ref")
    return list(dict.fromkeys([*record["parents"], *([parent] if parent else [])]))


def _result_in_scope(store, session_id: str, record: dict) -> bool:
    return record["session_id"] == session_id or branch_has_result(store, session_id, record["result_id"])


def _dependency_status(store, session_id: str, record: dict, ancestors: frozenset[str] = frozenset()) -> tuple[str, str]:
    if not _result_in_scope(store, session_id, record):
        return "other_session", "该结果属于其他会话"
    if record.get("deleted"):
        return "missing", "此轮分析结果已删除"
    identity = record["result_id"]
    if identity in ancestors:
        return "corrupt", f"父结果引用形成循环：{identity}"
    for source_id in record["depends"]:
        try:
            check_read_access(store, record["session_id"], source_id)
        except Denied as error:
            return "revoked", error.detail
        except Unavailable:
            return "missing", "结果依赖的来源版已不存在"
    for parent in _parents(record):
        parent_record = read_result(store, parent)
        if parent_record is None:
            return "missing", f"父结果不存在：{parent}"
        status, reason = availability(store, session_id, parent_record, ancestors=ancestors | {identity})
        if status != "available":
            return status, reason
    return "available", ""


def load_artifact(store, record: dict) -> bytes:
    """按登记的校验摘要读原件。"""
    return get_artifact(store, record["artifact_sha"])


def read_result_file(store, session_id: str, ref: str, *, text: bool = False) -> tuple[dict, bytes | tuple[str, int]]:
    """登记产物及可读的原工具输出复用结果依赖，返回存储的原始内容。"""
    record = read_result(store, ref)
    if record is None:
        raise Unavailable("登记文件不存在")
    _require_result_access(store, session_id, record)
    logical_path(record["name"], "ref")
    data = get_artifact_text(store, record["artifact_sha"]) if text else load_artifact(store, record)
    _require_result_access(store, session_id, record)
    return record, data


def _require_result_access(store, session_id: str, record: dict) -> None:
    status, _ = _dependency_status(store, session_id, record)
    if status == "missing":
        raise Missing("结果依赖的文件或对象缺失")
    if status == "corrupt":
        raise Corrupt("结果依赖的原件损坏")
    if status != "available":
        message = "该结果文件依赖已撤销读取的来源" if status == "revoked" else "该结果文件属于其他会话"
        raise Denied(status, message)


def file_page_sources(store, session_id: str, ref: str) -> set[str]:
    kind, identity = split_file_ref(ref)
    return {identity} if kind == "source" else _result_source_ids(store, session_id, f"result:{identity}")


def file_page_available(store, session_id: str, page: dict) -> bool:
    """正式段落只沿成文时实际读取的精确原件身份保留。"""
    kind, identity = split_file_ref(page["ref"])
    try:
        if kind == "source":
            record, _ = read_source_file(store, session_id, identity, text=True)
            return record["sha256"] == page["sha256"]
        if kind == "result":
            record, _ = read_result_file(store, session_id, f"result:{identity}", text=True)
            return record["artifact_sha"] == page["sha256"]
    except KratosError:
        return False
    return False


def read_members(store, session_id: str, ref: str, offset: int = 0, limit: int | None = None) -> dict:
    """完整事实组或真实页。只对当前可读且校验通过的结果给数据。"""
    view = read_ref(store, session_id, ref, delivered=True)
    if view["status"] != "available":
        raise Denied(view["status"], view["reason"] or f"结果当前不可用（{view['status']}）")
    if type(offset) is not int or offset < 0:
        raise Invalid("offset 须为非负整数", ["offset"])
    if limit is not None and (type(limit) is not int or not 1 <= limit <= PAGE_MAX):
        raise Invalid(f"limit 须为 1—{PAGE_MAX} 的整数", ["limit"])
    data = view["data"]
    ref = view["ref"]
    original = file_ref("result", ref.removeprefix("result:"))
    if view["kind"] != "table":
        return {"ref": ref, "kind": view["kind"], "data": data, "file_ref": original}
    rows = data["rows"][offset:] if limit is None else data["rows"][offset:offset + limit]
    end = offset + len(rows)
    unscaled = {col: [i for i in positions if offset < i <= end]
                for col, positions in data.get("rate_exclusions", {}).items()}
    return {"ref": ref, "kind": "table", "columns": data["columns"], "rows": rows, "offset": offset,
            **({"unscaled_rows_1based": unscaled} if unscaled else {}),
            "returned": len(rows), "row_count": view["row_count"], "scope": view.get("scope"),
            "next_offset": end if end < view["row_count"] else None, "file_ref": original}


def attempt_results(store, session_id: str, attempt_id: str) -> list[dict]:
    """当前有效尝试内已登记的全部结果及其可用状态，供发布取证与上下文按引用读取。"""
    return [_record_view(store, session_id, record, load=False)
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


def prior_reconciliation(store, session_id, execution, readable_sources):
    """Bind a change of scope to the preceding delivered pair, never by column names alone."""
    def identity(run):
        args = run["spec"].get("args", {})
        if run["spec"].get("method") != "reconcile.tables@1" or run["status"] != "completed":
            return None
        inputs = {item["name"]: item for item in run["inputs"]}
        pair = []
        for side in ("left", "right"):
            item = inputs.get(args[side], {})
            source = item.get("source_id")
            if not source or readable_sources.get(source) != item["ref"]:
                return None
            # Keep each field with its own source. Reversing subtraction can
            # swap the two input roles without changing the pair being compared.
            keys = tuple(k[side] if isinstance(k, dict) else k for k in args["keys"])
            pair.append((source, item["ref"], item.get("description_revision"),
                         args.get(side + "_value"), args.get(side + "_unit"), keys))
        return frozenset(pair)

    current = identity(execution)
    if current is None:
        return None
    prior = list_session_answers(store, session_id, limit=1)
    if not prior or prior[0]["session_id"] != session_id:
        return None
    answer = read_answer(store, prior[0]["answer_id"])
    if not answer or set(answer.get("source_ids") or []) != {side[0] for side in current}:
        return None
    checked = set()
    for ref in answer["products"]:
        result = read_result(store, ref)
        if (not result or result.get("deleted") or result["attempt_id"] != answer["attempt_id"]
                or result["execution_id"] in checked):
            continue
        checked.add(result["execution_id"])
        previous = read_execution(store, result["execution_id"])
        if (previous and previous["session_id"] == session_id and identity(previous) == current
                and previous["spec"]["args"].get("scope", "all") != execution["spec"]["args"].get("scope", "all")):
            return prior[0]["question"]
    return None


def prior_confirmation(store, session_id, readable_sources):
    if len(readable_sources) != 1:
        return None
    (source_id, ref), = readable_sources.items()
    return last_committed_card(store, session_id, source_id, ref)


def _policy_revision(previous, current):
    """Only the information partition changed on a single, identical decision input."""
    if any(e["spec"].get("method") != "plan.recourse@1" or e["status"] != "completed"
           or len(e["inputs"]) != 1 for e in (previous, current)):
        return False
    left, right = previous["inputs"][0], current["inputs"][0]
    if not left.get("source_id") or any(left.get(k) != right.get(k)
                                        for k in ("source_id", "ref", "description_revision")):
        return False
    a, b = (dict(e["spec"]["args"]) for e in (previous, current))
    if a.pop("input") != left["name"] or b.pop("input") != right["name"]:
        return False
    if a.pop("signal", a["demand"]) == b.pop("signal", b["demand"]):
        return False
    # Compare the effective units, not the questions and request IDs that attest them.
    # Both solves validated the same unscaled probability vector (sum 1). Its
    # optional annotation may be absent, but conflicting declarations still differ.
    u, v = dict(a.pop("units", {})), dict(b.pop("units", {}))
    if a != b:
        return False
    p = a["probability"]
    if p != a["demand"] and (p not in u or p not in v):
        u.pop(p, None)
        v.pop(p, None)
    return u == v


def _training_scope(execution, sid):
    """A comparison may change estimator or split, but not its training input or target."""
    if (not execution or execution["session_id"] != sid or execution["status"] != "completed"
            or execution["spec"].get("method") != "model.train@1"):
        return None
    args = execution["spec"]["args"]
    inputs = [i for i in execution["inputs"] if i["name"] == args["input"]]
    if len(inputs) != 1:
        return None
    source = inputs[0]
    identity = source.get("result_id") or source.get("source_id")
    if not identity:
        return None
    return (identity, source.get("description_revision"), args["task"], args["target"],
            args.get("entity"), args.get("window"), args.get("units", {}).get(args["target"]), args.get("positive"))


def _allocation_revision(previous, current):
    if not previous or not current:
        return False
    def identity(run):
        if run["status"] != "completed" or run["spec"].get("method") != "decompose.product@1":
            return None
        args = dict(run["spec"]["args"])
        args.pop("input", None)
        algorithm = args.pop("method", "shapley"), args.pop("order", None)
        sources = [(i.get("result_id") or i.get("source_id"), i.get("description_revision"))
                   for i in run["inputs"]]
        return (run["session_id"], sources, args), algorithm
    before, after = identity(previous), identity(current)
    return bool(before and after and before[0] == after[0] and before[1] != after[1])


def prior_model_reports(store, attempt, training, policy=None, allocation=None, answer_id=None):
    """Read the exact earlier answer, otherwise only its immediate predecessor."""
    sid = attempt["session_id"]
    # 重建旧轮审核时，后续同源同名训练也不能成为该轮的前史。
    prior = next(iter(list_session_answers(store, sid, 1, before_request_id=attempt["request_id"],
                                           answer_id=answer_id)), None)
    if not prior or prior["session_id"] != sid:
        return []
    answer = read_answer(store, prior["answer_id"])
    if not answer:
        return []
    scope = _training_scope(training, sid)
    found, strategies, allocations = {}, {}, {}
    for ref in answer["products"]:
        if not (ref.endswith(":model_report") or policy and ref.endswith(":recourse")
                or allocation and ref.endswith((":product", ":product_effects"))):
            continue
        try:
            view = read_ref(store, sid, ref, load=False)
        except KratosError:
            continue
        stats = view["meta"].get("stats", {})
        if allocation and view["status"] == "available" and ref.endswith((":product", ":product_effects")):
            previous = read_execution(store, view["execution_id"])
            if _allocation_revision(previous, allocation):
                allocations.setdefault(view["execution_id"], []).append(view)
        if policy and view["status"] == "available":
            previous = read_execution(store, view["execution_id"])
            if previous and previous["session_id"] == sid and _policy_revision(previous, policy):
                strategies.setdefault(view["execution_id"], []).append(view)
        if (scope and view["status"] == "available" and view["kind"] == "summary"
                and stats.get("version") == view["execution_id"]
                and _training_scope(read_execution(store, view["execution_id"]), sid) == scope):
            found[view["execution_id"]] = view
    found = list(found.values()) if len(found) == 1 else []
    for matches in (strategies, allocations):
        if len(matches) == 1:
            found.extend(next(iter(matches.values())))
    return found


def origin_question(store, session_id: str, execution: dict, readable_sources: dict) -> str | None:
    """User wording for a reused single-source calculation, never the former author's interpretation."""
    if execution.get("session_id") != session_id or len(execution["inputs"]) != 1:
        return None
    source = execution["inputs"][0]
    if not source.get("source_id") or readable_sources.get(source["source_id"]) != source["ref"]:
        return None
    original = read_attempt(store, execution["attempt_id"])
    if (not original or original["session_id"] != session_id or original["state"] != "committed"
            or original["request_id"] != execution["request_id"]):
        return None
    return original["question"]


def execution_coverage(execution: dict, output: dict, views: dict[str, dict],
                       readable_sources: dict[str, str]) -> dict | None:
    """从执行回执投影实际输入与结果的覆盖摘要。"""
    if execution["spec"].get("method") == "multi.sources@1":
        return execution["receipt"].get("sample")
    if execution["spec"].get("method") == "join.tables@1":
        return _join_coverage(execution, output, readable_sources)
    if execution["mode"] != "method" or execution["status"] != "completed" or len(execution["inputs"]) != 1:
        return None
    method = execution["spec"].get("method")
    if method not in ("transform.table@1", "aggregate.groups@1"):
        return None
    bound = execution["inputs"][0]
    input_ref = bound.get("ref")
    parent_ref = bound.get("result_id")
    if parent_ref:
        parent = views.get(parent_ref)
        if (input_ref != parent_ref or output["parents"] != [parent_ref]
                or not parent or parent["kind"] != "table"
                or parent["row_count"] != bound.get("row_count")):
            return None
    else:
        source_id = bound.get("source_id")
        if (not input_ref or output["parents"] or output["depends"] != [source_id]
                or readable_sources.get(source_id) != input_ref):
            return None
    if not _single_source_view(output, views, readable_sources):
        return None

    receipt = execution["receipt"]
    sample, effects = receipt.get("sample") or {}, receipt.get("effects") or {}
    input_rows, output_rows = sample.get("input_rows"), sample.get("output_rows")
    if (type(input_rows) is not int or type(output_rows) is not int or not 0 <= output_rows <= input_rows
            or input_rows != bound.get("row_count") or output_rows != output["row_count"]):
        return None
    coverage = {"input_ref": input_ref, "result_ref": output["ref"], "input_rows": input_rows}
    if method == "transform.table@1":
        members = effects.get("output_input_rows")
        if (not isinstance(members, list) or _covered_row_count(members, input_rows) != output_rows
                or sample.get("excluded_rows") != input_rows - output_rows):
            return None
        projection = _transform_filters_and_lineage(effects.get("steps"))
        if projection is None:
            return None
        filters, lineage = projection
        recorded = effects.get("column_lineage")
        if recorded == lineage and output.get("columns") == list(lineage):
            coverage["result_column_lineage"] = recorded
        return {**coverage, "output_rows": output_rows, "excluded_rows": input_rows - output_rows,
                "filters": filters}

    groups, total_groups = effects.get("groups"), sample.get("groups_total")
    if (not isinstance(groups, list) or len(groups) != output_rows or type(total_groups) is not int
            or not output_rows <= total_groups <= input_rows or sample.get("groups_omitted") != total_groups - output_rows):
        return None
    if not all(isinstance(group, dict) and isinstance(group.get("input_rows"), list) for group in groups):
        return None
    returned_rows = _covered_row_count(chain.from_iterable(group["input_rows"] for group in groups), input_rows)
    args = execution["spec"].get("args") or {}
    outside = effects.get("outside_window") if "calendar" in args else []
    if not isinstance(outside, list) or returned_rows is None:
        return None
    calendar = args.get("calendar") or {}
    excluded = effects.get("incomplete", []) if calendar.get("coverage") == "complete" else []
    if not isinstance(excluded, list) or not all(isinstance(g, dict) and isinstance(g.get("input_rows"), list)
                                                  for g in excluded):
        return None
    candidates = total_groups - len(excluded)
    if excluded:
        outside = [*outside, *(row for g in excluded for row in g["input_rows"])]
    if outside and _covered_row_count(chain(outside, *(group["input_rows"] for group in groups)), input_rows) is None:
        return None
    if candidates == output_rows and returned_rows + len(outside) != input_rows:
        return None
    group_limit = args.get("limit")
    if group_limit is None:
        if output_rows != candidates:
            return None
    elif type(group_limit) is not int or group_limit < 1 or output_rows != min(group_limit, candidates):
        return None
    if calendar:
        # Actual bounds come solely from the executed members, never from a
        # calendar bucket's label, including when ranking removed groups.
        for field in ("source_dates", "included_dates"):
            if field in effects:
                coverage[field] = effects[field]
        if excluded:
            coverage["incomplete_groups_excluded"] = len(excluded)
        partial = [(i, g) for i, g in enumerate(groups)
                   if "first_observed" in g and g["first_observed"] != g["key"].get(calendar["column"])]
        if partial:
            coverage["late_starts"] = [{"row": i + 1, "observed": [g["first_observed"], g["last_observed"]]}
                                       for i, g in partial[:2]]
            coverage["late_start_count"] = len(partial)
    # 该版本按输入行划分互斥分组，空键也成组。按组度量的非空、有限值及去重另用实际统计。
    return {**coverage, "grouped_input_rows": input_rows - len(outside), "total_groups": total_groups,
            **({"calendar": args["calendar"], "excluded_rows": len(outside)} if "calendar" in args else {}),
            "output_groups": output_rows, "input_rows_in_output_groups": returned_rows,
            **({"group_limit": group_limit} if group_limit is not None else {}),
            **({"order_by": args["order_by"]} if args.get("order_by") else {})}


def _join_coverage(execution, output, readable_sources):
    receipt = execution["receipt"]
    sample = receipt["sample"]
    pairs = receipt["effects"]["row_pairs"]
    if len(pairs) != output["row_count"] or execution["spec"]["args"]["how"] != sample["how"]:
        return None
    inputs = {item["name"]: item for item in execution["inputs"]}
    sides = ("left", "right")
    coverage = {}
    for index, side in enumerate(sides):
        bound = inputs[execution["spec"]["args"][side]]
        if bound.get("source_id") and (bound["source_id"] not in output["depends"]
                                       or readable_sources.get(bound["source_id"]) != bound["ref"]):
            return None
        if bound.get("result_id") and bound["result_id"] not in output["parents"]:
            return None
        actual = sample[side]
        covered = {pair[index] for pair in pairs if pair[index] is not None}
        if actual["ref"] != bound["ref"] or actual["input_rows"] != bound["row_count"] or any(
            type(position) is not int or not 1 <= position <= bound["row_count"] for position in covered
        ):
            return None
        coverage[side] = {**actual, "output_input_rows": len(covered),
                          "excluded_input_rows": bound["row_count"] - len(covered)}
    return {**sample, **coverage, "result_ref": output["ref"], "result_column_lineage": receipt["effects"]["column_lineage"],
            "row_pairs_sample": pairs[:10], "row_pairs_omitted": max(0, len(pairs) - 10)}


def _transform_filters_and_lineage(steps) -> tuple[list[dict], dict[str, str]] | None:
    """按回执顺序追踪各次筛选和最终输出所对应的输入列。"""
    if not isinstance(steps, list) or not steps or not all(isinstance(step, dict) for step in steps):
        return None
    initial = steps[0].get("input_columns")
    if not _receipt_columns(initial):
        return None
    lineage = dict(zip(initial, initial, strict=True))
    filters = []
    for step in steps:
        before, after = step.get("input_columns"), step.get("output_columns")
        if before != list(lineage) or not _receipt_columns(after):
            return None
        op = step.get("op")
        if op == "rename":
            # 重命名只改列名，列位置不变。逐步取回执，保留连续重命名和同一步交换的含义。
            if len(after) != len(before):
                return None
            lineage = dict(zip(after, lineage.values(), strict=True))
        elif op == "select":
            if not all(column in lineage for column in after):
                return None
            lineage = {column: lineage[column] for column in after}
        elif op not in ("sort", "filter", "distinct_rows") or before != after:
            return None

        if op == "distinct_rows":
            if not isinstance(step.get("duplicates"), list) or not {"input_rows", "output_rows"} <= step.keys():
                return None
            filters.append({"op": op, "columns": list(lineage.values()), "input_rows": step["input_rows"],
                            "output_rows": step["output_rows"], "duplicates": len(step["duplicates"])})
        if op == "filter":
            origins = _filter_origins(step.get("where"), lineage)
            unknown = step.get("unknown_input_rows")
            if origins is None or not isinstance(unknown, list) or not {"input_rows", "output_rows"} <= step.keys():
                return None
            filters.append({"where": step["where"], "column_lineage": origins,
                            "input_rows": step["input_rows"], "output_rows": step["output_rows"],
                            "unknown_condition_rows": len(unknown)})
    return filters, lineage


def _receipt_columns(columns) -> bool:
    return (isinstance(columns, list) and all(isinstance(column, str) for column in columns)
            and len(set(columns)) == len(columns))


def _filter_origins(condition, lineage: dict[str, str]) -> dict[str, str] | None:
    if not isinstance(condition, dict):
        return None
    column = condition.get("column")
    if isinstance(column, str) and column in lineage:
        return {column: lineage[column]}
    if len(condition) != 1:
        return None
    op, children = next(iter(condition.items()))
    if op not in ("all", "any") or not isinstance(children, list) or not children:
        return None
    columns = {}
    for child in children:
        origins = _filter_origins(child, lineage)
        if origins is None:
            return None
        columns.update(origins)
    return columns


def _covered_row_count(positions: Iterable[int], input_rows: int) -> int | None:
    """成员位置必须逐条对应实际输入，同一行不能计两次。"""
    seen = bytearray(input_rows)
    count = 0
    for position in positions:
        if type(position) is not int or not 1 <= position <= input_rows or seen[position - 1]:
            return None
        seen[position - 1] = 1
        count += 1
    return count


def _single_source_view(view: dict, views: dict[str, dict], readable_sources: dict[str, str]) -> bool:
    """沿本次已有的可读证据走到一个源版，不扩大取材范围。"""
    seen = set()
    while view["status"] == "available" and view["ref"] not in seen:
        seen.add(view["ref"])
        if not view["parents"]:
            return len(view["depends"]) == 1 and view["depends"][0] in readable_sources
        if view["depends"] or len(view["parents"]) != 1:
            return False
        view = views.get(view["parents"][0])
        if view is None:
            return False
    return False


FORMATS = {("table", "csv"): "text/csv; charset=utf-8", ("chart", "html"): "text/html; charset=utf-8"}


def download(store, session_id: str, ref: str, fmt: str, answer_id: str | None = None) -> dict:
    """从登记的表与结构化图声明产出实际文件。图的数据表只按图记录里的 data_ref 解析，不接受改绑。"""
    view = read_ref(store, session_id, ref, delivered=True)
    ref = view["ref"]
    if not answer_id and branch_has_result(store, session_id, ref):
        raise Invalid("下载继承文件需要原答复身份", ["answer_id"])
    if view["status"] != "available":
        if view["kind"] == "chart" and view["status"] in ("missing", "corrupt"):
            error = Missing if view["status"] == "missing" else Corrupt
            raise error(view["reason"])
        raise Denied(view["status"], view["reason"] or f"结果当前不可用（{view['status']}）")
    if not answer_id:
        answer_id = result_origin_answer_id(store, session_id, ref)
        if not answer_id:
            raise Unavailable("无法定位该文件的原始答复")
    answer = _download_answer(store, session_id, ref, answer_id)
    file = _render_download(store, session_id, view, fmt, answer)
    current = _download_answer(store, session_id, ref, answer_id, fmt)
    if view["kind"] == "chart" and _chart_explanation(answer, ref) != _chart_explanation(current, ref):
        raise Denied("revoked", "图的正式说明当前不可读")
    return file


def _render_download(store, session_id, view, fmt, answer):
    """Read or render an already authorized file. The caller rechecks before sending bytes."""
    ref = view["ref"]
    registered = view["meta"].get("formats")
    if registered is not None:
        file = registered.get(fmt)
        if file is None:
            raise Invalid(f"该结果未登记 {fmt.upper()} 文件", ["fmt"])
        _require_answer_format(answer, ref, fmt)
        if file["status"] == "failed":
            raise ExportFailed(file["error"])
        data = get_artifact(store, file["sha256"])
        return {**file, "data": data}
    if (view["kind"], fmt) not in FORMATS:
        raise Invalid(f"{view['kind']} 结果不提供 {fmt} 文件", ["fmt"])
    _require_answer_format(answer, ref, fmt)
    title = view["meta"].get("title") or ref.rsplit(":", 1)[-1]
    if fmt == "csv":
        data = _table_exports.csv_bytes(view["data"])
        return _file(data, "csv", title, FORMATS[view["kind"], fmt])
    chart = view["meta"]["chart"]
    table_ref = view["meta"]["data_ref"]
    table = read_ref(store, session_id, table_ref, delivered=True)
    if table["status"] == "revoked" and delivered_result(store, session_id, ref):
        # Chart-only delivery. This internal table is never returned by a page request.
        table = _record_view(store, session_id, read_result(store, table_ref), load=True, retained=True)
    if table["status"] != "available" or table["kind"] != "table":
        raise Denied(table["status"], "图依赖的数据表当前不可读，未渲染")
    explanation = _chart_explanation(answer, ref)
    data = chart_html(table["data"], chart, title, table.get("scope") or "", table["ref"], explanation)
    return _file(data, "html", title, FORMATS[view["kind"], fmt])


def _download_answer(store, session_id, ref, answer_id, fmt=None):
    view = answer_view(store, session_id, answer_id)
    if ref not in view["products"]:
        raise Unavailable("该答复没有当前可读的指定结果")
    if fmt is not None:
        _require_answer_format(view, ref, fmt)
    return view


def _require_answer_format(view, ref, fmt):
    result = next(product for product in view["product_views"] if product["ref"] == ref)
    if not any(file["format"] == fmt for file in result["files"]):
        raise Unavailable("该文件格式未由此答复交付")


def _chart_explanation(view, ref):
    placements = {item["block"] for item in view["items"] if item["kind"] == "chart"
                  and item["state"] == "delivered" and item.get("ref") == ref}
    return [replace_citations(block["text"], lambda _: "").strip() for block in view["blocks"]
            if ref in block["refs"] and (not placements or block["id"] in placements)]


def _file(data: bytes, extension: str, title: str, media_type: str) -> dict:
    return {"data": data, "media_type": media_type, "filename": _table_exports.filename(title, extension)}


def result_files(store, view: dict) -> list[dict]:
    """Use the same format and artifact checks for coverage and the published download list."""
    formats = view["meta"].get("formats")
    if formats is None:
        return [{"format": fmt, "status": "available"} for kind, fmt in FORMATS if kind == view["kind"]]
    files = []
    for file in formats.values():
        if file["status"] == "available":
            try:
                get_artifact(store, file["sha256"])
            except (Missing, Corrupt) as error:
                state = "missing" if isinstance(error, Missing) else "corrupt"
                file = {**file, "status": state, "error": str(error)}
        files.append(file)
    return files


def chart_html(table: dict, chart: dict, title: str, scope: str, data_ref: str | None = None, explanation=()) -> bytes:
    """应用按已登记数据与图声明渲染 Plotly HTML；脚本内嵌，文件离线可打开。"""
    import plotly.graph_objects as go
    from html import escape
    from textwrap import wrap

    columns, rows = table["columns"], table["rows"]
    x_index, y_index = columns.index(chart["x"]), columns.index(chart["y"])
    xs = [row[x_index] for row in rows]
    ys = [row[y_index] for row in rows]
    kind, notes, meta = chart["kind"], [], {"data_ref": data_ref}
    if kind == "mechanism":
        # Use ordinary Plotly primitives so the saved chart and offline PNG/PDF
        # share exactly the same nodes, edge directions, labels and status.
        path = chart["path"]
        figure = go.Figure(go.Scatter(x=[0], y=[0], mode="markers", marker={"opacity": 0},
                                      hoverinfo="skip", showlegend=False))
        end = len(path)
        parallel = chart.get("layout") == "parallel"
        observed_text = chart["observed"]
        if parallel and chart.get("show_points") and len(xs) <= 6:
            labels = [str(x) for x in xs]
            if (all(re.fullmatch(r"\d{4}-\d{2}-\d{2}", x) for x in labels)
                    and len({x[:4] for x in labels}) == 1):
                labels = [x[5:] for x in labels]
            points = [f"{x}　{'缺失' if y is None else _text(y)}" for x, y in zip(labels, ys, strict=True)]
            if all(len(line) <= 15 for line in points) and len(chart["metric"]) <= 15:
                observed_text = "\n".join([chart["metric"], *points])
        for i, label in enumerate([*path, observed_text]):
            observed = i == end
            color = OK if observed else WARN
            fill = "#e9f7f2" if observed else "#fff4e3"
            x, y = (0.5, end-i)
            if parallel:
                x, y = (0.77, (end-1)/2) if observed else (0.23, end-1-i)
            status = "已观察" if observed else f"待验证 {i+1}"
            short = str(label) if len(str(label)) <= 64 else str(label)[:61] + "…"
            lines = label.splitlines() if observed and observed_text != chart["observed"] else wrap(short, 17 if parallel else 32)
            text = f"<b>{status}</b><br>" + "<br>".join(escape(t) for t in lines)
            figure.add_annotation(x=x, y=y, text=text, showarrow=False, bordercolor=color,
                                  bgcolor=fill, borderpad=7, font={"color": color, "size": 13})
            if parallel and not observed:
                figure.add_annotation(x=0.61, y=(end-1)/2 + (y-(end-1)/2)*0.18, ax=0.39, ay=y,
                                      axref="x", ayref="y", arrowhead=2, arrowwidth=1.6,
                                      arrowcolor=NEUTRAL, text="")
            if not parallel and i:
                figure.add_annotation(x=0.5, y=y+0.38, ax=0.5, ay=y+0.68, axref="x", ayref="y",
                                      arrowhead=2, arrowwidth=1.6, arrowcolor=NEUTRAL, text="")
        figure.update_xaxes(range=[0, 1], visible=False, fixedrange=True)
        figure.update_yaxes(range=[-0.52, end-0.48 if parallel else end+0.48], visible=False, fixedrange=True)
        meta.update(path=path, layout=chart.get("layout", "chain"), needs=chart["needs"], observed=chart["observed"])
    elif kind == "histogram":
        ends = [row[columns.index(chart["bin_end"])] for row in rows]
        widths = [end - start for start, end in zip(xs, ends, strict=True)]
        centers = [start + width / 2 for start, width in zip(xs, widths, strict=True)]
        bounds = [[start, end, "]" if index == len(xs) - 1 else ")"]
                  for index, (start, end) in enumerate(zip(xs, ends, strict=True))]
        figure = go.Figure(data=[go.Bar(x=centers, y=ys, width=widths, customdata=bounds,
            hovertemplate="[%{customdata[0]}, %{customdata[1]}%{customdata[2]}<br>频数 %{y}<extra></extra>")])
        meta["valid_count"] = sum(ys)
        notes.append(f"左闭右开，末桶含右端点。已登记频数总计 {meta['valid_count']}。")
    elif kind == "pie":
        figure = go.Figure(go.Pie(labels=[_text(value) for value in xs], values=ys))
    else:
        group_index = columns.index(chart["group"]) if "group" in chart else None
        groups = {}
        for row in rows:
            group = row[group_index] if group_index is not None else None
            groups.setdefault((type(group), group), []).append(row)
        styles = chart.get("styles", {})
        traces = []
        for (_, group), picked in groups.items():
            x_values = [row[x_index] for row in picked]
            y_values = [row[y_index] for row in picked]
            label = (_text(group) if group is not None else "缺失") if group_index is not None else None
            trace_meta = {"group": group} if group_index is not None else None
            style = styles.get(label, {})
            common = dict(name=style.get("name", label), meta=trace_meta)
            if kind == "scatter" and chart.get("z") in columns:
                z_values = [row[columns.index(chart["z"])] for row in picked]
                traces.append(go.Scatter3d(x=x_values, y=y_values, z=z_values, mode="markers", **common))
            elif kind == "bar":
                traces.append(go.Bar(x=x_values, y=y_values, marker_color=_colour(style), **_legend(style), **common))
            else:
                mode = style.get("mode") or ("markers" if kind == "scatter" else "lines+markers")
                if style.get("markers") and "markers" not in mode:
                    mode += "+markers"
                traces.append(go.Scatter(x=x_values, y=y_values, connectgaps=False, mode=mode, line=_line(style),
                                         marker={"color": _colour(style)} if _colour(style) else None,
                                         **_legend(style), **common))
            if missing := [str(x) for x, y in zip(x_values, y_values, strict=True) if y is None]:
                notes.append(f"{label + ' · ' if label else ''}缺值：{'、'.join(missing)}。")
        if chart.get("illustration") == "example" and chart.get("baseline") in columns:
            baseline = chart["baseline"]
            traces[0].name = chart["y"]
            original = [row[columns.index(baseline)] for row in rows]
            if kind == "bar":
                traces.append(go.Bar(x=xs, y=original, name=baseline, marker_color=PALETTE[2]))
            else:
                traces.append(go.Scatter(x=xs, y=original, name=baseline, connectgaps=False,
                                         mode="lines+markers", line={"dash": "dash", "color": PALETTE[2]}))
        figure = go.Figure(traces)
        if chart.get("statistical"):
            for guide in dict.fromkeys(chart.get("guides", [])):
                figure.add_hline(y=guide, line_dash="dot", line_color=TEXT_3 if not guide else WARN,
                                 annotation_text=f"{guide:.5g}", annotation_position=_guide_position(ys, guide),
                                 annotation_font_color=TEXT_2)
            if "low" in chart:
                lows = [row[columns.index(chart["low"])] for row in rows]
                highs = [row[columns.index(chart["high"])] for row in rows]
                for trace, picked in zip(figure.data, groups.values(), strict=True):
                    def errors(bound, sign):
                        return [None if row[columns.index(bound)] is None or row[y_index] is None else
                                sign*(row[columns.index(bound)]-row[y_index]) for row in picked]
                    trace.update(error_y=dict(type="data", symmetric=False, visible=True,
                                              array=errors(chart["high"], 1), arrayminus=errors(chart["low"], -1)))
                for label, y, left, right in zip(xs, ys, lows, highs):
                    if y is not None:
                        lo = f"{left:.6g}" if left is not None else "未估"
                        hi = f"{right:.6g}" if right is not None else "未估"
                        notes.append(f"{label} · {y:.6g}，下界 {lo}，上界 {hi}。")
            if kind == "line" or kind == "scatter" and "guides" in chart:
                for trace in figure.data:
                    trace.update(mode=trace.mode+"+text", textposition="middle right" if kind == "scatter" else "top center",
                                 text=["" if v is None else f"{v:.4g}" for v in trace.y], cliponaxis=False)
            figure.update_xaxes(automargin=True)
            figure.update_yaxes(automargin=True)
        if chart.get("individual"):
            # 逐条个体线（如 ICE）：同一个安静的灰色，不占图例，悬停显示是哪一条。
            for trace in figure.data:
                trace.update(mode="lines", line={"color": NEUTRAL, "width": 1}, opacity=0.5, showlegend=False,
                             hovertemplate="%{fullData.name}：%{y:.4g}<extra></extra>")
        if "labels" in chart and chart["labels"] in columns:
            for trace, picked in zip(figure.data, groups.values(), strict=True):
                trace.update(mode=trace.mode+"+text", textposition="top center", cliponaxis=False,
                             text=[str(row[columns.index(chart["labels"])]) for row in picked])
        if xs and all(isinstance(value, str) for value in xs):
            if form := _time_format(xs):
                # 真正的时间轴：点全部保留，刻度自动稀疏，缺期按真实间隔留空。
                figure.update_xaxes(type="date", tickformat=form, hoverformat="%Y-%m-%d",
                                    nticks=min(12, len(set(xs))))
            else:
                figure.update_xaxes(type="category")  # 文本刻度（如按天）逐项标出，不当成时间轴
        for line in chart.get("vlines", []):
            figure.add_vline(x=line["at"], line_dash="dot", line_color=TEXT_3, annotation_text=line["label"],
                             annotation_position="top left", annotation_font_color=TEXT_2)
    if kind == "dendrogram":
        labels = chart["leaves"]
        step = -(-len(labels) // 40)  # 叶子多时隔行标注，读得出又不叠成一团
        figure.update_xaxes(tickmode="array", tickvals=[5 + 10*i for i in range(0, len(labels), step)],
                            ticktext=labels[::step])
        figure.update_layout(showlegend=False)
        if cut := chart.get("cut"):
            figure.add_hline(y=cut["at"], line_dash="dot", line_color=WARN, annotation_text=cut["label"],
                             annotation_position="top right", annotation_font_color=WARN)
    if chart.get("z") in columns:
        figure.update_layout(scene=dict(xaxis_title=chart.get("x_title", chart["x"]),
                                        yaxis_title=chart.get("y_title", chart["y"]), zaxis_title=chart["z"]))
    units = table.get("column_units") or {}
    y_axis = chart["y"]
    if chart.get("illustration") == "example" and chart.get("baseline"):
        y_axis = "观察值与假设值"
    unit = chart.get("y_unit") or units.get(chart["y"]) or chart.get("unit")
    figure.update_layout(
        title={"text": title},
        xaxis_title=_titled(chart.get("x_title", chart["x"]), chart.get("x_unit") or units.get(chart["x"])) or None,
        yaxis_title=_titled(chart.get("y_title", y_axis), unit) or None,
        template="plotly_white", font={"family": FONT, "size": 12, "color": TEXT_2}, colorway=list(PALETTE),
        margin={"l": 48, "r": 24, "t": 56, "b": 40}, meta=meta)
    if chart.get("illustration"):
        lines = wrap(title if len(title) <= 48 else title[:47] + "…", 25)
        figure.update_layout(title={"text": "<br>".join(escape(t) for t in lines), "font": {"size": 16}},
                             margin={"t": 40 + len(lines) * 20})
    plot = figure.to_html(full_html=False, include_plotlyjs=True, default_height="420px", div_id="kratos-chart")
    page = ("<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'><title>" + escape(title)
            + "</title><meta name='kratos-chart-palette' content='" + ",".join(PALETTE) + "'></head><body style='font-family: " + FONT
            + "; max-width: 960px; margin: 24px auto;'>"
            + plot + "".join(f"<p>{escape(item)}</p>" for item in (scope, *notes) if item)
            + "".join(f"<p data-answer-explanation>{escape(item)}</p>" for item in explanation if item)
            + "</body></html>")
    return page.encode("utf-8")


def report_snapshot(store, session, answer_id):
    from data_kratos.evidence._reports import capture
    return capture(store, session, answer_id)


def answer_view(store, session_id: str, answer_id: str) -> dict:
    """按已提交的范围读取答复，检查其自身资源。"""
    record = read_answer(store, answer_id)
    if record is None:
        raise Unavailable(f"正式答复不存在：{answer_id}")
    return _scoped_answer(store, session_id, record)


def reproduction_materials(store, session_id, answer_id, selected, include_files):
    from data_kratos.evidence._reproduction import materials

    return materials(store, session_id, answer_id, selected, include_files)


def reproduction_current(store, session_id, answer_id, scope):
    from data_kratos.evidence._reproduction import still_current

    return still_current(store, session_id, answer_id, scope)


def answer_usage(store, session_id, answer_id):
    from data_kratos.evidence._reproduction import answer_usage as summarize

    return summarize(store, session_id, answer_id)


def request_answer_view(store, session_id: str, request_id: str) -> dict | None:
    record = read_request_answer(store, request_id)
    if record is None:
        return None
    return _scoped_answer(store, session_id, record)


def _scoped_answer(store, session_id: str, record: dict) -> dict:
    if not _answer_in_scope(store, session_id, record):
        raise Denied("other_session", "该答复属于其他会话")
    return _project(store, record["session_id"], record)


def _answer_in_scope(store, session_id: str, record: dict) -> bool:
    return record["session_id"] == session_id or branch_has_answer(store, session_id, record["answer_id"])


def session_answers(store, session_id: str, limit: int = 5, *, inherited: bool = False) -> list[dict]:
    """会话内最近正式答复的定位信息：身份、原问和交付状态。"""
    return list_session_answers(store, session_id, limit, inherited=inherited)


def history_answer_refs(store, session_id: str, request_id: str) -> tuple[dict, set[str]]:
    """For a closed history index, expose only the original answer and results that are still readable."""
    record = read_request_answer(store, request_id)
    if record is None or not _answer_in_scope(store, session_id, record):
        return {}, {"unavailable"}
    losses: set[str] = set()
    view = _project(store, record["session_id"], record, losses=losses)
    if view["redacted"]:
        losses.add("narrowed")
    if (losses or view["redacted"]) and not (view["blocks"] or view["products"]):
        return {}, losses
    return {"answer": f"answer:{view['answer_id']}", "results": view["products"]}, losses


def published_result_answers(store, session_id: str, refs: set[str]) -> list[dict]:
    """定位精确引用所在的正式答复，只读登记关系；结果与原文另按当前授权核验。"""
    return [{"answer_id": record["answer_id"], "products": refs.intersection(record["products"]),
             "citations": {cite: ref for block in record["blocks"] for cite, ref in zip(block["cites"], block["refs"])
                           if ref in refs}}
            for record in answers_using_results(store, session_id, refs)]


def source_refs(store, source_ids) -> dict[str, str]:
    """源版身份到确切来源引用（source:名称:vN）的对应；已不存在的源版不在结果里。"""
    refs = {}
    for source_id in source_ids:
        record = read_source(store, source_id)
        if record:
            refs[source_id] = source_ref(record["name"], record["version"])
    return refs


def source_preview(store, session_id: str, source_id: str, limit: int, offset: int = 0, *, columns=None) -> dict:
    """指定位置的真实预览，供审核核对据预览作答的候选：按当前授权读取。

    返回来源引用、名称、列、行数（按字典的行）。
    """
    record = check_read_access(store, session_id, source_id)
    page, _ = inspect_version(store, session_id, source_ref(record["name"], record["version"]), limit, offset, columns=columns)
    columns = page["columns"]
    return {"ref": page["ref"], "name": page["name"], "columns": columns, "row_count": page["row_count"],
            "rows": [dict(zip(columns, row)) for row in page["rows"]]}


def _inherited_sources(store, session_id, result_refs):
    inherited = {}
    for ref in result_refs:
        try:
            source_ids_for_result = _result_source_ids(store, session_id, ref, strict=True)
        except KratosError:
            continue
        for source_id in source_ids_for_result:
            inherited.setdefault(source_id, []).append(ref)
    return inherited


def source_summaries(store, session_id: str, source_ids, adopted: dict, *, overview: bool = True,
                     result_refs: Iterable[str] = (), retained=False) -> list[dict]:
    """与本次审核证据相关的来源概况：名称、精确版本、行数、列，以及本次分析实际采用的已确认说明及其修订。

    分析绑定过的来源按逐次执行实际采用的修订回指。未采用的来源取当前修订。
    """
    inherited = None
    summaries = []
    for source_id in source_ids:
        try:
            source = read_source(store, source_id) if retained or result_refs else None
            owner = source["session_id"] if source else session_id
            if owner != session_id:
                # 只有跨会话的来源才需要沿已交付结果回查继承关系。
                if inherited is None:
                    inherited = _inherited_sources(store, session_id, result_refs)
                if not retained and source_id not in inherited:
                    continue
            record = source if retained and source else check_read_access(store, owner, source_id)
        except KratosError:
            continue
        brief = {"ref": source_ref(record["name"], record["version"])}
        if retained:
            denial = read_source_authorization(store, source_id)
            if denial:
                brief["status"] = "deleted" if denial.get("deleted") else "revoked"
        if owner != session_id:
            brief.update(source_id=source_id, result_refs=inherited.get(source_id, []))
        if overview:
            brief.update(name=record["name"], row_count=record["row_count"],
                         columns=[column["name"] for column in record["columns"]])
        revisions = adopted.get(source_id, {None: []})
        for revision, executions in sorted(revisions.items(), key=lambda pair: pair[0] or 0):
            description = (read_source_description(store, source_id, revision)
                           if revision is not None or source_id not in adopted else None)
            summaries.append({**brief,
                              "description": {key: description[key] for key in ("grain", "columns")} if description else None,
                              "description_revision": description["revision"] if description else revision,
                              **({"execution_ids": executions} if len(revisions) > 1 else {})})
    return sorted(summaries, key=lambda item: (item["ref"], item.get("source_id", "")))


def execution_revisions(executions) -> dict:
    """以实际执行为依据，聚合同一源版的各说明修订及其采用者。"""
    adopted = {}
    for execution in executions:
        for item in execution["inputs"]:
            if item.get("source_id"):
                revisions = adopted.setdefault(item["source_id"], {})
                used_by = revisions.setdefault(item.get("description_revision"), [])
                if execution["execution_id"] not in used_by:
                    used_by.append(execution["execution_id"])
    return adopted


AUDIT_BASIS_LOST = "答复正文或审核说明所依据的部分材料当前不可核对，相应内容未提供。"
FILE_PAGE_GAP = "用于作答的文件页当前不可读，相应内容未提供。"
_HOST_LOSS_NOTES = (AUDIT_BASIS_LOST, FILE_PAGE_GAP)


def audit_basis(messages) -> dict | None:
    """只从实际审核包提取精确的来源、结果和文件原件身份。"""
    try:
        payload = json.loads(messages[-1]["content"])
        evidence = payload["evidence"]
        if messages[-1]["role"] != "user" or not isinstance(evidence, list):
            return None
        confirmation = payload.get("confirmation") or {}
        refs = {ref for source in payload.get("sources", []) for ref in source.get("result_refs", [source["ref"]])}
        refs.update(confirmation.get("sources", ()))
        pages = set()
        for entry in evidence:
            if entry["kind"] == "file_page":
                pages.add((entry["ref"], entry["sha256"]))
            elif entry.get("ref"):
                refs.add(entry["ref"])
                if not entry["ref"].startswith("result:"):
                    refs.update(entry.get("sources", ()))
            else:
                refs.update(entry.get("sources", ()))
        if not all(isinstance(ref, str) and ref.startswith(("source:", "result:")) for ref in refs):
            return None
        card = confirmation.get("card_id")
        return {"refs": sorted(refs), "pages": [{"ref": ref, "sha256": digest} for ref, digest in sorted(pages)],
                **({"card": card} if card else {})}
    except (KeyError, IndexError, TypeError, AttributeError, ValueError):
        return None


def author_basis(store, session_id: str, messages, *, original=None, resume=None) -> dict:
    """沿实际发给作者的业务回包登记范围。目录、方法及已扣留回包不计入。"""
    refs = set((original or {}).get("refs", ()))
    pages = {(page["ref"], page["sha256"]) for page in (original or {}).get("pages", ())}
    answers, cards = set(), set()
    inherited = set((original or {}).get("inherited_answers", ()))
    if resume and resume.get("bindings"):
        refs.update(binding["ref"] for binding in resume["bindings"])
        refs.update(resume.get("result_refs", ()))
        cards.add(resume["card_id"])
    for message in messages:
        if message["role"] != "tool":
            continue
        try:
            packet = json.loads(message.get("content") or "")
        except ValueError:
            continue
        if not isinstance(packet, dict) or packet.get("withheld") or packet.get("error"):
            continue
        ref = packet.get("ref")
        if isinstance(ref, str):
            if ref.startswith("result:") or (ref.startswith("source:") and packet.get("rows")):
                refs.add(ref)
            elif ref.startswith(("file:source:", "file:result:")) and packet.get("content") and packet.get("sha256"):
                pages.add((ref, packet["sha256"]))
        for item in [*(packet.get("results") or []), *(packet.get("products") or [])]:
            if isinstance(item, dict) and str(item.get("ref", "")).startswith("result:"):
                refs.add(item["ref"])
        if packet.get("answer_id") and packet.get("body") and not packet.get("redacted"):
            answers.add(packet["answer_id"])
        if packet.get("card_id") and packet.get("questions"):
            cards.add(packet["card_id"])
    for answer_id in answers:
        answer = read_answer(store, answer_id)
        if not answer or not _answer_in_scope(store, session_id, answer):
            continue
        if "source_ids" in answer or answer["session_id"] != session_id:
            inherited.add(answer_id)
            continue
        review = answer["review"] or {}
        author = None if review.get("author_withheld") else review.get("author_basis")
        for scope in (author, _stored_audit_basis(store, session_id, answer)):
            if scope:
                refs.update(scope["refs"])
                pages.update((page["ref"], page["sha256"]) for page in scope["pages"])
                inherited.update(scope.get("inherited_answers", ()))
                if scope.get("card"):
                    cards.add(scope["card"])
    for card_id in cards:
        card = read_card(store, card_id)
        if card and card["session_id"] == session_id:
            refs.update(binding["ref"] for binding in card["bindings"])
    return {"refs": sorted(refs), "pages": [{"ref": ref, "sha256": digest} for ref, digest in sorted(pages)],
            **({"inherited_answers": sorted(inherited)} if inherited else {})}


def audit_sources(store, session_id: str, page_usable, *scopes: dict | None) -> set[str] | None:
    """按实际审材核当前读权，并给提交事务保留源版身份。"""
    if any(scope is None for scope in scopes):
        return None
    try:
        refs = {ref for scope in scopes for ref in scope["refs"]}
        pages = {(page["ref"], page["sha256"]) for scope in scopes for page in scope["pages"]}
        sources, results = set(), []
        for card_id in {scope["card"] for scope in scopes if scope.get("card")}:
            card = read_card(store, card_id)
            if not card or card["session_id"] != session_id:
                return None
            for binding in card["bindings"]:
                ref = binding["ref"]
                refs.add(ref)
        for ref in refs:
            if ref.startswith("source:"):
                sources.add(resolve_source(store, session_id, ref)["source_id"])
            elif ref.startswith("result:"):
                if not delivered_result(store, session_id, ref):
                    results.append(ref)
                elif read_ref(store, session_id, ref, load=False, delivered=True)["status"] != "available":
                    return None
            else:
                return None
        if not sources_are_readable(store, session_id, sources):
            return None
        sources.update(_result_source_ids(store, session_id, *results, strict=True))
        for ref, digest in pages:
            if not page_usable({"ref": ref, "sha256": digest}):
                return None
            sources.update(file_page_sources(store, session_id, ref))
        for answer_id in {identity for scope in scopes for identity in scope.get("inherited_answers", ())}:
            record = read_answer(store, answer_id)
            if not record or not _answer_in_scope(store, session_id, record):
                return None
            if "source_ids" in record:
                continue
            if record["session_id"] == session_id:
                return None
            owner = record["session_id"]
            previous = _saved_answer_sources(store, owner, record, lambda page: file_page_available(store, owner, page))
            if previous is None:
                return None
            sources.update(previous)
            sources.update(_result_source_ids(store, owner, *record["products"], strict=True))
    except (KratosError, KeyError, TypeError, AttributeError):
        return None
    return sources


def review_note_digest(note: str) -> str:
    return sha256(note.encode("utf-8")).hexdigest()


def _review_note(note: str, review: dict) -> bool:
    marked = review.get("note_digests")
    return marked is None or review_note_digest(note) in marked


def review_needs_basis(blocks: list[dict], notes: list[str], review: dict) -> bool:
    return review.get("state") in ("passed", "partial") and (bool(blocks) or any(_review_note(note, review) for note in notes))


def retained_review_content(blocks: list[dict], notes: list[str], review: dict,
                            review_visible: bool) -> tuple[list[dict], list[str]]:
    if review_visible:
        return blocks, notes
    # A citation identifies a result, without attesting to the rest of the prose.
    return [], [note for note in notes if note in _HOST_LOSS_NOTES or not _review_note(note, review)]


def _stored_request(store, session_id: str, attempt_id: str, call_id: str, purpose: str) -> dict:
    digest = read_model_request_sha(store, session_id, attempt_id, call_id, purpose)
    try:
        request = json.loads(get_artifact(store, digest)) if digest else None
        return request if isinstance(request, dict) else {}
    except (KratosError, TypeError, ValueError):
        return {}


def _stored_audit_basis(store, session_id: str, record: dict) -> dict | None:
    review = record["review"] or {}
    if "basis" in review or not review.get("call_id"):
        return review.get("basis")
    return audit_basis(_stored_request(store, session_id, record["attempt_id"], review["call_id"], "review").get("messages", []))


def _stored_author_basis(store, session_id: str, record: dict) -> dict | None:
    attempt_id = record["attempt_id"]
    attempt = read_attempt(store, attempt_id)
    facts = attempt["facts"] if attempt else {}
    candidate = facts.get("candidate") or {}
    if "input_basis" in candidate:
        return candidate["input_basis"]
    call_id = candidate.get("call_id")
    if not call_id:
        return None
    request = _stored_request(store, session_id, attempt_id, call_id, "analysis")
    if not request.get("messages"):
        return None
    original = None
    calls = facts.get("dispatches") or []
    if request.get("tools") is None and call_id in calls and (index := calls.index(call_id)):
        previous = _stored_request(store, session_id, attempt_id, calls[index - 1], "analysis")
        original = author_basis(store, session_id, previous.get("messages", []), resume=facts.get("resume"))
    return author_basis(store, session_id, request["messages"], original=original, resume=facts.get("resume"))


def _review_visible(store, session_id: str, record: dict, page_usable) -> bool:
    return _saved_answer_sources(store, session_id, record, page_usable) is not None


def _saved_answer_sources(store, session_id: str, record: dict, page_usable) -> set[str] | None:
    review = record["review"] or {}
    if "basis" not in review and review_needs_basis(record["blocks"], record["notes"], review):
        review = {**review, "basis": _stored_audit_basis(store, session_id, record)}
    if "author_basis" not in review and record["blocks"]:
        review = {**review, "author_basis": _stored_author_basis(store, session_id, record)}
    return answer_sources(store, session_id, {**record, "review": review}, page_usable)


def answer_sources(store, session_id: str, answer: dict, page_usable) -> set[str] | None:
    review = answer["review"]
    scopes = []
    if review.get("author_basis") and not review.get("author_withheld"):
        scopes.append(review["author_basis"])
    if review_needs_basis(answer["blocks"], answer["notes"], review):
        scopes.append(review.get("basis"))
    return audit_sources(store, session_id, page_usable, *scopes)


def delivery_after_loss(delivery: str, original_items: list[dict], visible_items: list[dict], delivered: bool) -> str:
    if not delivered:
        return "none"
    required = {item["id"] for item in original_items if item["required"]}
    if delivery == "full" and required and required <= {item["id"] for item in visible_items if item["state"] == "delivered"}:
        return "full"
    return "partial"


def prose_ids(blocks: list[dict]) -> set[str]:
    """正文覆盖只看原有文字，表格展开、标题、裸引用和附加检验不作证明。"""
    return {b["id"] for b in blocks if "investigation" not in b
            and (text := b.get("table_display", {}).get("prose", b["text"]))
            and not text.startswith("#") and replace_citations(text, lambda _: "").strip()}


def visible_delivery_item(item: dict, refs, blocks: set[str], prose_visible: bool, *, lost_prose=False) -> dict | None:
    independent_labels = {"table": "表格", "value": "数值", "summary": "统计摘要", "file": "文件"}
    ref, block = item.get("ref"), item.get("block")
    if lost_prose and item["kind"] == "text" and not block and item["state"] == "delivered":
        return None
    independent = bool(ref and item["kind"] in independent_labels and item["state"] == "delivered")
    if ref and ref not in refs:
        return None
    if not prose_visible and not independent:
        return None
    if block and block not in blocks:
        if not independent:
            return None
        item = {key: value for key, value in item.items() if key != "block"}
    if not prose_visible:
        item = {**item, "label": independent_labels[item["kind"]]}
    return item


def kept_parts(record: dict, usable, touched: bool = False, file_usable=None,
               review_visible: bool = True) -> tuple[list[dict], list[str], list[str], bool]:
    """返回当前可读的块、产物、备注及本次是否因文件页失效而生成说明。

    没有引用的块无法证明与失效产物无关，产物里有任何一个不可读时一并扣留。审核缺项备注是审核模型据证据写的，
    同样没有引用，按同一规则处理。答复没有任何产物时无从按依赖判断，``touched`` 给出它成文前是否读到过
    后来失权的材料：读到过的整份答复只留说明。
    """
    products = [ref for ref in record["products"] if usable(ref)]
    # A committed citation outside products is part of the retained text.
    # Reading that text neither needs nor grants access to the working artifact.
    def readable(ref):
        return ("source_ids" in record and ref not in record["products"]) or usable(ref)

    blocks = readable_blocks(record["blocks"], record["products"], readable)
    review = record["review"] or {}
    notes = list(record["notes"]) if products == record["products"] or review_needs_basis(
        record["blocks"], record["notes"], review) else []
    lost_page = False
    if file_usable is not None:
        reviewed = [block for block in blocks if all(file_usable(page) for page in block.get("file_pages", []))]
        lost_page = len(reviewed) != len(blocks)
        blocks = reviewed
    if not record["products"] and touched:
        blocks = []
        notes = [note for note in notes if note in _HOST_LOSS_NOTES]
    blocks, notes = retained_review_content(blocks, notes, review, review_visible)
    if lost_page:
        notes = [FILE_PAGE_GAP]
    elif FILE_PAGE_GAP in record["notes"] and FILE_PAGE_GAP not in notes:
        notes.append(FILE_PAGE_GAP)
    return blocks, products, notes, lost_page


def readable_blocks(blocks: list[dict], products: list[str], usable) -> list[dict]:
    """按当前依赖保留可读块。结果失效时，共同依赖未知的无引用块一并收回。"""
    affected = not all(usable(ref) for ref in products)
    return [block for block in blocks if all(usable(ref) for ref in block["refs"]) and (block["refs"] or not affected)]


def _legacy_independent_formats(blocks, views, candidate, delivery_items, notes, confirmed) -> set[tuple[str, str]]:
    """Recover legacy formats supported by the saved review and format records."""
    reviewed_refs, reviewed_blocks, aliases = set(), {}, {}
    for block in blocks:
        if block.get("action") in ("keep", "limit"):
            reviewed_refs.update(block["refs"])
            reviewed_blocks[block["id"]] = set(block["refs"])
            for cite, ref in zip(block["cites"], block["refs"]):
                aliases.setdefault(cite, set()).add(ref)
    declared = {item["id"]: item for item in candidate.get("items") or [] if item["kind"] == "file"}
    missing = {}
    delivered = {}
    for item in delivery_items:
        original = declared.get(item["id"])
        if item["kind"] != "file" or not original or not original.get("ref") or original.get("format") != item.get("format"):
            continue
        if item["state"] == "missing":
            missing.setdefault((original["ref"], item["format"]), []).append(item)
        elif item["state"] == "delivered" and (
                not original.get("block") or item["ref"] in reviewed_blocks.get(original["block"], ())):
            delivered.setdefault((item["ref"], item["format"]), {})[item["id"]] = original["ref"]

    allowed, candidates, technical_missing = set(), set(), set()
    for view in views:
        ref = view["ref"]
        if view["kind"] != "export" or ref not in reviewed_refs:
            continue
        # Missing and corrupt bytes still count as originally generated formats.
        generated = {(ref, f["format"]) for f in view["files"] if f["status"] != "failed"}
        saved = generated & delivered.keys()
        if not saved:
            continue
        identities = {ref, *(alias for pair in saved for alias in delivered[pair].values())} | {
            cite for cite, targets in aliases.items() if targets == {ref}}
        failures = set()
        for file in view["files"]:
            if file["status"] == "failed":
                for identity in identities:
                    for item in missing.get((identity, file["format"]), ()):
                        if item.get("missing") == file.get("error"):
                            failures.add((ref, file["format"]))
                            technical_missing.add(item["id"])
        verified = {(ref, file["format"]) for file in view["files"]
                    if (ref, file["format"]) in saved and all(
                        (ref, file["format"], item_id, file.get("sha256")) in confirmed
                        for item_id in delivered[ref, file["format"]])}
        if verified:
            allowed.update(verified | failures)
        if failures and saved == generated:
            candidates.update(saved | failures)
    # A retained result reference only suffices when the saved notes are fully explained by host failures.
    gaps = [f"{item['label']} · {item['missing']}" for item in delivery_items
            if item["required"] and item["id"] in technical_missing]
    if gaps and notes == ["未完成项：\n" + "\n".join(f"- {gap}" for gap in dict.fromkeys(gaps))]:
        allowed.update(candidates)
    return allowed


def investigation_sources(store, session_id, ref):
    """Follow table and chart parents even when the last execution took only result inputs."""
    return sorted(_result_source_ids(store, session_id, ref))


def _current_tests(store, session_id, blocks, answer_id):
    """Annotate the current reading separately. Never edit the signed answer or saved report."""
    records = [b["investigation"] for b in blocks if b.get("investigation")]
    if not records:
        return {}
    current = {v["source_id"] for v in list_sources(store, session_id) if v["readable"]}
    readings = []
    for r in records:
        valid = [link for link in r["links"] if current.issuperset(link["sources"])]
        live = {link["role"] for link in valid}
        stale = [link["ref"] for link in r["links"] if link not in valid]
        status = r.get("status", "建议")
        if stale:
            status = ("失效" if not valid or "claim" not in r else
                      "不可检验" if r.get("gap") else
                      "争议" if {"support", "against"} <= live else
                      "支持" if "support" in live else "反驳" if "against" in live else "未决")
        readings.append({**r, "key": f"{answer_id}#{r['id']}", "current_status": status, "stale_refs": stale})
    return {"investigations": readings}


def _project(store, session_id: str, record: dict, *, losses: set[str] | None = None) -> dict:
    """公开视图只带审核状态与扣留数量，审核理由等内部记录不外露。所沿用的来源说明按实际执行回指。"""
    cache: dict[str, dict] = {}
    pages = {}

    def usable(ref):
        if ref not in cache:
            try:
                if "source_ids" in record and ref in record["products"]:
                    member = read_result(store, ref)
                    cache[ref] = (_record_view(store, session_id, member, load=False, retained=True)
                                  if member else {"status": "missing"})
                else:
                    cache[ref] = read_ref(store, session_id, ref, load=False)
            except Unavailable:
                cache[ref] = {"status": "missing"}
            except Denied:
                cache[ref] = {"status": "other_session"}
        return cache[ref]["status"] == "available"

    def page_usable(page):
        key = (page["ref"], page["sha256"])
        if key not in pages:
            pages[key] = file_page_available(store, session_id, page)
        return pages[key]

    retained = "source_ids" in record
    review_visible = retained or _review_visible(store, session_id, record, page_usable)
    blocks, products, notes, lost_page = kept_parts(
        record, usable, touched=not retained and not record["products"] and _touched(store, session_id, record),
        file_usable=None if retained else page_usable, review_visible=review_visible)
    note_codes: dict[int, str | dict[str, str]] = {0: "result_file_page_unavailable"} if lost_page else {}
    withheld = (len(record["blocks"]) - len(blocks) + len(record["products"]) - len(products)
                + max(len(record["notes"]) - len(notes), 0))
    if not review_visible and (record["notes"] or blocks or products) and AUDIT_BASIS_LOST not in notes:
        note_codes[len(notes)] = "answer_basis_unavailable"
        notes.append(AUDIT_BASIS_LOST)
    states = {cache[ref]["status"] for ref in record["products"]}
    if "corrupt" in states:
        note_codes[len(notes)] = "result_artifact_corrupt"
        notes.append("部分登记结果的原件损坏，相应内容未显示。")
    if "missing" in states:
        note_codes[len(notes)] = "result_artifact_missing"
        notes.append("部分登记结果的原件缺失，相应内容未显示。")
    attempt = read_attempt(store, record["attempt_id"])
    facts = attempt["facts"] if attempt else {}
    views = [cache[ref] for ref in products]
    for view in views:
        view["files"] = result_files(store, view)
        view["meta"].pop("formats", None)
    delivery_items = facts.get("delivery_items") or []
    candidate = facts.get("candidate") or {}
    review = record["review"] or {}
    allowed = {(item["ref"], item["format"]) for item in delivery_items
               if item["kind"] == "file" and item["state"] == "delivered"}
    scoped = review.get("file_scoped_refs")
    legacy_unverified = False
    if scoped is None:
        old_file_review = (review.get("state") == "passed" and not candidate.get("body")
                           and delivery_items and all(item["kind"] == "file" for item in delivery_items))
        legacy_unverified = record["status"] in ("draft_empty", "review_incomplete", "stopped") or (
            review.get("state") == "passed" and not old_file_review and bool(record["notes"])
            and any(item["kind"] == "file" for item in delivery_items))
        scoped = list(products) if old_file_review else []
        if legacy_unverified:
            scoped = [view["ref"] for view in views if view["kind"] == "export"]
            allowed = set()
            if record["status"] == "complete" and review.get("state") == "passed":
                confirmed = read_legacy_file_reviews(store, record["answer_id"], review.get("call_id", ""))
                allowed = _legacy_independent_formats(record["blocks"], views, candidate, delivery_items, record["notes"], confirmed)
    file_loss = False
    for view in views:
        if view["ref"] in scoped:
            permitted = [file for file in view["files"] if (view["ref"], file["format"]) in allowed]
            if legacy_unverified and any(file["status"] == "available" and file not in permitted for file in view["files"]):
                file_loss = True
            view["files"] = permitted
    if losses is not None:
        losses.update(states - {"available"})
        losses.update(file["status"] for view in views for file in view["files"]
                      if file["status"] in ("missing", "corrupt"))
    available_files = {view["ref"]: {file["format"] for file in view["files"] if file["status"] == "available"}
                       for view in views}
    visible_blocks = {block["id"] for block in blocks}
    lost_prose = bool(prose_ids(record["blocks"]) - visible_blocks)
    items = []
    if file_loss:
        note_codes[len(notes)] = "result_legacy_file_unverified"
        notes.append("原答复的导出文件缺少可核对的逐项交付记录，未提供下载。")
    for original in delivery_items:
        item = visible_delivery_item(original, available_files, visible_blocks, review_visible, lost_prose=lost_prose)
        if item is None:
            continue
        ref = item.get("ref")
        if withheld and item["state"] != "delivered":
            continue
        if ref and item["kind"] == "file" and item["format"] not in available_files[ref]:
            missing = "所求文件当前不可下载。"
            item = {**item, "state": "missing", "missing": missing}
            if item["required"]:
                file_loss = True
                note_codes[len(notes)] = {"code": "result_file_unavailable", "label": item["label"]}
                notes.append(f"{item['label']} · {missing}")
        items.append(item)
    delivery = record["delivery"]
    if withheld or file_loss:
        remaining = bool(blocks or any(item["state"] == "delivered" for item in items) or any(
            view["kind"] != "export" or available_files[view["ref"]] for view in views))
        delivery = delivery_after_loss(delivery, delivery_items, items, remaining)
    executions = _answer_executions(store, session_id, products, cache)
    by_execution = {execution["execution_id"]: execution for execution in executions}
    for view in views:
        execution = by_execution.get(view["execution_id"])
        if execution is not None and execution["mode"] == "method":
            view["execution_method"] = execution["spec"]["method"]
            if view["kind"] == "summary" and view["execution_method"] == "total.sources@1":
                if text := source_total_text(view["meta"].get("stats", {})):
                    view["meta"]["summary_text"] = text
            view["execution_inputs"] = [item["ref"] for item in execution["inputs"]
                                        if (item.get("source_id") in view["depends"]
                                            or item.get("result_id") in view["parents"])]
        elif execution is not None and execution["mode"] == "python" and view["kind"] in {"value", "table", "chart"}:
            _python_method(view, execution["receipt"])
    adopted = execution_revisions(executions)
    for source_id, revision in (facts.get("descriptions") or {}).items():
        adopted.setdefault(source_id, {revision: []})
    for source_id in record.get("source_ids", []):
        adopted.setdefault(source_id, {None: []})
    notes.extend(detail for block in blocks for detail in block.get("basis", {}).values())
    body = "\n\n".join([block["text"] for block in blocks] + notes)
    body_withheld = not body and not products and bool(record["blocks"] or record["notes"])
    if body_withheld:
        body = REDACTED_NOTE  # 原有内容全部扣留、也没有产物可交：说明原因而不是留白
    return {"answer_id": record["answer_id"], "request_id": record["request_id"],
            "attempt_id": record["attempt_id"], "status": record["status"], "delivery": delivery,
            "created_at": record["created_at"], "body": body,
            **({"body_code": "answer_content_unavailable"} if body_withheld else {}),
            "blocks": blocks, "notes": notes, "products": products, "product_views": views, "items": items,
            **_current_tests(store, session_id, blocks, record["answer_id"]),
            **({"note_codes": note_codes} if note_codes else {}),
            "sources": source_summaries(store, session_id, adopted, adopted, overview=False, result_refs=products, retained=retained),
            "review": {"state": (record["review"] or {}).get("state"),
                       "withheld": len((record["review"] or {}).get("withheld") or [])},
            "redacted": withheld > 0,
            "citations": {cite: ref for block in blocks for cite, ref in zip(block["cites"], block["refs"])}}


def _python_method(view, receipt):
    """Project recorded operations. A custom script's reads are context only."""
    meta = view["meta"]
    inputs = observation_inputs(view["ref"], meta, view["parents"])
    if inputs is None:
        return  # Older records without per-output observations.
    version = receipt.get("versions", {}).get("python", "")
    method = f"Python {version}".strip()
    check = meta.get("execution_basis", {}).get("independent_check")
    if check:
        inputs = [check["source"]]
        if check["operation"] == "identity":
            method += " · 原样表"
        elif check["operation"] in {"sum", "row_count"}:
            rows = check["rows"]
            total = check["operation"] == "sum"
            expression = f"SUM(`{check['column']}`)" if total else "SIZE()"
            meta["calculations"] = [{"label": "求和" if total else "行数",
                                     "formula": f"{expression} = {meta['value']}",
                                     "unit": meta.get("unit", ""), "coverage": [rows, rows]}]
    elif not (meta.get("data_ref") or (meta.get("numerator") and meta.get("denominator"))):
        method += " · 未核实具体算式"
        if inputs:
            method += "，输入只列出声明前读过的数据和明确指定的父项"
    view.update(execution_method=method, execution_inputs=inputs)


def _answer_executions(store, session_id, products, known):
    """可见产物及其父结果回指的实际执行。不同产物可来自同一次执行。"""
    execution_ids, seen, pending = {}, set(), list(products)
    while pending:
        ref = pending.pop()
        if ref in seen:
            continue
        seen.add(ref)
        view = known.get(ref)
        if view is None:
            record = read_result(store, ref)
            if record is None or record["session_id"] != session_id:
                continue
            view = {"execution_id": record["execution_id"], "parents": _parents(record)}
        if "execution_id" not in view:
            continue
        execution_ids[view["execution_id"]] = None
        pending.extend(view["parents"])
    return [execution for identity in execution_ids if (execution := read_execution(store, identity)) is not None]


REDACTED_NOTE = "（部分内容依赖的数据已撤销读取或不可读，未提供。）"


WITHHELD = "这部分内容依赖的数据已撤销读取或不可读，本轮未提供。"
DRAFT_WITHHELD = "此前被输出长度截断的草稿所依赖的结果已撤销读取或不可读，本轮未提供。"
MESSAGE_KEYS = ("role", "content", "tool_calls", "tool_call_id")


RESUME_PREFIX = "[确认答复] 卡 "


def _scan(store, session_id: str, rows: list[dict]):
    """按当前授权扫描规范历史：返回 (可用性判定, 被扣留回包的调用身份, 被扣留回包的位置与最早撤权时间)。

    可用性判定 ``available(ref)`` 对来源引用按当前授权、对结果沿依赖与父结果判可用，同一份扫描内缓存。
    """
    cache: dict[tuple[str, str], bool] = {}
    past_answers: dict[str, tuple[bool, list[str]]] = {}

    def available(ref: str, owner: str = session_id) -> bool:
        """来源版按当前授权，结果沿依赖与父结果判可用。"""
        key = owner, ref
        if key not in cache:
            try:
                if ref.startswith("source:"):
                    check_read_access(store, owner, resolve_source(store, owner, ref)["source_id"])
                    cache[key] = True
                elif ref.startswith("file:"):
                    kind, identity = split_file_ref(ref)
                    if kind == "source":
                        read_source_file(store, owner, identity, text=True)
                    elif kind == "result":
                        read_result_file(store, owner, f"result:{identity}", text=True)
                    # 版本化方法资料来自程序登记，不依赖会话里的数据。
                    cache[key] = True
                else:
                    cache[key] = read_ref(store, owner, ref, load=False)["status"] == "available"
            except KratosError:
                cache[key] = False
        return cache[key]

    def refs_of(packet: dict) -> list[str]:
        """回包所依赖的对象：结果与来源列表里的引用，以及回包顶层自己的引用（来源预览、结果页、图详情）。"""
        refs = [item["ref"] for item in [*(packet.get("results") or []), *(packet.get("sources") or []),
                                        *(packet.get("files") or []), *(packet.get("products") or [])]
                if isinstance(item, dict) and isinstance(item.get("ref"), str)]
        if isinstance(packet.get("ref"), str):
            refs.append(packet["ref"])
        snapshot = packet.get("snapshot")
        if isinstance(snapshot, dict) and isinstance(snapshot.get("ref"), str):
            refs.append(snapshot["ref"])
        return refs

    def problem(packet: dict, owner: str) -> bool:
        """回包依赖的对象里有不可用的。"""
        refs = refs_of(packet)
        if owner != session_id:
            snapshot = packet.get("snapshot")
            direct = str(packet.get("ref") or (snapshot.get("ref") if isinstance(snapshot, dict) else "") or "")
            if direct.startswith(("source:", "file:source:")):
                return True
            if any(ref.startswith(("result:", "file:result:")) and not available(ref) for ref in refs):
                return True
            if packet.get("sources") and not packet.get("results") and not packet.get("products") and not packet.get("answer_id"):
                return True
        answer_id = packet.get("answer_id")
        if isinstance(answer_id, str) and packet.get("body"):
            if answer_id not in past_answers:
                record = read_answer(store, answer_id)
                if not record or not _answer_in_scope(store, session_id, record):
                    return True
                if "source_ids" in record:
                    current = _project(store, record["session_id"], record)
                    body = current["body"]
                    if "history_ref" in packet:
                        body = body[packet["offset"]:packet.get("next_offset")]
                    return (body != packet["body"] or packet.get("citations") != current["citations"]
                            or any(ref not in current["products"] for ref in refs if ref.startswith("result:")))
                origin = record["session_id"]
                visible = _review_visible(store, origin, record,
                                          lambda page: file_page_available(store, origin, page))
                past_answers[answer_id] = visible, record["products"]
            visible, products = past_answers[answer_id]
            if not visible:
                return True
            if not packet.get("redacted"):
                refs += products
            refs = [ref for ref in refs if not ref.startswith("source:")]
        if (isinstance(packet.get("ref"), str) and packet["ref"].startswith("result:")
                and packet.get("kind") == "table" and "rows" in packet and "offset" in packet):
            ref = packet["ref"]
            if delivered_result(store, session_id, ref):
                try:
                    return read_ref(store, session_id, ref, load=False, delivered=True)["status"] != "available"
                except KratosError:
                    return True
        if isinstance(packet.get("card_id"), str):  # 提问的题目与选项是模型据数据写的
            card = read_card(store, packet["card_id"])
            refs += [binding["ref"] for binding in card["bindings"]] if card else []
        return any(not available(ref, owner if ref.startswith(("source:", "file:source:")) else session_id)
                   for ref in refs)

    def sources_of(ref: str, owner: str) -> Iterable[str]:
        """回包引用所依赖的源版：结果沿依赖取，来源引用直接取。"""
        try:
            if ref.startswith("source:"):
                return [resolve_source(store, owner, ref)["source_id"]]
            if ref.startswith("file:"):
                kind, identity = split_file_ref(ref)
                if kind == "source":
                    return [identity]
                if kind == "result":
                    return _result_source_ids(store, owner, f"result:{identity}")
                return []
            return _result_source_ids(store, owner, ref)
        except KratosError:
            return []

    def revoked_at(packet: dict, owner: str) -> str | None:
        """回包所涉来源中最早的撤权时间；都不依赖已撤权的来源时为 None。

        引用范围与扣留判定相同：只带顶层引用的回包（来源预览、结果页）被扣留时，同样记下位置与时间，
        据此判断此后的模型文字是否读到过未扣留的原件。
        """
        stamps = [record["revoked_at"] for source_id in {source for ref in refs_of(packet) for source in sources_of(ref, owner)}
                  if (record := read_source_authorization(store, source_id))]
        return min(stamps) if stamps else None

    withheld: set[object] = set()
    exposed: list[tuple[int, str]] = []  # 被扣留回包的位置与它所涉来源中最早的撤权时间
    for row in rows:
        message = row["message"]
        if message.get("role") != "tool":
            continue
        try:
            packet = json.loads(message.get("content") or "")
        except ValueError:
            continue
        owner = row.get("session_id", session_id)
        if isinstance(packet, dict) and problem(packet, owner):
            withheld.add((row.get("attempt_id"), message.get("tool_call_id")))
            stamp = revoked_at(packet, owner)
            if stamp:
                exposed.append((row["seq"], stamp))
    return available, withheld, exposed


def related_limits(store, attempt, products):
    """Prior scope is context, never a new parent or a verdict on the product."""
    prior = attempt["facts"].get("source_limits")
    if not prior:
        return []
    sid = attempt["session_id"]
    known = {}

    def origins(ref, *, current=False):
        if ref.startswith("source:"):
            return {ref}
        if ref in known and not current:
            return known[ref]
        record = read_result(store, ref)
        if (not record or not _result_in_scope(store, sid, record)
                or current and record["attempt_id"] != attempt["attempt_id"]):
            return set()
        known[ref] = set()
        parents = _parents(record)
        inputs = observation_inputs(ref, record["meta"], parents)
        if inputs is None:
            known[ref].update(source_refs(store, record["depends"]).values())
            inputs = parents
        for parent in inputs:
            known[ref].update(origins(parent))
        return known[ref]

    candidates = {p["ref"]: origins(p["ref"], current=True) for p in products
                  if p.get("kind") in ("summary", "value", "table", "chart") and p.get("ref")}
    matches = []
    for scope in prior:
        refs = [ref for ref, sources in candidates.items() if scope["sources"].keys() <= sources]
        if refs:
            matches.append({**scope, "results": refs})
    return matches


def _result_source_ids(store, session_id: str, *refs: str, strict: bool = False) -> set[str]:
    sources, seen, pending = set(), set(), list(refs)
    while pending:
        current = pending.pop()
        if current in seen:
            continue
        seen.add(current)
        record = read_result(store, current)
        if record is not None and _result_in_scope(store, session_id, record):
            if strict:
                for source_id in record["depends"]:
                    check_read_access(store, record["session_id"], source_id)
            sources.update(record["depends"])
            pending.extend(_parents(record))
        elif strict:
            raise Unavailable(f"无法核对结果依赖：{current}")
    return sources


def _read_before(exposed: list[tuple[int, str]], row: dict) -> bool:
    """这一行之前有被扣留的回包，且它写于那份材料被撤权之前：成文时读到过未扣留的原件。"""
    return any(seq < row["seq"] and row.get("created_at", "") < revoked_at for seq, revoked_at in exposed)


def _touched(store, session_id: str, record: dict) -> bool:
    """这份正式答复成文前是否读到过后来失权的材料：按它在规范历史里的位置与写入时刻判断。

    取该请求最后一条非草稿的模型消息，即实际成文的那一条；发起工具调用的空消息在回包之前，不能代表成文位置。
    """
    rows = read_history(store, session_id)
    written = [item for item in rows if item.get("request_id") == record["request_id"]
               and item["role"] == "assistant" and not item["message"].get("draft")]
    if not written:
        return False
    return _read_before(_scan(store, session_id, rows)[2], written[-1])


def _python_diagnostic(error: dict) -> dict:
    """保留脚本内的出错位置。宿主文件、调用栈及路径只留本地执行记录。"""
    message = str(error.get("message") or "")
    if re.search(r"[\\/\r\n]", message):
        message = "异常详情含路径或多行信息，请按异常类型和脚本位置检查。"
    result = {"type": error.get("type", "Exception"), "message": message}
    lines = re.findall(r'File "<sandbox>", line (\d+)', str(error.get("traceback") or ""))
    if lines:
        result["line"] = int(lines[-1])
    return result


def authorized_history(store, session_id: str, rows: list[dict]) -> list[dict]:
    """历史按当前授权投影。已交付答复核自身资源，原始回包、草稿、确认卡和旧版答复仍核来源。

    持久记录不改写。被扣留的回包以说明闭合，发出它的那条工具调用消息一并扣留。写过失权材料的模型文字
    （工具调用旁的说明、草稿）同样扣留——不论它与那份回包是否属于同一尝试：撤权之前写出的文字才可能读到
    未扣留的原件，撤权之后派发的请求看到的已是扣留后的视图。正常工具调用也不回传混发文字，保留调用和实际回包。每次派发前重新投影。
    """
    available, withheld, exposed = _scan(store, session_id, rows)
    view = []
    tainted: set[object] = set()  # 已有回包被扣留的尝试：此后的模型文字都读到过那份失权材料

    def read_before(row: dict) -> bool:
        return _read_before(exposed, row)

    for row in rows:
        message = row["message"]
        attempt_id = row.get("attempt_id")
        owner = row.get("session_id", session_id)
        content = str(message.get("content") or "")
        if message.get("role") == "tool" and (attempt_id, message.get("tool_call_id")) in withheld:
            tainted.add(row.get("attempt_id"))
            message = {"role": "tool", "tool_call_id": message.get("tool_call_id"), "content": json.dumps(
                {"error": "Denied", "withheld": True, "message": WITHHELD}, ensure_ascii=False)}
        elif message.get("role") == "tool" and '"traceback"' in content:
            # 旧会话的失败回包可能包含完整本机栈。只投影，不改原始历史。
            try:
                packet = json.loads(content)
            except ValueError:
                packet = None
            if isinstance(packet, dict) and packet.get("mode") == "python" and isinstance(packet.get("error"), dict):
                packet["error"] = _python_diagnostic(packet["error"])
                message = {**message, "content": json.dumps(packet, ensure_ascii=False, separators=(",", ":"))}
        elif message.get("role") == "assistant" and message.get("tool_calls"):
            if any((attempt_id, call.get("id")) in withheld for call in message["tool_calls"]):
                message = {"role": "assistant", "content": WITHHELD, "tool_calls": [
                    {"id": call.get("id"), "type": "function", "function": {
                        "name": call["function"]["name"], "arguments": '{"withheld": true}'}}
                    for call in message["tool_calls"]]}
            elif row.get("attempt_id") in tainted or read_before(row):
                message = {**message, "content": WITHHELD}
            else:
                # Keep the raw turn for replay. Pre-execution prose is not evidence.
                message = {**message, "content": ""}
        elif message.get("role") == "assistant":
            if message.get("draft"):  # 被截断的草稿按它自己引用的本轮产物和它读过的回包判读，不随最终答复的证据范围
                own = {item["product_ref"]: item["result_id"] for item in
                       list_attempt_results(store, session_id, row["attempt_id"]) if item["product_ref"]}
                message = {"role": "assistant", "content": DRAFT_WITHHELD if row.get("attempt_id") in tainted
                           or read_before(row) or any(
                               not available(own[cite]) for cite in citations(content) if cite in own) else content}
                view.append({**row, "message": message})
                continue
            redacted = _redacted(store, owner, row, lambda ref: available(ref, owner), exposed)
            if redacted is not None:
                message = {**message, "content": redacted}
        elif row.get("user_message") == "confirmation":
            # Legacy replies already identified by their storage position used this fixed card locator.
            card_id = message.get("confirmation_card_id") or content.removeprefix(RESUME_PREFIX).split(" ", 1)[0]
            card = read_card(store, card_id)
            if card and card["request_id"] == row["request_id"]:
                attempt = read_attempt(store, row["attempt_id"])
                resume = ((attempt or {}).get("facts") or {}).get("resume") or {}
                adopted = resume.get("bindings", []) if resume.get("card_id") == card["card_id"] else []
                if not all(available(binding["ref"], owner) for binding in (*card["bindings"], *adopted)):
                    message = {**message, "content": f"{RESUME_PREFIX}{card['card_id']} 的提问与答复所涉来源已撤销读取，未提供。"}
            else:
                message = {"role": "user", "content": WITHHELD}
        view.append({**row, "message": {key: value for key, value in message.items() if key in MESSAGE_KEYS}})
    return view


def _redacted(store, session_id: str, row: dict, available, exposed) -> str | None:
    """进入历史的正式答复有内容不可读时，只留仍可读的部分；全部可读时为 None（原样）。"""
    record = read_request_answer(store, row["request_id"]) if row.get("request_id") else None
    if record is None or record["session_id"] != session_id:
        return None
    if "source_ids" in record and row.get("formal"):
        if all(available(ref) for ref in record["products"]):
            return None
        visible = _project(store, session_id, record)
        return with_refs(visible["body"], visible["citations"])

    def page_usable(page):
        return file_page_available(store, session_id, page)

    review_visible = _review_visible(store, session_id, record, page_usable)
    kept, _, notes, _ = kept_parts(record, available, touched=_read_before(exposed, row),
                               file_usable=page_usable, review_visible=review_visible)
    if len(kept) == len(record["blocks"]) and len(notes) == len(record["notes"]):
        return None
    body = "\n\n".join([with_refs(block["text"], dict(zip(block["cites"], block["refs"]))) for block in kept] + notes)
    return (body + "\n\n" if body else "") + REDACTED_NOTE
