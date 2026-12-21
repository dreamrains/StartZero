"""AC-STAT-01. Read the actual result members, including both triangles."""
import math

import pytest

from data_kratos.contracts.errors import Denied, Invalid
from data_kratos.evidence.read_api import read_members, read_ref
from data_kratos.runtime import _tools, api
from data_kratos.storage.api import read_execution


def execute(app, method, columns, csv):
    sid = api.open_session(app)
    ref = api.upload_source(app, sid, "metrics.csv", csv.encode())["ref"]
    attempt = dict(session_id=sid, attempt_id="att_corr", request_id="req_corr", facts={}, question="")
    params = dict(columns=columns, correlation_method=method, unit="记录")
    packet = _tools.run_analysis(app, attempt, dict(mode="method", method="correlation.matrix@1",
                                 inputs=[dict(name="t", ref=ref)], args=params), "call_corr")
    assert packet.get("status") == "completed", packet
    exec_id = packet["execution_id"]
    execution = read_execution(app.store, exec_id)
    assert execution["receipt"]["params"] == dict(input="t", **params)
    source, = execution["inputs"]
    assert source["ref"] == ref
    coef, count, summary = packet["results"]
    assert [coef["role"], count["role"]] == ["coefficients", "sample_sizes"]
    assert len({x["ref"] for x in packet["results"]}) == 3
    matrices = []
    for item in [coef, count]:
        view = read_ref(app.store, sid, item["ref"])
        assert view["execution_id"] == exec_id and view["depends"] == [source["source_id"]]
        full = read_members(app.store, sid, item["ref"])
        assert full["columns"][1:] == columns and len(set(full["columns"])) == len(columns)+1
        assert [r[0] for r in full["rows"]] == columns
        matrices.append({r[0]: dict(zip(columns, r[1:], strict=True)) for r in full["rows"]})
    assert summary["stats"]["correlation_method"] == method
    api.revoke_source(app, sid, ref)
    for item in [coef, count, summary]:
        with pytest.raises(Denied):
            read_members(app.store, sid, item["ref"])
    return matrices


@pytest.mark.parametrize("method,xt", [
    ("pearson", 4.5/math.sqrt(5*4.75)), ("spearman", math.sqrt(.9)), ("kendall", 5/math.sqrt(30))])
def test_pairwise_samples_and_ties(app, method, xt):
    csv = "X,Y,Z,T,C,L,R\n1,2,1,1,5,3,\n2,4,-1,2,5,,2\n3,,-1,2,5,,\n4,8,1,4,5,,"
    names = list("YTZXRCL")
    c, n = execute(app, method, names, csv)
    for a in names:
        for b in names:
            assert n[a][b] == n[b][a] and c[a][b] == c[b][a]
    assert c["X"]["Y"] == pytest.approx(1) and n["X"]["Y"] == 3
    assert c["X"]["Z"] == pytest.approx(0) and n["X"]["Z"] == 4
    assert c["X"]["T"] == pytest.approx(xt)
    assert c["X"]["X"] == 1 and c["C"]["C"] is None and n["C"]["C"] == 4
    assert c["L"]["L"] is None and n["L"]["L"] == 1
    assert c["L"]["R"] is None and n["L"]["R"] == 0


def test_wide_anticorrelation(app):
    names = ["指标"]+[f"m{i}" for i in range(1, 20)]
    csv = ",".join(names)+"\n"+"\n".join(",".join(
        "" if j == 19 and i != 1 else str((-1)**j*i) for j in range(20)) for i in range(1, 5))
    c, n = execute(app, "pearson", names, csv)
    for i, a in enumerate(names):
        for j, b in enumerate(names):
            if 19 in (i, j):
                assert c[a][b] is None and n[a][b] == 1
            else:
                assert c[a][b] == pytest.approx((-1)**(i+j)) and n[a][b] == 4
    with pytest.raises(Invalid):
        execute(app, "pearson", ["m1", "wrong"], csv)


def submit_matrices(app, raw, columns, review=None):
    import json
    from conftest import final, tool, verdict

    sid = api.open_session(app)
    src = api.upload_source(app, sid, "metrics.csv", raw)
    items = [dict(label="系数矩阵", ref="p1"), dict(label="样本量矩阵", ref="p2")]
    draft = ("按共同有效记录计算 Spearman，相关不代表因果。[[p1]] [[p2]]\n<!--handoff:"
             + json.dumps(dict(version=2, claim="new", items=items), ensure_ascii=False) + "-->")
    app.transport.steps[:] = [
        lambda _: tool("matrix", "run_analysis", mode="method", method="correlation.matrix@1",
                       inputs=[dict(name="t", ref=src["ref"])],
                       args=dict(columns=columns, correlation_method="spearman", unit="记录")),
        lambda _: final(draft), review or (lambda _: verdict("b1"))]
    result = api.submit_request(app, sid, "给所有指标的 Spearman 相关矩阵和样本量。")
    return sid, src, result


def publish_matrices(app, raw, columns):
    from data_kratos.read.api import request_answer

    sid, src, result = submit_matrices(app, raw, columns)
    assert result["delivery"] == "full" and result["review"] == "passed"
    return sid, src, request_answer(app, sid, result["request_id"])


