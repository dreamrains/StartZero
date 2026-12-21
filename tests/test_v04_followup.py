"""Equal windows, independent membership and counterexamples."""

from data_kratos.app import create_app
from data_kratos.clients.web import Web
from data_kratos.evidence.read_api import read_ref
from data_kratos.runtime.api import open_session
from test_v02_cleaning import run, upload
from test_v02_transform import stats, table

METHOD = "compare.followup@1"
ARGS = dict(entity="id", period="period", periods=["prior", "now"], days="days", outcome="returned", window=30)


def test_equal_windows_locate_decline_without_treating_pending_as_final(app):
    sid = open_session(app)
    for count in (3, 1):
        lines = ["period,shop,id,days,returned"]
        for phase in ("prior", "now"):
            for shop in "AB":
                events = 2 if shop == "B" else (3 if phase == "prior" else count)
                for i in range(5):
                    lines.append(f"{phase},{shop},{shop}{phase}{i},30,{int(i < events)}")
                if phase == "now":
                    lines.extend(f"now,{shop},{shop}new{i},10,0" for i in range(5))
        ref = upload(Web(app), sid, f"orders{count}.csv", ("\n".join(lines) + "\n").encode())["ref"]
        result = run(app, sid, ref, METHOD, ARGS)
        a, b = stats(result)["overall"]
        facts = result["products"]["summary"]["meta"]["inline_facts"]
        assert "计入已观察比例的分母" in facts["pending"]
        assert "基期 10/10 人、对比期 10/20 人" in facts["membership"]
        assert f"{count+2}/20 至 {count+12}/20" in facts["bounds"]
        assert (a["mature_events"], a["mature"], a["observed_rate"]) == (5, 10, .5)
        assert (b["observed"], b["all"], b["mature_events"], b["mature"]) == (count+2, 20, count+2, 10)
        assert (b["min_events"], b["max_events"], b["pending"]) == (count+2, count+12, 10)
        assert stats(result)["match_baseline"] == dict(target_events=10, additional_events=8-count, reachable=True)
        assert stats(result)["changes"][0]["mature_delta_pp"] == (0 if count == 3 else -20)
        assert stats(result)["mature_direction"] == ("stable" if count == 3 else "down")
        change = stats(result)["changes"][0]
        assert change["observed_delta_pp"] == (-25 if count == 3 else -35)
        assert change["delta_gap_pp"] == (-25 if count == 3 else -15)
        assert len(table(result)["meta"]["calculations"]) == 3
        split = run(app, sid, ref, METHOD, {**ARGS, "group": "shop"})
        trace = stats(split)["tests"]
        assert trace[0]["outcome"] == ("stable" if count == 3 else "changed")
        if count == 3:
            assert len(trace) == 1 and stats(split)["group_count"] == 0
            split = run(app, sid, ref, METHOD, {**ARGS, "group": "shop", "split_request": "按店列出"},
                        question="也按店列出")
        else:
            assert trace[1] == {"test": "locate", "column": "shop", "trigger": "mature_change"}
        summary = stats(split)
        assert summary["changes"][2]["event_bounds"] == [[2, 2, 5], [2, 7, 10]]
        assert "对比期 2 至 7 人" in split["products"]["summary"]["meta"]["inline_facts"]["group2"]
        assert summary["overall"] == [a, b]
        assert summary["final_bounds"] == dict(can_fall=True, can_rise=True,
                                              min_delta_pp=count*5-40, max_delta_pp=count*5+10)
        assert [c["event_change"] for c in summary["changes"]] == [count-3, count-3, 0]
        rows = summary["effects"]["members_by_output_row"]
        assert rows[1]["mature"] == list(range(11, 16)) + list(range(21, 26))
        assert rows[3]["events"] == list(range(11, 11+count))
        assert rows[5]["events"] == [21, 22]
        assert rows[1]["pending"] == list(range(16, 21)) + list(range(26, 31))
        assert f"{count+2} / 10" in table(split)["meta"]["calculations"][1]["formula"]


