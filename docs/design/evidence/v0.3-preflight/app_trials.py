"""Isolated replay and natural method comparison. Existing apps/seeds are never overwritten."""
from pathlib import Path
import json
import shutil
import sys
from urllib.parse import urlsplit
from fixtures import PROJECT, RUN, SAMPLES, CASES, ORDER, dump
sys.path[:0] = [str(PROJECT/"scripts"),str(PROJECT/"tests")]
from data_kratos.app import create_app
from data_kratos.analysis.api import catalog
from data_kratos.runtime import _loop
from data_kratos.runtime.api import open_session, upload_source, submit_request
from data_kratos.read.api import request_answer
from data_kratos.storage.api import list_model_calls, get_artifact, read_history
from data_kratos.llm.api import ScriptedTransport
from conftest import tool, final, handoff, verdict

def app_at(data, transport=None):
    app=create_app(data, RUN/"isolated-config", env_file=PROJECT/".env",transport=transport)
    cfg=app.config()
    assert urlsplit(cfg.base_url).hostname=="open.bigmodel.cn" and cfg.model.lower()=="glm-5.3-flash"
    assert [cfg.effective_reasoning(p) for p in ("analysis","review")]==["max","low"]
    return app

def seed(sample):
    root=RUN/"seeds"/(sample or "empty")
    if not (root/"seed.json").exists():
        app=app_at(root/"data",ScriptedTransport([]))
        session=open_session(app)
        attachment=[]
        if sample:
            src=upload_source(app,session,sample+".csv",(SAMPLES/(sample+".csv")).read_bytes())
            attachment=[{"name":sample,"ref":src["ref"]}]
        dump(root/"seed.json",[session,attachment])
    return root

def trial(target,case,arm,replay=None,history=None):
    if history:
        source,session=history
        attachments=[]
    else:
        source=seed(case[1])
        session,attachments=json.loads((source/"seed.json").read_text(encoding="utf8"))
    shutil.copytree(source/"data",target/"data")
    app=app_at(target/"data",replay)
    old=_loop.catalog
    try:
        if arm=="B":
            _loop.catalog=lambda:catalog(include_all=True)
        state=submit_request(app,session,case[2],attachments)
    finally:
        _loop.catalog=old
    return capture(app,session,state,target,case,arm,"scripted" if replay else "live")

def capture(app,session,state,target,case,arm,kind):
    answer=request_answer(app,session,state["request_id"]) or {}
    calls=[]
    for row in list_model_calls(app.store,session,request_id=state["request_id"]):
        body=json.loads(get_artifact(app.store,row["request_sha"]))
        calls.append({**{k:row.get(k) for k in ("call_id","purpose","wire","usage","termination","detail","started_at","finished_at","reply","request_sha")}, "tools":body.get("tools"), "messages":body["messages"]})
    record={"case":case[0],"arm":arm,"kind":kind,"state":state,"answer":answer,"calls":calls,"history":read_history(app.store,session)}
    encoded=json.dumps(record,ensure_ascii=False,default=str)
    assert app.config().credential not in encoded
    dump(target/"receipt.json",record)
    print(target.name,state["state"],state.get("stop_reason"),len(calls),[c["termination"] for c in calls],flush=True)
    return record

def replays():
    for idx in (0,1,9,10):
        case=CASES[idx]
        src="source:"+str(case[1])+":v1"
        bound=[{"name":"table","ref":src}]
        steps=[]
        if idx==1:
            steps.append(lambda b:tool("find","inspect",kind="method",query="每家门店各有几笔订单"))
        if idx in (0,1):
            steps.append(lambda b:tool("calc","run_analysis",mode="method",inputs=bound,method="aggregate.groups@1",args={"input":"table","group_by":["门店"],"aggregations":[{"name":"笔数","op":"SIZE"}]}))
            body="A 为 3 笔，B 为 1 笔。[[p1]]"
        if idx==9:
            steps.append(lambda b:tool("calc","run_analysis",mode="python",inputs=bound,code="f=data('table')\ny=f.iloc[:,1].to_numpy(dtype=float)\nx=np.arange(len(y))\nv=float(np.polyfit(x,y,1)[0])\nemit_value('slope',v,unit='元／天',label='斜率',scope='连续三日')"))
            body="日收入斜率为 2 元／天。[[p1]]"
        if idx==10:
            steps.append(lambda b:final(handoff("分组计数按键统计各组记录数。",{"kind":"text","block":"b1"},claim="none")))
        else:
            steps.extend([lambda b:final(handoff(body,{"kind":"text","block":"b1"})),lambda b:verdict("b1")])
        rec=trial(RUN/"replay-v2"/case[0],case,"A",ScriptedTransport(steps))
        assert rec["state"]["executions"]==(0 if idx==10 else 1),case
        assert len([c for c in rec["calls"] if c["purpose"]=="review"])==(0 if idx==10 else 1)
        assert rec["answer"].get("answer_id") and rec["state"]["delivery"]=="full"
        if idx==1:
            assert any('"has_standard_match":false' in json.dumps(json.loads(h["message"]["content"]),ensure_ascii=False,separators=(",",":")) for h in rec["history"] if h["message"].get("tool_call_id")=="find")

def live():
    for n,(idx,arms) in enumerate(ORDER,1):
        for arm in arms:
            target=RUN/"live"/f"{n:02}-{CASES[idx][0]}-{arm}"
            if (target/"receipt.json").exists():
                previous=json.loads((target/"receipt.json").read_text(encoding="utf-8"))
                if previous["state"].get("stop_reason")=="network" and not previous["calls"]:
                    target=target.with_name(target.name+"-network-restored")
                else:
                    continue
            if (target/"receipt.json").exists():
                continue
            rec=trial(target,CASES[idx],arm)
            if not any(c["usage"] for c in rec["calls"]):
                raise SystemExit("No billed response; inspect transport before further runs.")
if __name__=="__main__":
    {"replay":replays,"live":live}[sys.argv[1]]()