@pytest.mark.parametrize("failure", ["cancel", "timeout", "corrupt"])
def test_matrix_delivery_on_failure(app, failure):
    from conftest import packet
    from data_kratos.app import create_app
    from data_kratos.llm._wire import TransportError
    from data_kratos.read.api import request_answer
    from data_kratos.storage.api import read_result

    def damage(_):
        ref = packet(app.transport.sent, 1, "matrix")["results"][0]["ref"]
        digest = read_result(app.store, ref)["artifact_sha"]
        (app.store.root / "artifacts" / digest[:2] / digest).write_bytes(b"corrupt")

    def timeout(_):
        return TransportError("timeout")

    review = None
    if failure == "cancel":
        app.hooks["before_review"] = lambda a: api.cancel_attempt(app, a["attempt_id"])
    elif failure == "timeout":
        review = timeout
    else:
        app.hooks["before_commit"] = damage
    sid, _, state = submit_matrices(app, b"X,Y\n1,3\n2,2\n3,1\n", ["X", "Y"], review)
    if failure == "cancel":
        assert state["state"] == "cancelled" and not state["answer_id"]
        assert len(app.transport.sent) == 2
        return
    cold = create_app(app.store.root, app.config_dir)
    answer = request_answer(cold, sid, state["request_id"])
    assert len(app.transport.sent) == 3 and state["executions"] == 1
    roles = [v["meta"]["role"] for v in answer["product_views"]]
    if failure == "timeout":
        # Statistical matrices are outside the existing simple-method fallback.
        assert state["stop_reason"] == "review_unavailable" and not answer["blocks"]
        assert state["delivery"] == "none" and not roles
        assert "审核未完成" in answer["body"]
    else:
        assert state["delivery"] == "partial" and roles == ["sample_sizes"]


def test_registered_matrices_survive_report_and_revocation(app):
    from data_kratos.app import create_app
    from data_kratos.read.api import report_detail, report_export, report_table, report_preview
    from test_v03_branches import counts

    sid, src, answer = publish_matrices(app, b"X,Y,Z\n1,3,\n2,2,1\n3,1,\n", ["Y", "X", "Z"])
    before = counts(app)
    views = answer["product_views"]
    assert [v["meta"]["role"] for v in views] == ["coefficients", "sample_sizes"]
    aid = answer["answer_id"]
    report = api.save_report(app, dict(command_id="save", session_id=sid, answer_id=aid,
                                      revision=report_preview(app, sid, aid)["revision"]))["report_id"]
    api.revoke_personal_version(app, src["file_id"], src["file_version_id"], "withdraw")
    api.delete_session(app, sid)
    cold = create_app(app.store.root, app.config_dir)
    saved = report_detail(cold, report)["content"]["product_views"]
    for old, new in zip(views, saved, strict=True):
        assert old["ref"] == new["ref"] and old["meta"]["role"] == new["meta"]["role"]
        page = report_table(cold, report, old["ref"])
        assert page["columns"][1:] == ["Y", "X", "Z"]
        assert page["rows"][-1][-1] == (1 if old["meta"]["role"] == "sample_sizes" else None)
    for fmt in ("html", "md"):
        text = report_export(cold, report, fmt)["data"].decode()
        assert "未知" in text and "相关系数" in text and "每对有效样本数" in text
    assert counts(cold) == before


@pytest.mark.parametrize("sign", [-1, 1])
def test_first_model_request_sees_tail_relationship(app, sign):
    import json
    from data_kratos.analysis import _correlation
    import pandas as pd

    names = [f"M{i}" for i in range(1, 21)]
    rows = [[0]*20]*10
    for i in range(32):
        v = [(-1)**((i & j).bit_count()) for j in range(1, 20)]
        rows.append(v+[sign*v[-1]])
    frame = pd.DataFrame(rows, columns=names)
    publish_matrices(app, frame.to_csv(index=False).encode(), names)
    messages = app.transport.sent[1]["body"]["messages"]
    packet = json.loads(next(m["content"] for m in messages if m["role"] == "tool"))
    assert "registered_at" not in packet and "artifact_shas" not in packet
    assert packet["results"][1]["same_axes_as"] == packet["results"][0]["ref"]
    first = packet["results"][2]["stats"]["relations"]
    assert first["shown"] == first["scanned"] == 190 and first["omitted"] == 0
    assert first["pairs"]["M19"]["M20"] == {"r": pytest.approx(sign), "n": 42}
    assert first["zero"] == 189 and len(first["diagonal"]) == 20
    assert first["positive"] == int(sign > 0) and first["negative"] == int(sign < 0)
    for extra, shown in [({"view": "tables"}, 0), ({"targets": ["M20"]}, 19), ({"view": "scan"}, 1)]:
        out, _, tables = _correlation.matrices(dict(columns=names, unit="row", correlation_method="spearman",
                                                    **extra), frame)
        assert out["relations"]["shown"] == shown
        assert tables[0][2].iloc[18, 20] == pytest.approx(sign)
        if shown == 19:
            assert out["relations"]["pairs"]["M20"]["M19"]["r"] == pytest.approx(sign)
        if shown == 1:
            assert out["relations"]["pairs"]["M19"]["M20"]["r"] == pytest.approx(sign)
