"""独立复算夹具：只用标准库 csv/statistics，不经过项目工具，先证明样例与验收数值自洽。"""

import csv
import statistics
from collections import Counter

DAILY = {"2026-01-05": 2, "2026-01-06": 1, "2026-01-07": 2, "2026-01-08": 1}


def rows(orders_csv):
    with open(orders_csv, newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def test_daily_counts_and_tied_peak(orders_csv):
    data = rows(orders_csv)
    counts = Counter(row["order_date"] for row in data)
    assert dict(sorted(counts.items())) == DAILY
    assert sum(counts.values()) == len(data) == 6, "金额空白的订单仍计入"
    peak = max(counts.values())
    assert sorted(day for day, count in counts.items() if count == peak) == ["2026-01-05", "2026-01-07"]
    assert DAILY["2026-01-07"] - DAILY["2026-01-06"] == 1


def test_amount_distribution(orders_csv):
    data = rows(orders_csv)
    missing = [row for row in data if not row["amount"].strip()]
    values = sorted(float(row["amount"]) for row in data if row["amount"].strip())
    assert (len(data), len(values), len(missing)) == (6, 5, 1)
    assert values.count(0.0) == 1, "观测零计入有效值"

    def linear(ordered, probability):  # 位置 = (n-1)·p，线性插值
        position = (len(ordered) - 1) * probability
        low = int(position)
        high = min(low + 1, len(ordered) - 1)
        return ordered[low] + (ordered[high] - ordered[low]) * (position - low)

    assert [linear(values, p) for p in (0.25, 0.5, 0.75)] == [10, 20, 30]
    assert statistics.quantiles(values, n=4, method="inclusive") == [10, 20, 30]
    assert (min(values), max(values)) == (0, 40)
