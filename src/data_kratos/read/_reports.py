"""Read only the report's own resource manifest. Never resolve pages through a session."""
import json

from data_kratos.contracts.errors import Corrupt, Denied, Invalid, Missing, Unavailable
from data_kratos.evidence.read_api import report_snapshot
from data_kratos.contracts.ids import source_ref
from data_kratos.sources.read_api import inspect_version, check_read_access
from data_kratos.storage.api import require_live_session, get_artifact, list_reports, read_report, read_source_authorization


def report_preview(app, session, answer_id):
    return report_snapshot(app.store, session, answer_id)[0]


def _project(store, row, summary=False):
    resources = row.pop("resources")
    content = row.pop("content")
    products = content["product_views"]
    lost = 0
    for product in products:
        try:
            get_artifact(store, resources[product["ref"]], reuse=True)
        except (Missing, Corrupt) as error:
            product["status"] = "missing" if isinstance(error, Missing) else "corrupt"
            lost += 1
    state = "available"
    if lost:
        state = "partial" if content["blocks"] or len(products) > lost else "unavailable"
    row.update(state=state, delivery=content["delivery"])
    if not summary:
        for source in content["versions"]:
            denied = read_source_authorization(store, source["source_id"])
            if denied:
                source["status"] = ("deleted" if denied.get("deleted") else
                                    "removed" if denied.get("removed") else "revoked")
        row["content"] = content
    return row


def report_source(app, identity, source_id):
    """An explicit return to the original. A saved report never grants source rights."""
    record = read_report(app.store, identity)
    source = next((s for s in record["content"]["versions"] if s["source_id"] == source_id), None)
    if not source:
        raise Unavailable("报告中没有该来源")
    session = record["session_id"]
    require_live_session(app.store, session)
    if (read_source_authorization(app.store, source_id) or {}).get("removed"):
        raise Denied("binding_removed", "该来源已从原会话移除")
    binding = check_read_access(app.store, session, source_id)
    if any(binding[k] != source[k] for k in ("file_version_id", "worksheet", "name", "version")):
        raise Unavailable("原件版本与报告记录不符")
    page, actual = inspect_version(app.store, session, source_ref(source["name"], source["version"]), 10)
    if actual != source_id:
        raise Unavailable("原件版本与报告记录不符")
    read_report(app.store, identity)
    return page


def report_list(app, query=""):
    return [_project(app.store, row, True) for row in list_reports(app.store, query.strip())]


def report_detail(app, identity):
    return _project(app.store, read_report(app.store, identity))


def _member(store, identity, ref, kind):
    row = read_report(store, identity)
    product = next((p for p in row["content"]["product_views"] if p["ref"] == ref and p["kind"] == kind), None)
    if not product:
        raise Unavailable("报告中没有该资源")
    return get_artifact(store, row["resources"][ref], reuse=True)


def report_table(app, identity, ref, offset=0, limit=50):
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 200:
        raise Invalid("请检查分页参数")
    data = json.loads(_member(app.store, identity, ref, "table"))
    rows = data["rows"][offset:offset + limit]
    end = offset + len(rows)
    read_report(app.store, identity)
    return {"ref": ref, "columns": data["columns"], "rows": rows, "offset": offset,
            "row_count": len(data["rows"]), "next_offset": end if end < len(data["rows"]) else None}


def report_chart(app, identity, ref):
    data = _member(app.store, identity, ref, "chart")
    read_report(app.store, identity)
    return {"data": data, "filename": "chart.html", "media_type": "text/html; charset=utf-8"}
