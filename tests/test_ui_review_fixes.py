"""界面评审后的修正（2026-12-19）：图的轴标题、时间轴、配色与参照线；成图说明；报告导出的版面与设计令牌。"""
import json
import re
from pathlib import Path
import runpy

import numpy as np
import pandas as pd

from test_v06_model import run
from data_kratos.analysis import _model_methods as mm
from data_kratos.evidence.read_api import chart_html, read_members
from data_kratos.read import _report_export, _report_tokens
from data_kratos.runtime import api

ROOT = Path(__file__).resolve().parents[1]


def upload(app, sid, frame):
    return api.upload_source(app, sid, "t.csv", frame.to_csv(index=False).encode())["ref"]


def draw(app, sid, results, name):
    """The HTML of a chart member, as the page preview, the download and the report PNG all read it."""
    chart = results[name]
    table = next(v for v in results.values() if v["ref"] == chart["data_ref"])
    return chart_html(read_members(app.store, sid, table["ref"]), chart["chart"], chart["title"], table["scope"], table["ref"])


def spec(raw):
    marker = re.search(r'Plotly\.newPlot\(\s*"kratos-chart",\s*', raw.decode("utf-8"))
    traces, end = json.JSONDecoder().raw_decode(raw.decode("utf-8"), marker.end())
    layout = json.JSONDecoder().raw_decode(raw.decode("utf-8"), re.compile(r"\s*,\s*").match(raw.decode("utf-8"), end).end())[0]
    return traces, layout, raw.decode("utf-8")


def test_forecast_chart_is_drawn_as_a_time_axis_with_one_colour_per_method(app):
    sid = api.open_session(app)
    day = pd.date_range("2025-01-01", periods=90)
    frame = pd.DataFrame(dict(day=day, qty=200 + np.arange(90) * 0.8 + 25 * np.sin(np.arange(90) * 2 * np.pi / 7)))
    results = run(app, sid, "time.compare@1", dict(t=upload(app, sid, frame)), date="day", y="qty", freq="D", period=7,
                  horizon=7, candidates=["seasonal", "trend"], origins=["2025-03-01"], chart=True)
    spec_ = results["series_chart"]["chart"]
    actual, backtest, future = spec_["styles"]["全部 实测"], spec_["styles"]["全部 seasonal 0 回测2025-03-01"], spec_["styles"]["全部 seasonal 0 未来"]
    # One colour per method, measured history in the quiet grey, backtests dashed, bounds out of the legend.
    assert actual["tone"] == 5 and backtest["tone"] == future["tone"] == 0 and spec_["styles"]["全部 trend 0 未来"]["tone"] == 1
    assert backtest["dash"] == "dash" and "dash" not in future
    assert spec_["styles"]["全部 seasonal 0 未来 下界"]["showlegend"] is False
    assert backtest["name"] == "seasonal · 回测自 2025-03-01" and actual["name"] == "实测"
    assert spec_["x_title"] == "日期" and [v["label"] for v in spec_["vlines"]] == ["回测起点", "数据截止"]
    traces, layout, html = spec(draw(app, sid, results, "series_chart"))
    assert layout["xaxis"]["type"] == "date" and layout["xaxis"]["tickformat"] == "%m-%d" and layout["xaxis"]["title"]["text"] == "日期"
    assert [s["x0"] for s in layout["shapes"]] == ["2025-03-01T00:00:00", "2025-03-31T00:00:00"]
    assert {a["text"] for a in layout["annotations"]} == {"回测起点", "数据截止"}
    assert sorted({t["line"]["color"] for t in traces}) == ["#2e93dc", "#5455db", "#86869b"] and layout["colorway"][0] == "#5455db"
    assert all(t["x"][0].endswith("T00:00:00") for t in traces)  # points are kept; only the ticks get shorter
    assert "<meta name='kratos-chart-palette' content='#5455db,#2e93dc,#13a38f,#e08a12,#dc4f9a,#86869b'>" in html


