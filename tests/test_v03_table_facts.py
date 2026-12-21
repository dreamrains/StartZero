from data_kratos.analysis.api import source_method_candidates
from data_kratos.contracts.table_facts import table_facts


def test_source_choices_bind_only_observed_fields_and_leave_ambiguous_clocks_unselected():
    page = {"ref": "source:visits:v2", "columns": ["member_id", "kind", "opened", "closed"],
            "rows": [["a", "x", "2020-02-03", "2020-02-04"], ["b", "y", "2020-02-06", "2020-02-07"]]}
    option, grouped = source_method_candidates(page)
    assert grouped["call"]["args"]["aggregations"][0] == {"name": "记录数", "op": "SIZE"}
    assert option["call"]["method"] == "aggregate.frequency@1"
    assert option["call"]["inputs"] == [{"name": "t", "ref": page["ref"]}]
    assert option["call"]["args"] == {"input": "t", "entity": "member_id", "category": "kind"}
    assert option["time_options"] == ["opened", "closed"]
    assert source_method_candidates({**page, "rows": []}) == []
    page.update(columns=["site", "channel"], rows=[["a", "k1"], ["a", "k2"]])
    long, wide = source_method_candidates(page)
    assert long["call"]["args"]["group_by"] == ["site", "channel"]
    assert long["chart_axes"] == {"kind": "bar", "x": "site", "y": "行数", "group": "channel"}
    assert long["call"]["args"]["aggregations"] == [{"op": "SIZE", "name": long["chart_axes"]["y"]}]
    specs = wide["call"]["args"]["aggregations"]
    assert [s["op"] for s in specs] == ["SIZE", "COUNT_EQ", "COUNT_EQ"]
    assert [s["value"] for s in specs[1:]] == ["k1", "k2"]
    page.update(columns=["observed_at", "mass"], rows=[["2024/01/12", 0], ["2024/01/13", 3]])
    window, option = source_method_candidates(page)
    assert window["call"]["method"] == "aggregate.groups@1"
    assert window["call"]["args"]["calendar"] == {"column": "observed_at", "period": "month"}
    assert window["call"]["args"]["chart"] == {"kind": "line", "x": "observed_at", "y": "MEAN(mass)"}
    assert option["call"]["method"] == "describe.numeric@2"
    assert option["call"]["args"] == {"input": "t", "columns": ["mass"]}


def test_fact_scope_ties_zeros_and_pair_order():
    rows = [["2024-05", 4], ["2024-02", 0], ["2024-04", 4], ["2024-01", 5], ["2024-03", None]]
    facts = table_facts(["period", "measure"], rows)["columns"]["measure"]
    assert facts["first_fall"] == ["2024-01", 5, "2024-02", 0]
    assert facts["rises"] == 0 and facts["falls"] == 1 and facts["zeros"] == 1
    assert "first_rise" not in facts
    from data_kratos.contracts.observations import inline_facts
    trend = inline_facts({}, {"columns": {"measure": facts}})["trend1"]
    assert "共 2 对，其中上升 0 次、下降 1 次、持平 1 次" in trend
    assert table_facts(["period", "measure"], rows + [rows[0]]) == {}
    assert table_facts(["period", "measure"], [["2024-02-30", 1], ["2024-04-05", 2]])["columns"]["measure"].get("rises") is None
    assert table_facts(["k", "v"], [["a", 2], ["b", 2]])["columns"]["v"]["max_ties"] == 2


def test_observations_keep_missing_counts_and_filtered_time_scope():
    from data_kratos.contracts.observations import inline_facts
    from data_kratos.publication.api import _review_index

    rows = [["2025-01", 10], ["2025-02", None], ["2025-03", 7], ["2025-04", 8]]
    grain = {"group_by": ["month"], "measures": [{"name": "v", "formula": "x/y"}], "subset": True}
    facts = table_facts(["month", "v"], rows, row_basis=grain)
    text = inline_facts({}, facts)
    assert "3 个有效值、1 个缺失值" in text["range1"]
    assert "3 个有效值、1 个缺失值" in text["trend1"] and "相邻记录共 1 对" in text["trend1"]
    index = _review_index([{"id":"b1"}], [{"id":"E1", "used_by":["b1"], "table_facts":facts}])
    witness = index["incompatible"]["E1.down1"]
    assert witness["blocks"] == ["b1"] and "2025-04" in witness["claim"]
    assert "observation" not in witness  # A counterexample in a subset cannot replace a full-window claim.


def test_ratio_ranking_uses_exact_count_basis_and_nonzero_denominator():
    basis = {"group_by": ["region"], "measures": [{"op": "SIZE", "name": "n"},
             {"op": "COUNT_EQ", "name": "classA", "column": "kind", "value": "A"}]}
    data = [["B", 10, 8], ["A", 1, 1], ["C", 2, 2], ["none", 0, 0]]
    facts = table_facts(["region", "n", "classA"], data, basis)
    assert facts["conditional_shares"]["classA"] == {"denominator": "n", "max": ["A", 1, 1], "ties": 2}
    assert "conditional_shares" not in table_facts(["region", "n", "classA"], data)


def test_explicit_cross_block_conflict_withholds_stale_keep_only():
    from data_kratos.publication.api import apply_verdict, parse_verdict
    import json

    blocks = [{"id": b, "text": text, "refs": [], "cites": []} for b, text in
              (("b1", "All events use A. Some events use B."), ("b2", "All A. There are two categories."), ("b3", "10 observations."))]
    prepared = {"blocks": blocks, "broken_blocks": [], "evidence": [], "standalone": [], "items": [],
                "file_gaps": {}, "resolve": {}}
    verdict = {"verdicts": [
        {"id": "b1", "action": "limit", "text": "Some events use B.", "reason": "B is observed.",
         "also_affects": ["b2"]},
        {"id": "b2", "action": "keep", "reason": "unchanged"},
        {"id": "b3", "action": "keep", "reason": "count verified"}], "missing": []}
    delivery = apply_verdict(prepared, parse_verdict(json.dumps(verdict)))
    assert [b["id"] for b in delivery["blocks"]] == ["b1", "b3"]
    assert delivery["withheld"] == [{"id": "b2", "reason": "B is observed."}]
    verdict["verdicts"][1].update(action="limit", text="There are two categories.")
    assert len(apply_verdict(prepared, parse_verdict(json.dumps(verdict)))["blocks"]) == 3
