import json

import pandas as pd

from conftest import final, packet, tool, verdict
from data_kratos.analysis import _aggregate, _worker
from data_kratos.runtime.api import open_session, submit_request, upload_source
from data_kratos.storage.api import read_result
from data_kratos.contracts.errors import Invalid
from data_kratos.contracts.table_facts import table_facts
from data_kratos.publication import api as publication
import pytest


def test_native_composition_chart_accepts_only_group_keys_and_an_actual_measure():
    frame = pd.DataFrame({"region": ["A", "B"], "category": [1, 2]})
    args = {"input": "t", "group_by": ["region", "category"], "aggregations": [{"name": "rows", "op": "SIZE"}],
            "chart": {"kind": "bar", "x": "region", "group": "category", "y": "rows"}}
    assert _aggregate.validate(args, {"t": frame})["chart"] == args["chart"]
    with pytest.raises(Invalid):
        _aggregate.validate({**args, "chart": {**args["chart"], "group": "rows"}}, {"t": frame})


def test_failed_member_preserves_later_members_and_alias_reads_only_its_own_input(tmp_path):
    pd.DataFrame({"v": [2, 3]}).to_pickle(tmp_path / "t.pkl")
    code = "emit_value('bad', 1, unknown='x')\nemit_value('s', orders.v.sum(), title='合计')"
    (tmp_path / "task.json").write_text(json.dumps({"inputs": {"orders": "t.pkl", "unused": "t.pkl"},
                                                  "code": code}), encoding="utf8")
    report = _worker.run(_worker.Task(tmp_path))
    assert report["reads"] == ["orders"] and [f["name"] for f in report["failed"]] == ["bad"]
    assert report["members"][0]["value"] == 5 and report["members"][0]["label"] == "合计"


def test_custom_grouping_uses_actual_scope_even_when_unrelated_totals_and_ratios_match(app):
    session = open_session(app)
    # Distinct customers happen to match both the total items and monthly sum(a)/sum(b).
    data = ("day,customer,items,a,b\n2026-01-01,X,0,1,1\n2026-01-02,Y,0,5,2\n"
            "2026-02-01,X,2,1,1\n2026-02-02,Y,2,5,2\n")
    ref = upload_source(app, session, "visits.csv", data.encode())["ref"]
    code = """t = data('visits')
emit_value('rows', len(t))
months = t['day'].astype(str).str[:7]
counts = t.groupby(months)['customer'].nunique().reset_index(name='customers')
emit_table('monthly', counts, scope='每月去重客户')"""
    app.transport.steps[:] = [
        lambda body: tool("calc", "run_analysis", mode="python", inputs=[{"name": "visits", "ref": ref}], code=code),
        lambda body: final("两月各有两位客户。[[p2]]\n<!--claims:new-->"),
        lambda body: verdict("b1")]
    result = submit_request(app, session, "按月统计去重客户数。")
    assert result["state"] == "committed"
    _, count, table = packet(app.transport.sent, 1, "calc")["results"]
    basis = read_result(app.store, count["ref"])["meta"]["execution_basis"]
    assert basis["independent_check"] == {"operation": "row_count", "source": ref, "rows": 4}
    assert table["preview"] == [["2026-01", 2], ["2026-02", 2]]
    review = json.loads(app.transport.sent[-1]["body"]["messages"][-1]["content"])
    reviewed = next(e for e in review["evidence"] if e["ref"] == table["ref"])
    assert review["author_scopes"][reviewed["id"]] == "每月去重客户"
    registered = read_result(app.store, table["ref"])["meta"]
    assert registered["scope"] == table["scope"] == "每月去重客户"
    assert all("ratio_checks" not in entry for entry in (table, registered, reviewed))


def test_zero_rows_are_observations_and_missing_dates_are_separate():
    facts = table_facts(["day", "measure"], [["2020-01-01T00:00:00", 0], ["2020-01-03T00:00:00", 4]])
    metric = facts["columns"]["measure"]
    assert metric["zero_rows_sample"] == ["2020-01-01T00:00:00"]
    assert metric["all_observed"] == {"n": 2, "mean": 2}
    assert metric["observed_nonzero"] == {"n": 1, "mean": 4}
    assert facts["calendar"]["unrepresented_days"] == 1


def test_review_index_uses_bound_chart_axes_instead_of_text_matches():
    draft = [{"id": "b1", "text": "发现 12.4% [E2]"}, {"id": "b2", "text": "结论 12.4% [E2]"}]
    tab = {"id": "E1", "ref": "table", "rows": [{"region": "A", "inside": 0, "outside": 1}]}
    fig = {"id": "E2", "ref": "chart", "data_ref": "table", "used_by": ["b1"],
           "chart": {"kind": "bar", "x": "region", "y": "inside", "group": "outside"}}
    index = publication._review_index(draft, [tab, fig])
    assert index["checks"][0]["blocks"] == ["b1"]
    assert index["expected"] == ["b1", "b2"]
    assert index["checks"][0]["only_bar_height"] == "inside"
    assert index["checks"][0]["example"] == tab["rows"][0]
    assert not publication._review_index(draft, [{**tab, "summary_only": True}, fig])["checks"]

def test_observed_means_share_totals_without_introducing_scale_noise():
    from data_kratos.contracts.table_facts import observed_means
    for sample, expected in [([100, 90, 0, 110], 100), ([1e308, 0, 1e308], 1e308)]:
        means = observed_means(sample)
        facts = table_facts(["day", "active"], [[f"D{i}", n] for i, n in enumerate(sample)])
        assert means["observed_nonzero"]["mean"] == expected
        for key, value in means.items():
            assert facts["columns"]["active"][key] == value

def test_missing_day_value_is_not_a_missing_record_or_a_daily_contrast():
    from data_kratos.contracts.observations import inline_facts
    rows = [[f"2026-01-0{i}", v] for i, v in enumerate([100, None, 90, 0, 110], 1)]
    facts = table_facts(["day", "active"], rows)
    daily = inline_facts({}, facts)["daily1"]
    assert "有记录但值缺失" in daily and "差 -90" in daily and "差 110" in daily
    assert "01-01→" not in daily and facts["calendar"]["unrepresented_days"] == 0
    assert facts["columns"]["active"]["observed_pairs"][0][:4] == ["2026-01-01", 100, "2026-01-03", 90]