def test_curves_name_their_axes_and_the_tree_shows_its_cut(app):
    sid = api.open_session(app)
    x = np.arange(1, 31)
    frame = pd.DataFrame([dict(day=int(d), cohort=c, retained=float(v), users=int(u))
                          for c, base in (("12月", .42), ("1月", .5))
                          for d, v, u in zip(x, base * np.exp(-x / 9) + .05, np.arange(30) + 50)])
    results = run(app, sid, "curve.compare@1", dict(t=upload(app, sid, frame)), x="day", y="retained", group="cohort",
                  retention=True, chart=True)
    styles = results["series_chart"]["chart"]["styles"]
    fitted = {label: style for label, style in styles.items() if label.endswith(" 拟合")}
    assert len(fitted) == 6 and len({s["tone"] for s in fitted.values()}) == 6 and all(s.get("showlegend", True) for s in fitted.values())
    assert all(not s["showlegend"] and s["dash"] == "dash" for label, s in styles.items() if "外推" in label)
    assert all(s["tone"] == 5 and s["mode"] == "markers" for label, s in styles.items() if label.endswith(" 实测"))
    _, layout, _ = spec(draw(app, sid, results, "series_chart"))
    assert (layout["xaxis"]["title"]["text"], layout["yaxis"]["title"]["text"]) == ("day", "retained")
    points = pd.DataFrame(dict(id=np.arange(40), x=np.repeat([0, 1, 10, 11], 10) + np.tile(np.arange(10) / 20, 4),
                               # short decimals such as 1.005 read as an ambiguous number format on upload
                               y=np.tile([0, 1, 2, 1.0], 10) + np.repeat(np.arange(10) / 20, 4) / 10 + 0.123456789))
    tree = run(app, sid, mm.WARD, dict(t=upload(app, sid, points)), id="id", features=["x", "y"], k=3, chart=True)
    cut = tree["branches_chart"]["chart"]["cut"]
    heights = sorted(read_members(app.store, sid, tree["merges"]["ref"])["rows"][i][2] for i in range(39))
    assert cut["label"] == "切为 3 群" and heights[36] <= cut["at"] <= heights[37]
    _, layout, _ = spec(draw(app, sid, tree, "branches_chart"))
    assert (layout["xaxis"]["title"]["text"], layout["yaxis"]["title"]["text"]) == ("叶节点", "合并高度")
    assert [a["text"] for a in layout["annotations"]] == ["切为 3 群"]