def test_followup_change_of_members_is_explicit_and_gap_remains_readable_on_demand(app):
    from data_kratos.runtime._tools import inspect
    from test_v04_reshape import session

    sid, execute = session(app, "period,id,days,returned,zone\nprior,a,30,1,X\nprior,b,30,0,X\n"
                            "now,c,30,1,X\nnow,d,1,0,X\nnow,e,2,1,X\nnow,f,1,0,X\n")
    args = dict(**ARGS, group="zone")
    for _ in range(2):
        packet = execute(METHOD, **args)
        table_view, summary = packet["results"]
        assert "delta_gap_pp" not in str(packet)
        assert "1/2 → 2/4" in packet["investigation"] and "1/2 → 4/4" in packet["investigation"]
        assert "若问原因" not in packet["investigation"]
        facts = summary["inline_facts"]
        prefix = "[[" + summary["product_ref"] + ":"
        assert "2/4" in facts[prefix + "observed]]"]
        mature = facts[prefix + "mature]]"]
        assert "1/1" in mature and "-50" not in mature
        assert "1/4" in facts[prefix + "membership]]"]
        assert "2/4 至 4/4" in facts[prefix + "bounds]]"]
        assert "已达到" in facts[prefix + "threshold]]"]
        detail, seen = inspect(app, dict(session_id=sid, facts={}), dict(kind="result", ref=summary["ref"]))
        assert seen and [item["delta_gap_pp"] for item in detail["data"]["changes"]] == [-50, -50]
        for ref in (table_view["ref"], summary["ref"]):
            calculations = read_ref(app.store, sid, ref, delivered=True)["meta"]["calculations"]
            assert "-50" in calculations[2]["formula"] and "2/4" in calculations[2]["formula"]


def test_different_outcomes_can_share_identical_current_subsets(app):
    from test_v04_reshape import session

    def observation(days, resolved):
        _, execute = session(app, "period,id,days,returned\nprior,a,30,0\nprior,b,30,1\n"
                             f"prior,c,{days},{resolved}\nnow,d,30,1\nnow,e,{days},1\n"
                             f"now,f,{days},{resolved}\nnow,g,{days},{resolved}\n")
        return execute(METHOD, **ARGS)

    current = observation(6, 0)
    for resolved, expected in [(0, "1/3 → 2/4"), (1, "2/3 → 4/4")]:
        future = observation(30, resolved)
        summary = future["results"][1]
        assert "membership" not in str(summary["inline_facts"])
        actual = " → ".join(f"{row['observed']}/{row['all']}" for row in summary["stats"]["overall"])
        assert actual == expected and actual in current["investigation"]
        assert "未决者" not in future.get("investigation", "")


def test_reversed_periods_exclusions_and_version_pinned_cold_read(app):
    sid = open_session(app)
    raw = (b"period,shop,id,days,returned\nnow,B,001,30,0\nother,B,002,20,1\n"
           b"prior,A,003,30,1\nnow,B,004,31,1\n")
    source = upload(Web(app), sid, "periods.csv", raw)
    args = {**ARGS, "periods": ["now", "prior"]}
    result = run(app, sid, source["ref"], METHOD, args)
    summary = stats(result)
    assert summary["changes"][0]["mature_delta_pp"] == 50
    assert "membership" not in result["products"]["summary"]["meta"]["inline_facts"]
    assert summary["effects"]["excluded_input_rows"] == [2]
    assert summary["effects"]["members_by_output_row"][0]["all"] == [1, 4]
    assert result["execution"]["inputs"][0]["file_version_id"] == source["file_version_id"]
    run(app, sid, source["ref"], METHOD, {**args, "periods": ["now", "now"]}, invalid=True)
    new = upload(Web(app), sid, "periods.csv", raw.replace(b"30,0", b"30,1"), replace=source)
    assert stats(run(app, sid, new["ref"], METHOD, args))["changes"][0]["mature_delta_pp"] == 0
    cold = create_app(app.store.root, app.config_dir)
    for product in result["products"].values():
        stored = read_ref(cold.store, sid, product["ref"], delivered=True)
        assert stored["data"] == product["data"]
        assert stored["meta"] == product["meta"]


