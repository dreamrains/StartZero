"""Paired fixture rehearsal and independent data/SQL checks, no Provider."""
from pathlib import Path
import csv
import json
import sqlite3
from hashlib import sha256
from openpyxl import load_workbook
from fixtures import RUN, SAMPLES, PROJECT, dump

def rows(name):
    with (SAMPLES/f"{name}.csv").open(encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))

def main():
    expected=json.loads((RUN/"expected.json").read_text(encoding="utf8"))
    checks={}
    daily=rows("daily")
    assert [sum(int(r['amount']) for r in daily[-n:]) for n in (30,7)]==[1365,399]
    assert [int(r['amount']) for r in daily[-3:]]==[58,59,60]
    checks["history"]={"computed":[1365,399],"tail":daily[-3:],"signed_history":".runtime/r22-r23/closed-history/receipt.json"}
    def grants(order):
        active={"A":True,"B":False}
        version=True
        def read(session):
            return 30 if active[session] and version else None
        observed=[(read("A"),read("B"))]
        active["B"]=True
        observed.append((read("A"),read("B")))
        for event in order:
            if event=='unbind_B': active["B"]=False
            else: version=False
            observed.append((read("A"),read("B")))
        return observed
    wb=[load_workbook(SAMPLES/f"version{v}.xlsx",read_only=True,data_only=True) for v in (1,2)]
    cells=[[b[s]['A2'].value for s in b.sheetnames] for b in wb]
    assert cells==[[30,90],[300,900]]
    for b in wb:b.close()
    a=grants(["unbind_B","revoke_v1"]); b=grants(["revoke_v1","unbind_B"])
    assert a==[(30,None),(30,30),(30,None),(None,None)] and b[-2:]==[(None,None),(None,None)]
    checks["authorization_fixture_only"]={"sheet_values":cells,"order_AB":a,"order_BA":b,"independent_v2":cells[1][0]}
    counts=[len(rows(f"source{i}")) for i in range(1,7)]
    assert counts==expected["six_counts"]
    for order in [range(1,7),range(6,0,-1)]:
        actual={i:len(rows(f"source{i}")) for i in order if i!=6}
        assert actual=={i:i for i in range(1,6)}
    checks["six_sources"]={"counts":counts,"failure_6":"5 independent, joint unavailable"}
    with sqlite3.connect((SAMPLES/"inputs.sqlite").absolute().as_uri()+"?mode=ro",uri=True) as db:
        orig=db.execute("select id,amount,unit from observations order by id").fetchall()
        db.execute("create temp table left_side(id integer, amount integer)")
        db.executemany("insert into left_side values(?,?)",[(int(r["id"]),int(r["amount"])) for r in rows("left")])
        result={mode:db.execute(f"select l.id,l.amount,r.id,r.amount from left_side l {kind} join observations r on l.id=r.id order by coalesce(l.id,r.id),l.amount").fetchall() for mode,kind in (("inner","inner"),("left","left"),("right","right"),("outer","full outer"))}
        assert {k:len(v) for k,v in result.items()}==expected["join_counts"]
        assert [v for v in result["outer"] if v[0]==2]==[(2,0,2,20),(2,12,2,20)]
        try:db.execute("delete from observations")
        except sqlite3.OperationalError as err: reject=str(err)
        else:raise AssertionError("source writable")
    checks["sqlite_file"]={"inputs":orig,"left":rows("left"),"output":result,"denied":reject,"parents":[sha256((SAMPLES/f).read_bytes()).hexdigest() for f in ("inputs.sqlite","left.csv")]}
    def daily_join(a,b):
        keys=sorted(set(d for d,_ in a)|set(d for d,_ in b))
        def value(data,day):
            present=[v for d,v in data if d==day and v is not None]
            return sum(present) if present else None
        return [[d,value(a,d),value(b,d)] for d in keys]
    out=daily_join([(1,2),(1,3),(3,0)],[(2,7),(3,11)])
    assert out==[[1,5,None],[2,None,7],[3,0,11]]
    checks["daily_alignment"]=out
    cov=rows("coverage")
    maps=[[r["id"] for r in cov if r[col]=="yes"] for col in ("payment_status","review_status")]
    assert maps==[["1","3"],["2","4"]]
    assert [sum(int(r["amount"]) for r in cov if r[col]=="yes") for col in ("payment_status","review_status")]==[22,22]
    ids=list(range(1,81))
    wrong=ids[:-1]+[79]
    assert len(wrong)==len(ids) and set(wrong)!=set(ids)
    checks["coverage"]={"correct_and_wrong":maps,"matching_sum":22,"input":100,"filtered":len(ids),"output_groups":len({i%3 for i in ids}),"audit_excerpt_groups":[0,1],"omitted_duplicate":[80,79],"bad_reference":"unknown","cause":"unknown"}
    multi=[]
    for state in ("valid","C missing","C USD"):
        amounts=[int(rows(f"source{i}")[0]["amount"]) for i in (1,2,3)]
        pairs=[(a,"USD" if state=="C USD" and i==2 else "CNY") for i,a in enumerate(amounts) if state!="C missing" or i!=2]
        total=sum(v for v,u in pairs) if len(pairs)==3 and len(set(u for v,u in pairs))==1 else None
        multi.append({"state":state,"independent":pairs,"joint":total})
    assert [x["joint"] for x in multi]==[60,None,None]
    checks["multi"]=multi
    dump(RUN/"offline.json",checks)
    print(list(checks))
if __name__=="__main__": main()
