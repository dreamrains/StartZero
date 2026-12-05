"""T05：原件、留证与短回包。登记后才有引用；缺件、损坏、撤权、错会话各有真实状态。"""

import pytest

from conftest import FIXTURES
from data_kratos.analysis.api import execute
from data_kratos.contracts.codec import encode
from data_kratos.contracts.errors import Corrupt, Denied, Invalid, Missing
from data_kratos.evidence.read_api import attempt_results, execution_receipt, read_members, read_ref
from data_kratos.evidence.write_api import register_result
from data_kratos.runtime.api import open_session, revoke_source, upload_source
from data_kratos.sources.read_api import read_version
from data_kratos.storage.api import get_artifact, read_result

DISTRIBUTE = {"mode": "method", "method": "describe.numeric@1"}


def context(session_id, attempt="att_1", call="call_1"):
    return {"session_id": session_id, "request_id": "req_1", "attempt_id": attempt, "call_id": call}


def bound(app, session_id, name="orders"):
    view = read_version(app.store, session_id, f"source:{name}")
    return [{"name": name, "ref": view.ref, "source_id": view.source_id, "sha256": view.sha256,
             "row_count": view.row_count, "frame": view.frame}]


def run(app, session_id, column="amount", attempt="att_1", call="call_1"):
    upload_source(app, session_id, "orders.csv", FIXTURES.joinpath("orders.csv").read_bytes())
    return execute(app, context(session_id, attempt, call), {**DISTRIBUTE, "args": {"input": "orders", "column": column}},
                   bound(app, session_id))


def execution(execution_id, session_id, attempt="att_1", **changes):
    return {"execution_id": execution_id, "session_id": session_id, "attempt_id": attempt, "request_id": "req_1",
            "call_id": "call_1", "mode": "method", "spec": {}, "inputs": [], "status": "completed",
            "started_at": "t0", "finished_at": "t1", "receipt": {}, "error": None, **changes}


def test_long_table_returns_preview_then_reads_last_page_by_identity(app):
    session = open_session(app)
    rows = [[day, day * 2] for day in range(65)]
    table = {"columns": ["day", "count"], "rows": rows}
    results = [{"name": "daily", "kind": "table", "data": encode(table), "depends": [], "parents": [],
                "meta": {"columns": table["columns"], "preview": rows[:10], "row_count": 65, "scope": "65 行"}}]
    packet = register_result(app.store, execution("exec_long", session), results)
    assert (packet["results"][0]["preview"], packet["results"][0]["row_count"]) == (rows[:10], 65)
    ref = "result:exec_long:daily"
    assert read_members(app.store, session, ref, offset=60)["rows"] == rows[60:]
    assert read_members(app.store, session, ref)["returned"] == 65
    assert read_members(app.store, session, ref, offset=60, limit=3)["returned"] == 3
    for bad in ({"limit": 201}, {"limit": 0}, {"offset": -1}, {"offset": True}):
        with pytest.raises(Invalid):
            read_members(app.store, session, ref, **bad)
    again = register_result(app.store, execution("exec_long", session), results)
    assert again["results"][0]["product_ref"] == "p1", "同身份同内容重送不重复写"


def test_missing_and_corrupt_artifacts_are_not_readable(app):
    session = open_session(app)
    ref = run(app, session)["results"][0]["ref"]
    digest = read_result(app.store, ref)["artifact_sha"]
    path = app.store.root / "artifacts" / digest[:2] / digest
    path.write_bytes(b"tampered")
    view = read_ref(app.store, session, ref)
    assert (view["status"], view["reason"][:4]) == ("corrupt", "原件损坏")
    with pytest.raises(Denied):
        read_members(app.store, session, ref)
    with pytest.raises(Corrupt):
        get_artifact(app.store, digest)
    path.unlink()
    assert read_ref(app.store, session, ref)["status"] == "missing"
    with pytest.raises(Missing):
        get_artifact(app.store, digest)


def test_revoked_source_withdraws_dependent_results_only(app):
    session = open_session(app)
    dependent = run(app, session)["results"][0]["ref"]
    upload_source(app, session_id := session, "other.csv", b"x\n1\n2\n3\n")
    free = execute(app, context(session, call="call_2"), {**DISTRIBUTE, "args": {"input": "other", "column": "x"}},
                   bound(app, session, "other"))["results"][0]["ref"]
    assert [item["status"] for item in attempt_results(app.store, session, "att_1")] == ["available", "available"]

    revoke_source(app, session, "source:orders:v1")
    assert read_ref(app.store, session, dependent)["status"] == "revoked"
    with pytest.raises(Denied):
        read_members(app.store, session, dependent)
    assert read_ref(app.store, session, free)["status"] == "available", "独立结果保持可读"


def test_other_session_cannot_read_results_or_receipts(app):
    session, outsider = open_session(app), open_session(app)
    packet = run(app, session)
    with pytest.raises(Denied) as caught:
        read_ref(app.store, outsider, packet["results"][0]["ref"])
    assert caught.value.reason == "other_session"
    with pytest.raises(Denied):
        execution_receipt(app.store, outsider, packet["execution_id"])
    with pytest.raises(Invalid):
        read_ref(app.store, session, "source:orders:v1")


def test_same_value_from_another_source_is_another_evidence(app):
    first, second = open_session(app), open_session(app)
    left, right = run(app, first), run(app, second)
    assert left["results"][0]["stats"] == right["results"][0]["stats"], "数值相同"
    assert left["results"][0]["ref"] != right["results"][0]["ref"]
    left_input = execution_receipt(app.store, first, left["execution_id"])["inputs"][0]
    right_input = execution_receipt(app.store, second, right["execution_id"])["inputs"][0]
    assert left_input["source_id"] != right_input["source_id"]
    revoke_source(app, first, "source:orders:v1")
    assert read_ref(app.store, first, left["results"][0]["ref"])["status"] == "revoked"
    assert read_ref(app.store, second, right["results"][0]["ref"])["status"] == "available"


def test_failed_execution_keeps_its_receipt_without_results(app):
    session = open_session(app)
    failed = register_result(app.store, execution("exec_fail", session, status="failed",
                                                  error={"type": "ValueError", "message": "boom"}), [])
    assert (failed["status"], failed["results"], failed["error"]["type"]) == ("failed", [], "ValueError")
    assert execution_receipt(app.store, session, "exec_fail")["status"] == "failed"
