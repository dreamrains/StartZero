"""Fully exercise independent oracles for identity, membership and reproducibility."""
import csv
from hashlib import sha256
import json
import sqlite3
from zipfile import ZipFile
from fixtures import RUN,SAMPLES,dump
from offline_checks import rows

def check():
    root=RUN/'fixture-checks'
    root.mkdir(exist_ok=True)
    # Independent reference store for the proposed two levels. Use separate histories.
    cases={}
    for order in [('unbind','revoke'),('revoke','unbind')]:
        db=sqlite3.connect(':memory:')
        with db:
            db.executescript('create table binding(session text,version integer,sheet text,live integer);create table version(id integer,live integer);insert into version values(1,1),(2,1);')
            db.executemany('insert into binding values(?,?,?,1)',[('A',1,'north'),('B',1,'north'),('A',2,'south')])
        def allowed():
            return db.execute('select session,version,sheet from binding join version on binding.version=version.id where binding.live and version.live order by session,version').fetchall()
        observations=[allowed()]
        for action in order:
            stmt="update binding set live=0 where session='B' and version=1" if action=='unbind' else "update version set live=0 where id=1"
            db.execute(stmt);once=allowed();db.execute(stmt)
            assert allowed()==once
            observations.append(once)
        assert observations[-1]==[('A',2,'south')]
        cases['-'.join(order)]=observations
        db.close()
    correct=list(range(1,81))
    altered=correct[:-1]+[79]
    amounts={i:10 for i in correct}
    def totals(ids):return len(ids),sum(amounts[i] for i in ids)
    assert totals(correct)==totals(altered)==(80,800)
    # Export a portable two-parent fixture; rehash and distinguish exact parent failures.
    payloads={n:(SAMPLES/n).read_bytes() for n in ('inputs.sqlite','left.csv')}
    manifest={name:sha256(blob).hexdigest() for name,blob in payloads.items()}
    zpath=root/'two-parent.zip'
    with ZipFile(zpath,'w') as z:
        for name,blob in payloads.items():z.writestr(name,blob)
        z.writestr('manifest.json',json.dumps(manifest))
    with ZipFile(zpath) as z:
        roundtrip={name:z.read(name) for name in manifest}
    def verify(files):
        return {name:'missing' if name not in files else 'ok' if sha256(files[name]).hexdigest()==digest else 'corrupt' for name,digest in manifest.items()}
    assert verify(roundtrip)=={k:'ok' for k in manifest}
    assert verify({'left.csv':roundtrip['left.csv']})['inputs.sqlite']=='missing'
    assert verify({**roundtrip,'left.csv':b'changed'})['left.csv']=='corrupt'
    dump(root/'checks.json',{'two_level_reference_only':cases,'same_count_sum_distinct_members':{'correct_and_wrong':totals(correct),'missing':80,'duplicate':79},'two_parent_fixture':{'digests':manifest,'good':verify(roundtrip),'missing':verify({'left.csv':roundtrip['left.csv']}),'corrupt':verify({**roundtrip,'left.csv':b'changed'})},'handoff_oracles':{
    'line':['required line with block and exact registered chart','required table','review=1 after computation'],
    'table':['table','no chart','review=1 after computation'],'optional':['trend values','chart optional if adopted'],'withdraw':['table','withdrawn chart excluded'],
    'concept':['explain grouping','executions=0','review=0'],'missing_chart_claim_none':['structurally valid item','explicit chart still missing','no trigger facts means review=0'],
    'history':['daily:1365 original','daily:399 revised','last three 58,59,60 with date/unit','old answer no recalculation','online/store equal value must not substitute','ambiguous 7/30 only asks window'],
    'coverage':['same sum wrong column','equal count missing/duplicate','legal filter/ranking complete','unknown cause separately from requested cause']}})
if __name__=='__main__':check()
