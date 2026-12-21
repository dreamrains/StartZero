"""Windows fixed E10 timing. Run from repository root with an empty output path.
Only C starts a background profile after registration. No application scheduler.
"""
import csv
import ctypes as ct
import io
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
from time import perf_counter, process_time
from uuid import uuid4

import openpyxl

sys.path[:0] = ["src", "tests"]
from conftest import context
from data_kratos.analysis.api import execute
from data_kratos.app import create_app
from data_kratos.runtime import api, _tools
from data_kratos.sources import _table
from data_kratos.analysis import _explore


def counters():
    process = ct.c_void_p(-1)
    memory = (ct.c_size_t * 11)()
    io_stats = (ct.c_ulonglong * 6)()
    assert ct.windll.psapi.GetProcessMemoryInfo(process, memory, ct.sizeof(memory))
    assert ct.windll.kernel32.GetProcessIoCounters(process, io_stats)
    return memory[2], io_stats[3]


def sample(shape, version):
    n = {"short": 12, "book": 120, "long": 30000, "wide": 240}[shape]
    width = 96 if shape == "wide" else 0
    total = (45, 60, 70)[version]
    values = [*range(10), *([4, 5, total - 54] if version else ["", "bad"])]
    if not version:
        values[:10] = [v * 100 for v in values[:10]]
    rows = [["order_id", "amount", *(["shop"] if shape != "short" else []),
             *[f"extra{j}" for j in range(width)]]]
    rows.extend([f"{i+1:03}", v, *(["AB"[i % 2]] if shape != "short" else []),
                 *[j+i for j in range(width)]] for i, v in enumerate(values + [0]*(n-12)))
    if shape == "book":
        buf = io.BytesIO()
        book = openpyxl.Workbook()
        book.active.append(["amount"])
        book.active.append([999999])
        sheet = book.create_sheet("订单")
        for row in rows:
            sheet.append(row)
        book.save(buf)
        data = buf.getvalue()
    else:
        out = io.StringIO()
        csv.writer(out, lineterminator="\n").writerows(rows)
        data = out.getvalue().encode()
    return data, n + int(version != 0), len(rows[0]), total


def timed(fn):
    start = perf_counter()
    result = fn()
    return result, round(1000*(perf_counter()-start), 2)


def trial(root, arm, shape, task, inputs):
    _table._cache.clear()
    app = create_app(root/"data", root/"config")
    sid = api.open_session(app)
    reads = []
    scans = []
    parse, scan = _table._parse, _explore.numeric_sample

    def count_parse(*a, **kw):
        reads.append(len(a[0]))
        return parse(*a, **kw)

    def count_scan(*a, **kw):
        scans.append(a[0].name)
        return scan(*a, **kw)

    def run(ref, method, **params):
        bound = _tools._input(app, {"session_id": sid, "facts": {}}, ref)
        return execute(app, context(sid, str(uuid4())), {"mode": "method", "method": method,
                       "args": {"input": "t", **params}}, [{"name": "t", **bound}])

    def profile(ref):
        return run(ref, "profile.table@1", columns=["amount"])

    def size():
        return sum(p.stat().st_size for p in root.rglob("*") if p.is_file())

    _table._parse, _explore.numeric_sample = count_parse, count_scan
    entries = []
    with ThreadPoolExecutor(1) as pool:
        for version, (data, n, cols, expected) in enumerate(inputs):
            cpu, saved = process_time(), size()
            peak, read = counters()
            reads.clear()
            scans.clear()

            def upload():
                result = api.start_source_import(app, sid, "orders.xlsx" if shape == "book" else "orders.csv", data,
                                                 **({"replace_name": "orders", "expected_version": version} if version else {}))
                if shape == "book":
                    result = api.select_source_sheet(app, sid, result["ticket_id"], "订单")
                assert (result["row_count"], len(result["columns"])) == (n, cols)
                assert result["ref"] == f"source:orders:v{version+1}"
                return result["ref"]

            row = dict(arm=arm, shape=shape, task=task, version=version+1, rows=n, cols=cols, bytes=len(data))
            start = perf_counter()
            ref, row["ready"] = timed(upload)
            if not version:
                first = ref
            ready = perf_counter()

            def background():
                result = profile(ref)
                row["bg_end"] = round(1000*(perf_counter()-ready), 2)
                return result

            pending = pool.submit(background) if arm == "C" else None
            if pending and task == "idle_first":
                pending.result()

            def clean():
                return run(ref, "convert.types@1", conversions=[{"column":"amount", "target_type":"numeric",
                                                               "on_error":"null", "sum_divisor":100}])

            def answer():
                if task == "count":
                    assert run(ref, "aggregate.groups@1", group_by=[], aggregations=[
                        {"name":"n","op":"SIZE"}])["results"][0]["preview"] == [[n]]
                    return
                stats = profile(ref)
                row["profile_hit"] = bool(stats.get("reused"))
                if version:
                    assert run(ref, "aggregate.groups@1", group_by=[], aggregations=[
                        {"name":"s","op":"SUM","column":"amount"}])["results"][0]["preview"] == [[expected]]
                    return
                result = clean()
                column = result["results"][1]["stats"]["columns"][0]
                assert (column["original_missing"], column["failed"], column["converted"]) == (1, 1, n-2)
                assert column["numeric"]["scaled_sum"] == expected and result["results"][0]["row_count"] == n
                return result["results"][0]["ref"]

            if task != "upload":
                table, row["first"] = timed(answer)
                row["to_correct"] = round(1000*(perf_counter()-start), 2)
            if pending:
                pending.result()
            if task in ("flow", "idle_first") and version == 0:
                _table._cache.clear()
                app = create_app(root/"data", root/"config")
                reuse, row["reuse"] = timed(clean)
                assert reuse["reused"]
                result, row["follow"] = timed(lambda: run(table, "aggregate.groups@1",
                    group_by=[] if shape == "short" else ["shop"], aggregations=[{"name":"n","op":"COUNT","column":"amount"}]))
                assert [r[-1] for r in result["results"][0]["preview"]] == ([10] if shape == "short" else [n//2-1]*2)
            if version == 2:
                old, row["old"] = timed(lambda: profile(first))
                assert old["reused"]
            end_peak, end_read = counters()
            row.update(cpu=round((process_time()-cpu)*1000,2), peak_bytes=end_peak, read_bytes=end_read-read,
                       persisted=size()-saved, parsed=sum(reads), parses=len(reads), scans=len(scans))
            entries.append(row)
            if task != "flow":
                break
    _table._parse, _explore.numeric_sample = parse, scan
    return entries


if __name__ == "__main__":
    root = Path(sys.argv[1])
    root.mkdir(exist_ok=False)
    # Savings must exceed 50 ms and 10% in both pairs, with no extra scan on count/upload.
    with (root/"raw.jsonl").open("w", encoding="utf-8") as log:
        for shape in ("short", "book", "wide", "long"):
            inputs = [sample(shape, n) for n in range(3)]
            for task in ("upload", "count", "idle_first", "flow"):
                for i, arm in enumerate("BCCB"):
                    rows = trial(root/f"{shape}-{task}-{i}", arm, shape, task, inputs)
                    for row in rows:
                        print(json.dumps(row), file=log, flush=True)
                print(shape, task, flush=True)