def test_observed_early_success_no_mature_and_invalid_customers(app):
    sid = open_session(app)
    def check(name, row, **kw):
        raw = "period,shop,id,days,returned\nprior,A,001,31,1\n" + row
        ref = upload(Web(app), sid, name + ".csv", raw.encode())["ref"]
        return run(app, sid, ref, METHOD, {**ARGS, "group": "shop", "split_request": "分店比较"},
                   question="分店比较", **kw)
    report = stats(check("open", "now,B,002,5,1\nnow,B,003,8,0\n"))
    b = report["overall"][1]
    assert b["mature_rate"] is None and b["observed_rate"] == .5
    assert report["mature_direction"] == "unknown"
    assert (b["min_events"], b["max_events"]) == (1, 2)
    assert all(change['mature_delta_pp'] is None and change['delta_gap_pp'] is None for change in report['changes'])
    for index, row in enumerate(["now,B,001,10,0", "now,B,002,,1", "now,B,002,30,", "other,B,002,30,1",
                                 "now,B,002,3.5,1", "now,B,002,2,2", "now,,002,25,0"]):
        check(f"invalid{index}", row + "\n", invalid=True)


def test_target_uses_whole_cohorts_exact_ceiling_and_only_unresolved_outcomes(app):
    from test_v04_reshape import session

    def check(prior, now):
        rows = [f"{period},{period}{i},{days},{event}" for period, cohort in (("prior", prior), ("now", now))
                for i, (days, event) in enumerate(cohort)]
        _, run_method = session(app, "period,id,days,returned\n" + "\n".join(rows) + "\n")
        return run_method(METHOD, **ARGS)["results"][1]

    prior = [(30, 1)] * 5 + [(30, 0)] * 5
    now = [(30, 1)] * 3 + [(30, 0)] * 7 + [(10, 1)] * 2 + [(10, 0)] * 8
    summary = check(prior, now)
    assert summary["stats"]["incomplete_windows"][1] == dict(total=10, already_observed=2, unresolved=8)
    assert any("已发生 2 人、未决 8 人" in text for text in summary["inline_facts"].values())
    assert summary["stats"]["match_baseline"] == dict(target_events=10, additional_events=5, reachable=True)
    assert any("还需 5 人" in text and "恰好新增 5 人时持平" in text for text in summary["inline_facts"].values())
    rounded = check([(30, 1), (30, 0), (30, 0)], [(10, 0), (10, 0)])
    assert any("不能恰好相等" in s for s in rounded["inline_facts"].values())
    capped = check(prior, [(30, 0), (10, 0)])
    assert any("最多只能持平" in s for s in capped["inline_facts"].values())
    assert "match_baseline" not in check(prior + [(10, 0)], now)["stats"]
    target = check([(30, 1), (30, 1), (30, 0)], [(30, 0), (10, 0)])["stats"]["match_baseline"]
    assert target == dict(target_events=2, additional_events=2, reachable=False)
    assert check(prior, [(10, 1), (10, 0)])["stats"]["match_baseline"]["additional_events"] == 0


def test_investigation_hint_obeys_actual_trigger_and_reserves_the_final_calls(app):
    from test_v04_reshape import session
    from data_kratos.runtime._tools import delivery_hint

    attempt = dict(budget=dict(reserve_calls=2))
    for flags, expected in [("1,30", "stable"), ("0,30", "changed"), ("0,10", "unknown")]:
        _, run_method = session(app, "period,id,shop,returned,days\nprior,1,X,1,30\nnow,2,X," + flags + "\n")
        result = run_method(METHOD, **ARGS)
        delivery_hint(app, attempt, result, 5)
        assert result["handoff"] == {"calls_left_including_review": 5}
        if expected == "stable":
            assert "investigation" not in result
        elif expected == "changed":
            assert "补 group" in result["investigation"]
            located = run_method(METHOD, group="shop", **ARGS)
            assert "investigation" not in located and located["results"][1]["stats"]["group_count"] == 1
        else:
            assert "不能判定" in result["investigation"]
        delivery_hint(app, attempt, result, 3)
        assert "investigation" not in result and "按已有登记交付" in result["handoff"]["next"]
        simple = run_method("aggregate.groups@1", group_by=[], aggregations=[dict(op="SIZE")])
        delivery_hint(app, attempt, simple, 5)
        assert "investigation" not in simple and simple["results"][0]["preview"] == [[2]]
