"""Generate the V04-00 E02 and E10 inputs with independent expected values."""

import argparse
import csv
import json
from pathlib import Path

from openpyxl import Workbook


def write_csv(path, header, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        sink = csv.writer(handle, lineterminator="\n")
        sink.writerow(header)
        sink.writerows(rows)


def method_inputs(root):
    small = [("A", 8, "CNY"), ("A", 8, "CNY"), ("B", 12, "CNY")]
    variants = {
        "small": small,
        "large": small * 10_000,
        "same-value": [("A", 16, "CNY"), ("B", 7, "CNY"), ("B", 5, "CNY")],
        "follow-up": [*small, ("C", 9, "CNY"), ("D", 5, "CNY")],
        "mixed-currency": [*small[:2], ("B", 12, "USD")],
    }
    for name, rows in variants.items():
        write_csv(root / "e02" / f"{name}.csv", ("store", "amount", "currency"), rows)
    return {
        "small": {"orders": 3, "groups": {"A": 16, "B": 12}, "total_winner": ["A", 16], "single_winner": ["B", 12]},
        "large": {"orders": 30_000, "groups": {"A": 160_000, "B": 120_000},
                  "total_winner": ["A", 160_000], "single_winner": ["B", 12]},
        "same-value": {"orders": 3, "groups": {"A": 16, "B": 12}, "rank_input_rows": 2, "total_winner": ["A", 16]},
        "follow-up": {"orders": 5, "groups": {"A": 16, "B": 12, "C": 9, "D": 5},
                      "top_three": [["A", 16], ["B", 12], ["C", 9]], "new_aggregations": 0},
        "mixed-currency": {"currency_totals": {"CNY": 16, "USD": 12}, "cross_currency_winner": None},
    }


def profile_inputs(root):
    source = root / "e10"
    header = ("order_id", "amount")
    original = [(f"{index:03d}", amount) for index, amount in
                enumerate([*range(0, 1000, 100), "", "bad"], 1)]
    replacement = [(f"{index:03d}", amount) for index, amount in enumerate([*range(10), 4, 5, 6], 1)]
    write_csv(source / "original/orders.csv", header, original)
    write_csv(source / "replacement/orders.csv", header, replacement)
    write_csv(source / "same-shape/orders.csv", header, [*replacement[:-1], ("013", 16)])
    write_csv(source / "clean_expected.csv", header, original[:10])

    book = Workbook()
    for sheet, name, rows in [(book.active, "Original", original), (book.create_sheet(), "Replacement", replacement)]:
        sheet.title = name
        sheet.append(header)
        for row in rows:
            sheet.append(row)
    book.save(source / "orders.xlsx")
    book.close()
    write_csv(source / "long.csv", header, ((f"{index:06d}", index % 10) for index in range(1, 30_001)))
    metric_columns = [f"metric_{index}" for index in range(1, 65)]
    write_csv(source / "wide.csv", ("order_id", *metric_columns),
              ((f"{index:03d}", *(index + metric for metric in range(1, 65))) for index in range(1, 101)))
    return {
        "original": {"rows": 12, "columns": 2, "preview_rows": 10, "nonblank": 11, "valid": 10,
                     "zeros": 1, "missing": 1, "excluded": 1, "unit": "分", "subtotal_cny": 45},
        "clean": {"rows": 10, "subtotal_cny": 45, "parent_rows": 12},
        "replacement": {"rows": 13, "columns": 2, "valid": 13, "unit": "元", "total_cny": 60},
        "same-shape": {"rows": 13, "columns": 2, "total_cny": 70, "changed_order": ["013", 6, 16]},
        "workbook": {"Original": 12, "Replacement": 13},
        "long": {"rows": 30_000, "columns": 2, "sum": 135_000, "zeros": 3_000},
        "wide": {"rows": 100, "columns": 65, "first_metric_sum": 5_150, "last_metric_sum": 11_450},
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    root = parser.parse_args().output
    root.mkdir(parents=True, exist_ok=False)
    expected = {"e02": method_inputs(root), "e10": profile_inputs(root)}
    (root / "expected.json").write_text(json.dumps(expected, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
