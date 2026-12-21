"""Freeze only the visible formal blocks and their directly delivered products."""
import hashlib
import json

from data_kratos.contracts.errors import Unavailable
from data_kratos.evidence.read_api import _result_source_ids, answer_view
from data_kratos.storage.api import (read_answer, read_attempt, read_request, read_result, read_source,
                                     require_live_session)


def digest(data):
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def capture(store, session, answer_id):
    require_live_session(store, session)
    answer = answer_view(store, session, answer_id)
    original = read_answer(store, answer_id)
    if not original or "source_ids" not in original:
        raise Unavailable("找不到本版正式交付记录")
    facts = read_attempt(store, original["attempt_id"])["facts"]
    items = facts.get("delivery_items") or []
    files = [item for item in items if item["kind"] == "file"]
    attached = {item.get("ref") for item in files}
    separate = {item.get("ref") for item in items if item["kind"] != "file" and item["state"] == "delivered"}
    products, resources = [], {}
    for view in answer["product_views"]:
        ref = view["ref"]
        visible_summary = view["kind"] == "summary" and view["meta"].get("summary_text")
        if (not visible_summary and view["kind"] not in ("table", "chart", "value")) or (ref in attached and ref not in separate):
            continue
        product = {key: view[key] for key in ("ref", "kind", "status", "execution_id", "execution_method",
                                               "execution_inputs", "depends", "parents") if key in view}
        product["meta"] = {key: value for key, value in view["meta"].items() if key in (
            "title", "label", "value", "unit", "unit_declared", "scope", "summary_text", "row_count", "columns", "chart", "metric_basis",
            "conversion", "calculations", "selection", "data_ref", "numerator", "denominator", "role")}
        products.append(product)
        resources[ref] = read_result(store, ref)["artifact_sha"]

    blocks = [{key: block[key] for key in ("id", "text", "refs", "cites", "investigation", "table_display") if key in block} for block in answer["blocks"]]
    identities = []
    # A restatement can be delivered from a prior answer after the source is revoked.
    # Its lineage remains part of the report even when it needed no raw read at commit.
    lineage = _result_source_ids(store, original["session_id"], *answer["products"])
    for source_id in sorted(lineage.union(original["source_ids"])):
        source = read_source(store, source_id)
        if source:
            identities.append({key: source[key] for key in ("source_id", "name", "version", "file_version_id", "worksheet")})
    content = {"answer_id": answer_id, "delivery": original["delivery"], "redacted": answer["redacted"],
               "blocks": blocks, "notes": answer["notes"], "citations": answer["citations"],
               "items": [item for item in answer["items"] if item["kind"] != "file"],
               "product_views": products, "versions": identities, "has_files": bool(files),
               "sources": [{k: v for k, v in source.items() if k != "status"} for source in answer["sources"]]}
    if not products and not any(block["text"].strip() for block in blocks):
        return {"reason": "files_only" if files else "empty", "content": content}, {}
    question = read_request(store, answer["request_id"])["question"]
    token = digest([content, resources, question])
    return {"content": content, "question": question, "revision": token}, resources
