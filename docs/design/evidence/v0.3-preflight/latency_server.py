"""Run one isolated signed Web instance and record its normal model/tool path."""
import json
import shutil
import sys
import threading
from app_trials import app_at, catalog, seed
from fixtures import CASES, RUN, dump
from data_kratos.clients.web import Web
from data_kratos.context import api as context_api
from data_kratos.evidence.read_api import read_ref
from data_kratos.runtime import _loop
from data_kratos.runtime.api import request_state
from data_kratos.read.api import request_answer
from data_kratos.storage.api import list_model_calls, get_artifact, read_history

# A and B differ only in the two previously hidden method hints. Same registry order.
order = [('concept','A'),('concept','B'),('drop','B'),('drop','A'),('filter-group','A'),('filter-group','B'),('concept','C'),('concept','A')]
CONSULT_EXAMPLE = '\n纯概念咨询的正文是一项正式文字交付。若只有一个解释性段落，该段为 b1。末行示例：<!--handoff:{"claim":"none","items":[{"id":"explanation","label":"概念解释","kind":"text","required":true,"block":"b1"}]}-->。按实际正文填写，例子中的虚构数字无需登记为业务产物。'
def main():
    index = int(sys.argv[1])
    matched = len(sys.argv) > 2 and sys.argv[2] == 'matched'
    case,arm = [('concept','A'),('filter-group','A')][index] if matched else order[index]
    template = next(t for t in CASES if t[0]==case)
    base = seed(template[1])
    session,_ = json.loads((base/'seed.json').read_text(encoding='utf8'))
    dest = RUN/('matched/web' if matched else 'latency-web')/f'{index+1}-{case}-{arm}'
    shutil.copytree(base/'data', dest/'data')
    app = app_at(dest/'data')
    if arm=='B':
        names = {x['id'] for x in catalog()} | {'clean.missing@1','transform.table@1'}
        _loop.catalog = lambda: [x for x in catalog(include_all=True) if x['id'] in names]
    if arm=='C':
        signed_prompt = context_api.system_prompt()
        context_api.system_prompt = lambda: signed_prompt + CONSULT_EXAMPLE
    server,_ = Web(app).listen()
    threading.Thread(target=server.serve_forever,daemon=True).start()
    prompt = template[2]
    if matched:
        from matched_latency import question
        prompt = question(case)
    print(json.dumps({'url':server.entry_url(),'session':session,'question':prompt,'name':dest.name}),flush=True)
    req_id = sys.stdin.readline().strip()
    if req_id:
        state = request_state(app,req_id)
        answer = request_answer(app,session,req_id) or {}
        calls = list_model_calls(app.store,session,request_id=req_id)
        rows = read_history(app.store,session)
        outputs = {pv['ref']:read_ref(app.store,session,pv['ref']).get('data') for pv in answer.get('product_views',[]) if pv['kind']=='table'}
        record = {'case':case,'arm':arm,'session':session,'state':state,'answer':answer,'tables':outputs,
                  'calls':[{k:c[k] for k in ('purpose','started_at','finished_at','termination','usage','wire','reply','request_sha')} for c in calls],
                  'initial':json.loads(get_artifact(app.store,calls[0]['request_sha'])) if calls else {},
                  'history':[v for v in rows if v['request_id']==req_id]}
        assert app.config().credential not in json.dumps(record,ensure_ascii=False)
        dump(dest/'server.json',record)
    server.shutdown()
    server.server_close()
if __name__=='__main__': main()
