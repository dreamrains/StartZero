"""P01 独立复算。只用标准库和仓库里的合成原件。"""

import csv
import json
from collections import Counter
from datetime import date, timedelta
from hashlib import sha256
from pathlib import Path
from statistics import median, quantiles

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"


def dump(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def trade_rows(values):
    return "order_id,amount\n" + "".join(f"o{i},{value}\n" for i, value in enumerate(values, 1))


def prepare(directory):
    directory.mkdir(parents=True, exist_ok=True)
    samples = {
        "daily.csv": "date,amount\n" + "".join(
            f"{date(2026, 1, 1) + timedelta(days=i - 1)},{i}\n" for i in range(1, 61)),
        "online.csv": trade_rows([10, 20]),
        "store.csv": trade_rows([12, 18]),
        "a.csv": trade_rows([987654321, 123456789]),
        "b.csv": trade_rows([5, 10, 15, 20, 25]),
        "operations.tsv": '\ufeffid\tgroup\tamount\tstamp\tnote\n'
                          '001\t零\t0\t2026-01-05T10:00:00\t"制表\t符"\n'
                          '002\t零\t\t2026-01-05T10:00:00\t"跨\n行"\n'
                          '003\t零\t0\t2026-01-05T11:00:00\t\n'
                          '004\t全缺\t\t2026-01-07T09:00:00\t\n'
                          '005\t坏值\tbad\t2026-01-07T10:00:00\t\n'
                          '006\t有效\t4\t2026-01-07T10:01:00\t\n',
        "conversion.jsonl": '{"n":"0","pct":"0%","date":20240229,"suffix":"1.5万","flag":false}\n'
                            '{"n":"bad","pct":"25%","date":20230229,"suffix":null,"flag":true}\n',
        "bad-record.jsonl": '{"amount":0}\n{"amount":1,"amount":2}\n',
        "records.json": '[{"name":"线上","amount":0,"flag":false},{"name":"门店","amount":null},{"name":"其它"}]\n',
        "columns.json": '{"name":["线上","门店"],"amount":[0,null]}\n',
        "period_edges.csv": "date,amount\n2026-01-05,0\n2026-01-07,\n2026-01-08,bad\n",
        "amounts_missing.csv": 'amount\n0\n4\n""\n',
        "channels.csv": "period,channel\n" + "".join(
            f"{period},{channel}\n" for period, channels in (("before", "AAAABB"), ("after", "AAAA"))
            for channel in channels),
        "retention.csv": "day,active,cohort\n" + "".join(
            f"{day},{active},10\n" for day, active in enumerate((9, 8, 8, 7, 7, 6, 5), 1)),
        "groups.csv": "name,amount\n" + "".join(f"g{index:02d},{index}\n" for index in range(1, 13)),
    }
    for name, content in samples.items():
        (directory / name).write_bytes(content.encode())
    for name in ("orders.csv", "ledger.csv"):
        (directory / name).write_bytes((FIXTURES / name).read_bytes())

    def read(name, **kwargs):
        with (directory / name).open(encoding="utf-8-sig", newline="") as source:
            return list(csv.DictReader(source, **kwargs))

    orders = read("orders.csv")
    amounts = [int(row["amount"]) for row in orders if row["amount"]]
    periods = []
    for start, end in (("2026-01-05", "2026-01-06"), ("2026-01-07", "2026-01-08")):
        window = [row["amount"] for row in orders if start <= row["order_date"] <= end]
        values = [int(value) for value in window if value]
        periods.append({"start": start, "end": end, "valid": len(values), "missing": window.count(""),
                        "sum": sum(values)})
    costs = {row["item"]: int(row["value"]) for row in read("ledger.csv")}
    sources = {key: [int(row["amount"]) for row in read(f"{key}.csv")] for key in ("a", "b", "online", "store")}
    operation_rows = read("operations.tsv", delimiter="\t")
    grouped = {}
    for name in dict.fromkeys(row["group"] for row in operation_rows):
        present = [row["amount"] for row in operation_rows if row["group"] == name]
        finite = [int(value) for value in present if value.isdecimal()]
        grouped[name] = {"size": len(present), "count": len(finite), "nunique": len(set(finite)),
                         "sum": sum(finite) if finite else None,
                         "missing_before": present.count(""), "bad": len(present) - present.count("") - len(finite)}
    expected = {
        "tail": [[row["date"], int(row["amount"])] for row in read("daily.csv")[-3:]],
        "daily": [list(item) for item in sorted(Counter(row["order_date"] for row in orders).items())],
        "distribution": {"valid": len(amounts), "missing": len(orders) - len(amounts), "zeros": amounts.count(0),
                         "quartiles": quantiles(amounts, n=4, method="inclusive"), "median": median(amounts)},
        "periods": periods, "difference": periods[1]["sum"] - periods[0]["sum"],
        "relative_difference": f"{periods[1]['sum'] - periods[0]['sum']}/{periods[0]['sum']}",
        "net": {"both": costs["amount"] - costs["coupon"] - costs["channel_fee"],
                "coupon": costs["amount"] - costs["coupon"]},
        "sources": {name: {"rows": len(values), "min": min(values), "max": max(values), "sum": sum(values)}
                    for name, values in sources.items()},
        "operations": grouped,
        "timestamps": {"duplicate": "2026-01-05T10:00:00", "unobserved_day": "2026-01-06",
                       "last_day_partial_through": "2026-01-07T10:01:00"},
        "export": {"columns": list(operation_rows[0]), "rows_in_source_order": [list(row.values()) for row in operation_rows]},
        "channels": {period: dict(Counter(row["channel"] for row in read("channels.csv") if row["period"] == period))
                     for period in ("before", "after")},
        "retention": {"D7": f"{read('retention.csv')[-1]['active']}/{read('retention.csv')[-1]['cohort']}", "D30": None},
        "all_groups": [[row["name"], 1, int(row["amount"])] for row in read("groups.csv")],
        "manual_boundaries": {"zero_baseline_ratio": None, "all_missing_sum": None, "empty_window": None,
                              "unknown_optional_inputs": ["bad_numeric", "invalid_20230229"],
                              "cleaning_zero_four_blank_mean_and_median": 2},
    }
    dump(directory / "expected.json", expected)
    names = [*samples, "orders.csv", "ledger.csv", "expected.json"]
    if (directory / "orders.xlsx").is_file():
        names.append("orders.xlsx")
    dump(directory / "files.json", {name: sha256((directory / name).read_bytes()).hexdigest() for name in sorted(names)})
    return expected


if __name__ == "__main__":
    import sys

    prepare(Path(sys.argv[1]))
