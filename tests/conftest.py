import sqlite3
import sys
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))

FIXTURES = TESTS / "fixtures"
KEY = "sk-test-key-0000000000000000"
ORDERS = FIXTURES / "orders.csv"
LEDGER = b"item,value\namount,120\ncoupon,20\nchannel_fee,15\n"
TWO_ORDERS = b"order_id,order_date,amount\n1,2026-01-05,987654321\n2,2026-01-06,123456789\n"  # 两笔
FIVE_ORDERS = b"order_id,order_date,amount\n1,2026-01-05,5\n2,2026-01-06,10\n3,2026-01-07,15\n4,2026-01-08,20\n5,2026-01-09,25\n"  # 五笔


@pytest.fixture
def data_dir(tmp_path):
    return tmp_path / "data"


@pytest.fixture
def config_dir(tmp_path):
    return tmp_path / "config"


@pytest.fixture
def app(data_dir, config_dir):
    """离线应用：干净数据目录、已保存的模型连接，以及可回放的传输。"""
    from data_kratos.app import create_app
    from data_kratos.llm.api import PRESET, ScriptedTransport, sse
    from data_kratos.llm._config import test_and_save

    transport = ScriptedTransport([lambda body: sse(text="OK")])
    application = create_app(data_dir, config_dir, transport=transport)
    ok, message, _ = test_and_save(config_dir, {**PRESET, "reasoning_effort": "", "api_key": KEY}, transport)
    assert ok, message
    transport.steps.clear()
    transport.sent.clear()
    return application


@pytest.fixture
def orders_csv():
    return ORDERS


def orders(app):
    from data_kratos.runtime.api import open_session, upload_source

    session = open_session(app)
    upload_source(app, session, "orders.csv", ORDERS.read_bytes())
    return session


def rows(app, sql, params=()):
    with sqlite3.connect(app.store.root / "kratos.db") as conn:
        return conn.execute(sql, params).fetchall()


def ledger(app, data=LEDGER):
    from data_kratos.runtime.api import open_session, upload_source

    session = open_session(app)
    upload_source(app, session, "ledger.csv", data)
    return session


def upload_two(app):
    from data_kratos.runtime.api import open_session, upload_source

    session = open_session(app)
    upload_source(app, session, "a.csv", TWO_ORDERS)
    upload_source(app, session, "b.csv", FIVE_ORDERS)
    return session


def context(session_id, attempt="att_1", call="call_1"):
    return {"session_id": session_id, "request_id": "req_1", "attempt_id": attempt, "call_id": call}


def bound(app, session_id, name="orders"):
    from data_kratos.sources.read_api import read_version

    view = read_version(app.store, session_id, f"source:{name}")
    return [{"name": name, "ref": view.ref, "source_id": view.source_id, "sha256": view.sha256,
             "row_count": view.row_count, "frame": view.frame}]


def is_review_packet(body):
    """Identify actual review input independently of system prompt wording."""
    import json
    try:
        payload = json.loads(body["messages"][-1]["content"])
    except (ValueError, TypeError):
        return False
    return isinstance(payload, dict) and {"review_index", "candidate", "evidence"} <= payload.keys()


def tool(call_id, name, **arguments):
    """一段事件流：一个完整的工具调用。"""
    import json

    from data_kratos.llm.api import sse

    return sse(calls=[(call_id, name, json.dumps(arguments, ensure_ascii=False))], finish="tool_calls")


def final(text, **kwargs):
    from data_kratos.llm.api import sse

    return sse(text=text, **kwargs)


def handoff(text, *items, claim="new"):
    import json

    payload = {"claim": claim, "items": [
        {"id": f"item{number}", "label": item["kind"], "required": True, **item}
        for number, item in enumerate(items, 1)]}
    return f"{text}\n<!--handoff:{json.dumps(payload, ensure_ascii=False)}-->"


def verdict(*ids, action="keep", text="", missing=()):
    """一段审核回包：对列出的候选块给同一裁决。"""
    import json

    from data_kratos.llm.api import sse

    body = {"verdicts": [{"id": block, "action": action, "reason": "回放裁决", "text": text} for block in ids],
            "missing": list(missing)}
    return sse(text=json.dumps(body, ensure_ascii=False))


def packet(sent, index, call_id):
    """第 ``index`` 次派发里发给 ``call_id`` 的工具回包。"""
    import json

    message = [m for m in sent[index]["body"]["messages"] if m.get("tool_call_id") == call_id]
    assert message, f"派发 {index} 没有携带 {call_id} 的回包"
    return json.loads(message[-1]["content"])


def last_packet(sent, call_id):
    """最近一次携带 ``call_id`` 回包的派发里的回包；同一回放里多次请求时按调用身份取。"""
    import json

    for dispatch in reversed(sent):
        message = [m for m in dispatch["body"]["messages"] if m.get("tool_call_id") == call_id]
        if message:
            return json.loads(message[-1]["content"])
    raise AssertionError(f"没有携带 {call_id} 回包的派发")
def admitted_client(server):
    entry = urlsplit(server.entry_url())
    client = httpx.Client(base_url=f"{entry.scheme}://{entry.netloc}", trust_env=False)
    response = client.post("/api/access/exchange", json={"entry": entry.fragment.removeprefix("entry=")})
    response.raise_for_status()
    client.headers["X-Kratos-Access"] = response.json()["access"]
    return client