def test_response_lines_do_not_take_a_colour_or_the_legend(app):
    sid = api.open_session(app)
    i = np.arange(160)
    frame = pd.DataFrame(dict(id=i // 4, x=(i % 17) - 8.0, g=np.where(i < 120, "A", "B"), amount=(i + 1) * 1.5))
    ref = upload(app, sid, frame)
    trained = run(app, sid, mm.TRAIN, dict(t=ref), target="amount", features=["x", "g"], categorical=["g"],
                  task="regression", split="row", candidates=["forest"])
    grid = [float(v) for v in range(-8, 9)]
    response = run(app, sid, mm.RESPONSE, dict(old=trained["predictions"]["ref"]), feature="x", grid=grid, chart=True)
    assert response["ice_chart"]["chart"]["individual"] is True and "individual" not in response["pdp_chart"]["chart"]
    traces, layout, _ = spec(draw(app, sid, response, "ice_chart"))
    assert len(traces) > 1 and all(t["showlegend"] is False and t["line"]["color"] == "#86869b" for t in traces)
    assert (layout["xaxis"]["title"]["text"], layout["yaxis"]["title"]["text"]) == ("x", "预测值")


def test_planning_and_statistical_axes_say_what_they_hold(app):
    sid = api.open_session(app)
    frame = pd.DataFrame(dict(plan=list("ABCD"), gain=[3, 5, 6, 7], cost=[9, 8, 8, 6], risk=[4, 5, 3, 3]))
    frontier = run(app, sid, "plan.pareto@1", dict(t=upload(app, sid, frame)), objectives=["gain", "cost"],
                   directions=["max", "min"], chart=True)
    assert frontier["frontier_chart"]["title"] == "方案比较 · gain × cost" and frontier["frontier_chart"]["chart"]["labels"] == "identity"
    _, layout, traces = spec(draw(app, sid, frontier, "frontier_chart"))
    assert (layout["xaxis"]["title"]["text"], layout["yaxis"]["title"]["text"]) == ("gain", "cost")
    groups = pd.DataFrame([dict(g="A", y=float(v)) for v in range(8, 13)] + [dict(g="B", y=float(v)) for v in range(9, 14)])
    margins = run(app, sid, "compare.margins@1", dict(t=upload(app, sid, groups)), input="t", group="g", groups=["A", "B"],
                  outcome="y", alpha=.05, better="lower", bounds=[-3, 3], chart="interval")
    _, layout, _ = spec(draw(app, sid, margins, "margins_chart"))
    assert layout["yaxis"]["title"]["text"] == "估计（原尺度）"
    assert [a["xanchor"] for a in layout["annotations"]] == ["right"] * 3  # away from the axis ticks and the point labels


def test_report_reads_in_the_answer_order_and_keeps_the_print_hooks():
    rows = [[f"2026-10-{d:02d}", round(d * 1.5, 2), "3"] for d in range(1, 4)]
    parts = [("h1", '门店 <日报>'), ("small", "2026-12-19T12:00:00+00:00 · ans_demo · 原答复有缺项"),
             ("quote", "各门店情况如何？"), ("quote", _report_export._WITHHELD),
             ("p", "共 60 天。\n\n第二段说明 〔p1〕。"),
             ("small", "明细 〔p1〕"), ("table", ("登记表", ["日期", "销额"], [rows[0]], "明细")),
             ("h2", "门店每日经营"), ("small", "全部门店"), ("table", ("门店每日经营", ["日期", "销额", "备注"], rows, "全部门店")),
             ("small", "方法 · aggregate.groups@1"), ("small", "复核依据 · exec_demo · result:exec_demo:groups"),
             ("h2", "单店销额"), ("p", "3.2 %"), ("small", "复核依据 · exec_demo · result:exec_demo:value"),
             ("quote", "口径与限制：仅已给门店。"), ("h2", "来源与引用"), ("small", "stores v1 · fv_demo"),
             ("small", "〔p1〕 result:exec_demo:groups")]
    html = _report_export._html(parts)
    order = [html.index(mark) for mark in ('<h1 class="title">门店 &lt;日报&gt;</h1>', 'class="badge badge--warn">原答复有缺项',
                                           '<blockquote class="ask"><b>原问题</b>', '<p class="notice">保存时部分内容不可用',
                                           '<p class="prose lead">共 60 天。</p>', '<p class="prose">第二段说明 〔p1〕。</p>',
                                           '<span class="card__title">明细 〔p1〕</span>', 'data-name="登记表" data-scope="明细"',
                                           '<span class="card__title">门店每日经营</span><span class="card__note">全部门店</span>',
                                           'data-name="门店每日经营" data-scope="全部门店"', 'class="method__t">计算与方法说明</div><p>方法 · aggregate.groups@1',
                                           '<span class="value__num">3.2</span><span class="value__unit">%</span>',
                                           '<section class="notes"><p class="note">口径与限制', '<h2>来源与引用</h2>',
                                           '<span class="ref">p1</span><span class="mono">result:exec_demo:groups</span>')]
    assert order == sorted(order)
    assert "default-src 'none'; img-src data:; style-src 'unsafe-inline'" in html and "<script" not in html
    assert html.count("<td class=\"num\">1.5</td>") == 2 and "<th class=\"num\">销额</th>" in html  # values stay as stored
    assert html.startswith("<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">")
    assert html.count("<section class=\"card\">") == 3 and html.count("计算与方法说明") == 2


def test_report_style_comes_from_the_prototype_tokens():
    build = runpy.run_path(str(ROOT / "scripts/build_report_style.py"))
    stored = (ROOT / "src/data_kratos/read/_report_tokens.py").read_text(encoding="utf-8")
    assert build["render"]() == stored and _report_tokens.TOKENS == build["tokens"]()
    assert _report_tokens.TOKENS.startswith(":root {") and "--chart-1: #5455db;" in _report_tokens.TOKENS
    assert "--bg: #1f1f28;" not in _report_tokens.TOKENS and "--bg-sidebar: #f4f4f8;" in _report_tokens.TOKENS
    assert _report_export._STYLE.startswith(_report_tokens.TOKENS + "\n*{box-sizing:border-box}")
