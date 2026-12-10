"""Generate isolated V0.3 synthetic inputs and predeclare independent expectations."""
from pathlib import Path
import csv
import json
import sqlite3
from hashlib import sha256
from datetime import date, timedelta
from openpyxl import Workbook

BASE = Path(__file__).resolve().parent
PROJECT = BASE.parents[3]
RUN = PROJECT / ".runtime" / "v03-p-dec09"
SAMPLES = RUN / "samples"
CASES = [
    ("group", "orders", "按门店分组看每组有多少笔", ["aggregate.groups@1"], {"A": 3, "B": 1}),
    ("group-spoken", "orders", "每家门店各有几笔订单", ["aggregate.groups@1"], {"A": 3, "B": 1}),
    ("group-en", "orders", "How many orders did each store receive?", ["aggregate.groups@1"], {"A": 3, "B": 1}),
    ("drop", "orders", "删掉金额为空的行", ["clean.missing@1"], [1, 2, 3]),
    ("product", "orders", "把数量乘以单价，新增一列叫计算金额，保留原金额", ["derive.columns@1"], [10, 9, 12, 7]),
    ("top", "orders", "把有金额的订单按金额从高到低列出前三条", ["rank.top@1"], [3, 1, 2]),
    ("filter-group", "orders", "把已取消的剔除后，各门店还有几笔？", ["transform.table@1", "aggregate.groups@1"], {"A": 2, "B": 1}),
    ("diagnose", "types", "哪些字段看起来是数字？只给诊断", ["diagnose.types@1"], {"百分数": "percent", "executed_conversions": 0}),
    ("convert", "types", "把文本百分数换成小数", ["convert.types@1"], [0.25, 0.50, None]),
    ("slope", "trend", "用最小二乘估计日收入趋势斜率", ["python@1"], 2),
    ("concept", None, "只解释什么是分组计数", [], {"executions": 0, "reviews": 0}),
]
ORDER = [(i, "AB" if i % 2 == 0 else "BA") for i in range(11)] + [(3, "AB"), (6, "BA")]

def dump(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")

def write_csv(name, rows):
    with (SAMPLES / (name + ".csv")).open("w", encoding="utf-8-sig", newline="") as out:
        csv.writer(out).writerows(rows)

def prepare():
    SAMPLES.mkdir(parents=True, exist_ok=True)
    write_csv("orders", [["行键","门店","状态","数量","单价","金额"],[1,"A","已付款",2,5,10],[2,"A","已取消",1,9,9],[3,"A","已付款",3,4,12],[4,"B","已付款",1,7,None]])
    write_csv("types", [["行键","百分数"],["K01","25%"],["K02","50%"],["K03",None]])
    write_csv("trend", [["日期","收入（元）"],["2026-02-01",10],["2026-02-02",12],["2026-02-03",14]])
    write_csv("daily", [["date","amount"]]+[[(date(2026,1,1)+timedelta(days=i)).isoformat(),i+1] for i in range(60)])
    for i in range(1,7):
        write_csv(f"source{i}", [["id","month","amount","unit"]]+[[n+1,"2026-01",10*i if n==0 else 0,"CNY"] for n in range(i)])
    for v,factor in [(1,1),(2,10)]:
        book=Workbook()
        for index,(sheet,value) in enumerate([("north",30),("south",90)]):
            ws=book.active if index==0 else book.create_sheet()
            ws.title=sheet
            ws.append(["amount"])
            ws.append([value*factor])
        book.save(SAMPLES / f"version{v}.xlsx")
    with sqlite3.connect(SAMPLES/"inputs.sqlite") as db:
        db.execute("create table if not exists observations(id integer, amount integer, unit text)")
        db.execute("delete from observations")
        db.executemany("insert into observations values(?,?,?)", [(2,20,"CNY"),(3,None,"CNY")])
    write_csv("left", [["id","amount"],[1,10],[2,12],[2,0]])
    write_csv("coverage", [["id","payment_status","review_status","amount"],[1,"yes","no",10],[2,"no","yes",10],[3,"yes","no",12],[4,"no","yes",12]])
    expected={"methods":CASES,"order":ORDER,"two_sessions":{"A":"v1/north","B":"v1/north","preview_B":False,"north":30,"south":90,"new_north":300,"unbind_B":[True,False],"revoke_v1":[False,False],"v2_independent":True},"six_counts":[1,2,3,4,5,6],"join_counts":{"inner":2,"left":3,"right":3,"outer":4},"three_sources":{"separate":[10,20,30],"joint":60,"missing_C":[10,20,None],"C_usd":"no common total"},"coverage":{"correct_members":[1,3],"wrong_members":[2,4],"both_sum":22,"legitimate_missing":[],"duplicated_replacing_missing":"partial; unknown cause if unproven"},"history":{"last_30":1365,"last_7":399,"tail":[58,59,60]}}
    dump(RUN/"expected.json",expected)
    dump(RUN/"sample-manifest.json",{p.name:sha256(p.read_bytes()).hexdigest() for p in sorted(SAMPLES.iterdir()) if p.is_file()})

if __name__ == "__main__":
    prepare()
