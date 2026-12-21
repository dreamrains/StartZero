"""Recovery drafts and focused corrections in the next model request."""
import json

from conftest import final, handoff, tool
from data_kratos.llm.api import sse
from data_kratos.runtime.api import open_session, submit_request, upload_source
from data_kratos.storage.api import read_history


def test_formal_answer_supersedes_recovery_draft(app):
    sid = open_session(app)
    seen = []
    def finish(body):
        seen.append(json.dumps(body["messages"], ensure_ascii=False))
        return final(handoff("仅保留说明。", dict(kind="text", block="b1"), claim="none"))
    app.transport.steps[:] = [lambda _: sse(text="未采用原稿内容", finish="length"), finish, finish]
    assert submit_request(app, sid, "解释均值")["state"] == "committed"
    assert "未采用原稿内容" in seen[0]
    assert submit_request(app, sid, "请复述")["state"] == "committed"
    assert "仅保留说明" in seen[-1] and "未采用原稿内容" not in seen[-1]
    assert any(row["message"].get("draft") for row in read_history(app.store, sid))


def test_allocation_and_outcome_have_distinct_populations():
    from data_kratos.contracts.observations import model_observations
    record = dict(design="independent", groups=["a", "b"], outcome="y", unit_key="member",
                  n=[3, 4], events=[1, 2], rates=[1/3, 0.5], stopping="unknown", p_two_sided=1,
                  srm=dict(first_probability=0.5, n=[5, 5], p=1), stratum=dict(rows=[]))
    shown = model_observations(record)
    assert "分流人数" in shown["reading"] and "停止规则未知" in shown["reading"]
    assert "有效 n" in shown["reading"] and "非层内分流概率" in shown["reading"]
    assert "reading" not in record and shown["n"] != shown["srm"]["n"]
    fixed = model_observations(dict(record, stopping="fixed"))["reading"]
    assert "停止规则未知" not in fixed and "计算采用的假设" in fixed
    assert "不能据此推定触发阈值" in model_observations(dict(record, stopping="repeated"))["reading"]


def test_misplaced_recompute_after_training(app):
    from test_v06_model import sample
    from conftest import verdict
    from data_kratos.storage.api import read_execution
    sid = open_session(app)
    ref = upload_source(app, sid, "train.csv", sample().to_csv(index=False).encode())["ref"]
    def fit(label, **options):
        args = dict(input="t", features=["x"], task="regression", target="amount", split="row",
                    candidates=["ols"], **options.pop("params", {}))
        return tool(label, "run_analysis", inputs=[dict(name="t", ref=ref)], mode="method",
                    method="model.train@1", args=args, **options)
    seen = {}
    def corrected(body):
        seen.update({m["tool_call_id"]: json.loads(m["content"]) for m in body["messages"] if m["role"] == "tool"})
        return fit("explicit", recompute=True)
    app.transport.steps[:] = [lambda _: fit("first"), lambda _: fit("misplaced", params=dict(recompute=True)),
        corrected, lambda _: final(handoff("重新训练。[[p8]]", dict(kind="summary", ref="p8"))),
        lambda _: verdict("b1")]
    turn = submit_request(app, sid, "训练并独立重算一次")
    assert turn["executions"] == 2
    rejected = seen["misplaced"]
    assert rejected["not_executed"] and "execution_id" not in rejected
    assert rejected["path"] == ["args", "recompute"] and "顶层" in rejected["message"]
    assert "recovery" not in rejected and "recompute" in rejected["parameter"]
    first = seen["first"]
    assert first["results"][-1]["training_options"]["candidates"] == ["ols"]
    rows = [json.loads(r["message"]["content"]) for r in read_history(app.store, sid)
            if r["message"].get("tool_call_id") == "explicit"]
    assert len(rows) == 1 and rows[0]["execution_id"] != first["execution_id"]
    assert read_execution(app.store, rows[0]["execution_id"])["receipt"]["recompute"]


def test_bad_method_argument_names_the_relevant_field(app):
    sid = open_session(app)
    ref = upload_source(app, sid, "values.csv", b"x,y\n1,2\n2,4")["ref"]
    def check(body):
        msg = next(m for m in body["messages"] if m.get("tool_call_id") == "bad")
        failure = json.loads(msg["content"])
        assert failure["not_executed"] and failure["path"] == ["args", "planned_share"]
        assert "planned_share" in failure["parameter"] and "分流" in str(failure["parameter"])
        assert "recovery" not in failure
        return final(handoff("请核对分流。", dict(kind="text", block="b1"), claim="none"))
    app.transport.steps[:] = [
        lambda _: tool("bad", "run_analysis", mode="method", method="compare.two_groups@1",
                       inputs=[dict(name="t", ref=ref)],
                       args=dict(input="t", group="x", groups=[1, 2], design="independent", target="mean",
                                 outcome="y", unit="x", planned_share=2)), check]
    assert submit_request(app, sid, "说明分流")["state"] == "committed"
