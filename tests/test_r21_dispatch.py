"""经正常 Web 路由和生产 HTTP 流验证分析与审核的首写边界。"""

import json
import socket
import sqlite3
import threading
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpcore
import pytest
from conftest import KEY, final, handoff, tool, verdict
from httpcore._backends.sync import SyncStream
from test_fix_checklist import clock, wait_until
from test_v02_review import call, compute, review, upload

from data_kratos.app import create_app
from data_kratos.clients.web import Web
from data_kratos.context.api import prompt_sections
from data_kratos.contracts.codec import encode
from data_kratos.llm import _config, _http
from data_kratos.llm.api import PRESET, HttpTransport, ScriptedTransport
from data_kratos.read.api import request_answer
from data_kratos.runtime import api as runtime
from data_kratos.storage.api import get_artifact, list_model_calls, read_attempt, read_events


@pytest.mark.parametrize("purpose", ["analysis", "review"])
@pytest.mark.parametrize("timing", [
    "client_revoke", "client_cancel", "connected_revoke", "connected_cancel", "connected_deadline",
    "writing_revoke", "sent_revoke", "sent_drop", "connect_refused",
])
def test_r21_production_http_dispatch(app, monkeypatch, purpose, timing):
    session = runtime.open_session(app)

    def download(on, ref, answer):
        return call(on, session, f"results/{ref}/files/csv", params={"answer_id": [answer["answer_id"]]})

    a = upload(app, session, "a.csv", b"amount\n12\n30\n")["ref"]
    value = "674913287"
    b = upload(app, session, "b.csv", f"amount\n{value}\n".encode())["ref"]
    b_label = "B 首笔金额"
    b_missing = "来源 B 已撤权，无法报告首笔金额。"
    analysis_revoke_before_write = purpose == "analysis" and timing in ("client_revoke", "connected_revoke")
    entered, release, respond = threading.Event(), threading.Event(), threading.Event()
    times = clock(monkeypatch)
    timeline, posts = [], []
    script = app.transport
    script.steps[:] = [
        lambda _: tool("preview", "inspect", kind="source", ref=b, limit=1),
        compute("table", a, "emit_table('sales', data('t'))"),
    ]

    def draft(has_preview):
        body = "A 表如下。[[p1]]"
        amount_item = {"kind": "text", "label": b_label}
        if has_preview:
            body += f" B 首笔金额为 {value}。"
            amount_item["block"] = "b1"
        else:
            amount_item["missing"] = b_missing
        return final(handoff(body, {"kind": "table", "ref": "p1"},
                             {"kind": "file", "ref": "p1", "format": "csv"},
                             amount_item, claim="new"))

    def audit(packet):
        basis = review(packet)
        missing = [f"{item['label']} · {item['missing']}" for item in basis["items"] if item.get("missing")]
        return verdict(*(block["id"] for block in basis["candidate"]), missing=missing)

    script.steps.append((lambda _: draft(True)) if purpose == "review" else audit)

    def barrier(point):
        if not entered.is_set():
            timeline.append(point)
            entered.set()
            assert release.wait(15), f"未放行 {point}"

    class Endpoint(BaseHTTPRequestHandler):
        def do_POST(self):
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            posts.append(raw)
            timeline.append("endpoint_received")
            if timing == "sent_drop":
                return
            if timing == "sent_revoke":
                barrier("post_received")
            if timing == "writing_revoke":
                assert respond.wait(15), "未完成首写后的撤权"
            body = json.loads(raw)
            lines = audit(body) if purpose == "review" else draft(value.encode() in raw)
            content = ("\n".join(lines) + "\n").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def log_message(self, *_):
            pass

    class Routed:
        sent = 0

        def send(self, url, body, headers, cancelled=None, **boundary):
            self.sent += 1
            # 重建请求仍是同一次目标阶段。分析成功后，交给脚本做一次审核。
            request = json.loads(body)
            is_review = request["messages"][0]["content"].startswith("你是数据分析答复的审核模型")
            transport = script if self.sent < 3 or is_review != (purpose == "review") else http
            return transport.send(url, body, headers, cancelled, **boundary)

    with ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as server, socket.socket() as refused:
        refused.bind(("127.0.0.1", 0))
        port = refused.getsockname()[1] if timing == "connect_refused" else server.server_port
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            monkeypatch.setattr(_config, "_check_url", lambda url: url)
            assert _config.test_and_save(app.config_dir, {**PRESET, "base_url": f"http://127.0.0.1:{port}",
                "api_key": KEY, "reasoning_effort": "max", "review_reasoning_effort": "low"},
                ScriptedTransport([lambda _: final("OK")]))[0]
            http = HttpTransport()
            app.transport = Routed()
            if timing.startswith("client_"):
                client = _http.httpx.Client

                def initialise(*args, **kwargs):
                    barrier("client_initializing")
                    return client(*args, **kwargs)

                monkeypatch.setattr(_http.httpx, "Client", initialise)
            if timing.startswith("connected_"):
                connect = httpcore.SyncBackend.connect_tcp

                def connected(*args, **kwargs):
                    stream = connect(*args, **kwargs)
                    barrier("connected_before_write")
                    return stream

                monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp", connected)
            if timing == "writing_revoke":
                write = SyncStream.write

                def writing(*args, **kwargs):
                    barrier("inside_first_write")
                    return write(*args, **kwargs)

                monkeypatch.setattr(SyncStream, "write", writing)
            status, run = call(app, session, "requests", "POST", data=encode({"question": "交付 A 表和 CSV 及 B 首笔金额。"}))
            assert status == 200, run
            request_id, attempt_id = run["request_id"], run["attempt_id"]
            try:
                if timing not in ("sent_drop", "connect_refused"):
                    assert entered.wait(12), timeline
                    assert len(posts) == int(timing == "sent_revoke"), timeline
                    if timing.endswith("revoke"):
                        def revoke():
                            return call(app, session, f"sources/{b}/revoke", "POST")

                        if timing == "writing_revoke":
                            # 用独立 SQLite 连接检验实际网络写调用仍在持久顺序内。
                            with sqlite3.connect(app.store.root / "kratos.db", timeout=0) as probe:
                                with pytest.raises(sqlite3.OperationalError, match="locked"):
                                    probe.execute("BEGIN IMMEDIATE")
                            outcome = []
                            control = threading.Thread(target=lambda: outcome.append(revoke()))
                            control.start()
                            release.set()
                            control.join(10)
                            assert not control.is_alive()
                            [result] = outcome
                        else:
                            if timing == "sent_revoke":
                                assert wait_until(lambda: any(
                                    row["purpose"] == purpose and row["termination"] == "in_flight"
                                    for row in list_model_calls(app.store, session, request_id=request_id)), 5)
                            result = revoke()
                        assert result[0] == 200
                        assert call(app, session, f"sources/{b}")[0] == 403
                        timeline.append("revocation_committed")
                    elif timing.endswith("cancel"):
                        assert Web(app).handle("POST", f"/api/attempts/{attempt_id}/cancel", {}, b"")[1]["applied"]
                        timeline.append("cancellation_committed")
                    else:
                        times[0] += app.budget.timeout_s + 1
                        timeline.append("deadline_elapsed")
            finally:
                release.set()
                respond.set()
            assert wait_until(lambda: runtime.request_state(app, request_id)["state"] not in
                              {"queued", "running", "drafted", "committing"}, 15), timeline
            # 取消状态先落库，等工作线程退出后再核实际调用结算。
            assert wait_until(lambda: runtime._run._INFLIGHT.get(attempt_id) is None, 15), timeline
        finally:
            release.set()
            respond.set()
            server.shutdown()
            worker.join(5)

    no_write = timing in ("client_cancel", "connected_cancel", "connected_deadline", "connect_refused")
    attempt = read_attempt(app.store, attempt_id)
    calls = list_model_calls(app.store, session, request_id=request_id)
    warm_stages = [event["payload"].get("stage") for event in read_events(app.store, session)
                   if event["attempt_id"] == attempt_id]
    if purpose == "review":
        dispatches = [row for row in calls if row["purpose"] == "review"]
        assert warm_stages.count("reviewing") == int(not no_write), timeline
    else:
        dispatches = [row for row in calls if row["purpose"] == "analysis"][2:]
    assert len(posts) == len(dispatches) == int(not no_write), timeline
    expected_budget = (2 if purpose == "analysis" else 3) + int(not no_write)
    expected_budget += int(purpose == "analysis" and timing.endswith("revoke"))
    assert len(calls) == runtime.request_state(app, request_id)["calls"] == expected_budget
    if posts:
        [raw], [record] = posts, dispatches
        sent = json.loads(raw)
        saved = json.loads(get_artifact(app.store, record["request_sha"]))
        assert saved["messages"] == sent["messages"]
        assert record["wire"]["body_sha256"] == sha256(raw).hexdigest()
        segments = record["wire"]["segments"]
        system, *messages = sent["messages"]
        assert segments["context"]["sha256"] == sha256(encode(messages)).hexdigest()
        if purpose == "review":
            assert segments["review_rules"]["sha256"] == sha256(system["content"].encode()).hexdigest()
            assert all(segments[key] is None for key in ("tools", "main_prompt", "handoff"))
        else:
            main, handoff_section, version = prompt_sections(system["content"])
            assert segments["main_prompt"]["sha256"] == sha256(main.encode()).hexdigest()
            assert segments["handoff"] == {"version": version, "sha256": sha256(handoff_section.encode()).hexdigest()}
            assert segments["tools"]["sha256"] == sha256(encode(sent["tools"])).hexdigest()
            assert segments["review_rules"] is None
        assert sent["reasoning_effort"] == ("max" if purpose == "analysis" else "low")
        assert (value.encode() in raw) == (timing in ("writing_revoke", "sent_revoke", "sent_drop")), timeline
        if timing == "sent_drop":
            assert record["termination"] == "network" and record["usage"] is None
    answer = request_answer(app, session, request_id)
    if timing.endswith("cancel"):
        assert attempt["state"] == "cancelled" and answer is None
    if timing == "connected_deadline":
        assert attempt["stop_reason"] == "budget_exhausted"
    cold_read = download_sha = reported_missing = None
    if timing.endswith("revoke"):
        assert answer and value not in json.dumps(answer)
        [ref] = answer["products"]
        if analysis_revoke_before_write:
            assert answer["delivery"] == "partial"
            [missing_item] = [item for item in answer["items"] if item["state"] == "missing"]
            assert missing_item["label"] == b_label and missing_item["required"]
            assert missing_item["missing"] == b_missing
            reported_missing = f"{b_label} · {b_missing}"
            assert any(reported_missing in note for note in answer["notes"])
            assert {(item["kind"], item["ref"]) for item in answer["items"] if item["state"] == "delivered"} == {
                ("table", ref), ("file", ref),
            }
        expected = download(app, ref, answer)
        assert expected[0] == 200 and expected[1].decode("utf-8-sig").splitlines() == ["amount", "12", "30"]
        follow = ScriptedTransport([lambda _: final("说明已结束。<!--claims:none-->")])
        cold = create_app(app.store.root, app.config_dir, transport=follow)
        assert request_answer(cold, session, request_id) == answer
        assert download(cold, ref, answer) == expected
        cold_read, download_sha = True, sha256(expected[1]).hexdigest()
        assert runtime.submit_request(cold, session, "解释什么是报表。")["state"] == "committed"
        assert value not in json.dumps(follow.sent)
    (app.store.root.parent / "dispatch-proof.json").write_bytes(encode({
        "purpose": purpose, "timing": timing, "timeline": timeline, "first_deviation": None,
        "posts": [sha256(raw).hexdigest() for raw in posts], "recorded": [{
            "call_id": row["call_id"], "wire_sha256": row["wire"]["body_sha256"],
            "request_sha": row["request_sha"], "termination": row["termination"],
        } for row in dispatches], "budget_used": expected_budget, "stages": warm_stages,
        "attempt_state": attempt["state"], "stop_reason": attempt["stop_reason"],
        "delivery": answer["delivery"] if answer else None, "reported_missing": reported_missing, "cold_read": cold_read,
        "csv_sha256": download_sha, "provider_calls": 0,
    }))
