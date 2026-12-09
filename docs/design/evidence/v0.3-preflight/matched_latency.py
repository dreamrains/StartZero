"""Two fresh-session controls. Use only the isolated synthetic P04 order fixture."""
import argparse
import hashlib
import json
import sqlite3
import time
from datetime import datetime, timezone

import httpx

from app_trials import app_at
from fixtures import BASE, RUN, SAMPLES, dump


def question(case):
    if case == "concept":
        return "只解释什么是分组计数"
    if case != "filter-group":
        raise ValueError(case)
    rows = (SAMPLES / "orders.csv").read_text(encoding="utf-8-sig").rstrip("\n")
    return "把已取消的剔除后，各门店还有几笔？每行算一笔，金额为空也计数。请用文字给出各门店的笔数。\n\n订单 CSV\n" + rows


def direct(case):
    target = RUN / "matched" / ("api-" + case + ".json")
    if target.exists():
        raise FileExistsError(target)
    cfg = app_at(RUN / "matched" / "api-config-read").config()
    prompt = question(case)
    body = {"model": cfg.model, "stream": True, "reasoning_effort": cfg.effective_reasoning("analysis"),
            "max_tokens": cfg.output_limit("analysis"), "messages": [{"role": "user", "content": prompt}]}
    record = {"utc": datetime.now(timezone.utc).isoformat(), "case": case, "request": body,
              "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(), "visible_chunks": [],
              "returned_model": None, "usage": None, "finish_reason": None, "done_ms": None}
    with httpx.Client(trust_env=False, timeout=90, follow_redirects=False) as client:
        start = time.perf_counter()
        def elapsed():
            return round((time.perf_counter() - start) * 1000, 1)
        with client.stream("POST", cfg.endpoint, headers={"Authorization": "Bearer " + cfg.credential}, json=body) as response:
            record.update(status=response.status_code, headers_ms=elapsed())
            response.raise_for_status()
            for line in response.iter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    record["done_ms"] = elapsed()
                    break
                frame = json.loads(data)
                if frame.get("model"):
                    record["returned_model"] = frame["model"]
                if frame.get("usage"):
                    record["usage"] = frame["usage"]
                for choice in frame.get("choices", []):
                    content = choice.get("delta", {}).get("content")
                    if content:
                        record["visible_chunks"].append([elapsed(), content])
                    if choice.get("finish_reason"):
                        record["finish_reason"] = choice["finish_reason"]
    dump(target, record)
    assert record["returned_model"].lower() == cfg.model.lower()
    assert record["done_ms"] and record["finish_reason"] == "stop" and record["visible_chunks"]
    print(case, record["returned_model"], record["done_ms"], flush=True)


def report():
    from latency_report import profile, read

    zcode = {row["case"]: row for row in read(BASE / "records/matched-zcode-2026-12-09.json")}
    rows = []
    for folder in sorted((RUN / "matched/web").iterdir()):
        server = read(folder / "server.json")
        browser = read(folder / "browser.json")
        case = server["case"]
        prompt = question(case)
        digest = hashlib.sha256(prompt.encode()).hexdigest()
        api = read(RUN / "matched" / ("api-" + case + ".json"))
        assert api["request"]["messages"] == [{"role": "user", "content": prompt}]
        assert digest == api["prompt_sha256"] == zcode[case]["visible_question_sha256"]
        assert zcode[case]["confirmed_original_in_transcript"]
        with sqlite3.connect((folder / "data/kratos.db").resolve().as_uri() + "?mode=ro", uri=True) as db:
            payload, utc = db.execute("SELECT payload, created_at FROM requests WHERE request_id=?", (browser["request"],)).fetchone()
            models = db.execute("SELECT returned_model FROM model_calls WHERE request_id=? ORDER BY step", (browser["request"],)).fetchall()
        assert json.loads(payload)["question"] == prompt
        assert all(m[0].lower() == api["returned_model"].lower() == "glm-5.3-flash" for m in models)
        assert browser["answer"] == server["answer"]["answer_id"]
        row = profile(folder, server)
        # Literal milestones of these two observed outputs only, verified against their full text.
        marker = "多少条数据" if case == "concept" else "B门店：1笔"
        visible = ""
        useful_ms = None
        for ms, chunk in api["visible_chunks"]:
            visible += chunk
            if marker in visible and useful_ms is None:
                useful_ms = ms
                if case == "filter-group":
                    assert "A门店：2笔" in visible
        assert useful_ms is not None
        assert len(models) == len(row["spans"]) and row["delivery"] == "full"
        if case == "concept":
            assert row["executions"] == 0 and row["review_s"] == 0
        else:
            assert any(v["rows"] == [["A", 2], ["B", 1]] for v in server["tables"].values())
            assert server["answer"]["review"]["state"] == "passed"
        model_user = next(m["content"] for m in server["initial"]["messages"] if m["role"] == "user")
        assert model_user.startswith(prompt)
        registrations = []
        for event in server["history"]:
            if event["role"] == "tool":
                result = json.loads(event["message"]["content"])
                if "execution_id" in result:
                    registrations.append({k: result[k] for k in ("execution_id", "status", "results", "failed") if k in result})
        rows.append({"case": case, "user_text": prompt, "user_text_sha256": digest, "history": [],
                     "project": {"utc_accepted": utc, "browser": browser, "profile": row,
                                 "formal_body": server["answer"]["body"], "tables": server["tables"],
                                 "registrations": registrations,
                                 "review": server["answer"]["review"], "returned_models": [m[0] for m in models],
                                 "host_appended_to_user_message": model_user[len(prompt):]},
                     "direct": {**api, "first_content_ms": api["visible_chunks"][0][0], "first_useful_ms": useful_ms},
                     "zcode_observations": "matched-zcode-2026-12-09.json"})
    assert [r["case"] for r in rows] == ["concept", "filter-group"]
    dump(BASE / "records/matched-latency-2026-12-09.json", rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["concept", "filter-group", "report"])
    action = parser.parse_args().action
    if action == "report":
        report()
    else:
        direct(action)
