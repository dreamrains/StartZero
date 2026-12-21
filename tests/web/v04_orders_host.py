"""Serve the synthetic order flow through the normal local Web client."""

import json
from pathlib import Path
import sys

checkout, root = map(Path, sys.argv[1:3])
sys.path[:0] = [str(checkout / "src"), str(checkout / "tests")]

from conftest import app as fixture, final, handoff, last_packet, tool, verdict
from data_kratos.clients.web import Web


def method(call, name, ref, **args):
    return tool(call, "run_analysis", mode="method", method=name,
                inputs=[{"name": "t", "ref": ref}], args={"input": "t", **args})


def aggregate(ref, call, divisor=1):
    return method(call, "aggregate.groups@1", ref, group_by=[], aggregations=[
        {"name": "订单", "op": "SIZE"}, {"name": "金额元", "op": "SUM", "column": "amount", "divisor": divisor},
    ])


def summary(call, expected, rows):
    table = last_packet(app.transport.sent, call)["results"][0]
    assert table["preview"] == [[rows, expected]]
    return final(handoff(f"{rows} 笔订单，登记金额为 {expected} 元。{table['cite']}",
                         {"kind": "table", "ref": table["product_ref"]}))


def first_draft(_):
    table = last_packet(app.transport.sent, "total")["results"][0]
    assert table["preview"] == [[12, 45]]
    prepared, _ = last_packet(app.transport.sent, "convert")["results"]
    return final(handoff("保留 12 行，10 笔有效。已知小计为 4500 分 ÷ 100 = 45 元，"
                         f"另有 1 个空白和 1 个坏值，整表金额未知。{table['cite']}\n\n转换表 {prepared['cite']}",
                         {"kind": "table", "ref": table["product_ref"]},
                         {"kind": "table", "ref": prepared["product_ref"]}))


def follow_draft(_):
    table = last_packet(app.transport.sent, "count")["results"][0]
    assert table["preview"] == [[10]]
    return final(handoff(f"清洗后有效金额 10 笔。{table['cite']}", {"kind": "table", "ref": table["product_ref"]}))


app = fixture.__wrapped__(root / "data", root / "config")
app.transport.steps[:] = [
    lambda _: method("profile", "profile.table@1", "source:orders:v1", columns=["amount"]),
    lambda _: method("convert", "convert.types@1", "source:orders:v1",
                     conversions=[{"column": "amount", "target_type": "numeric", "on_error": "null"}]),
    lambda _: aggregate(last_packet(app.transport.sent, "convert")["results"][0]["ref"], "total", 100),
    first_draft,
    lambda _: verdict("b1", "b2"),
    lambda _: method("count", "aggregate.groups@1", last_packet(app.transport.sent, "convert")["results"][0]["ref"],
                     group_by=[], aggregations=[{"name": "有效金额", "op": "COUNT", "column": "amount"}]),
    follow_draft,
    lambda _: verdict("b1"),
    lambda _: aggregate("source:orders:v2", "second"),
    lambda _: summary("second", 60, 13),
    lambda _: verdict("b1"),
    lambda _: aggregate("source:orders:v3", "third"),
    lambda _: summary("third", 70, 13),
    lambda _: verdict("b1"),
]
server, _ = Web(app).listen()
with server:
    print(json.dumps({"entry": server.entry_url()}), flush=True)
    server.serve_forever()
