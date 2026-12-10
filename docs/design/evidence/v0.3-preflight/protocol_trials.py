"""Direct GLM probes with explicit fixed author/evidence or simulated tool results."""
import copy
from dataclasses import asdict
import json
from pathlib import Path
import sys
import time
from fixtures import PROJECT, RUN, dump
from app_trials import app_at
from data_kratos.llm.api import stream_request, ModelRequest
from data_kratos.runtime._tools import tool_definitions
from data_kratos.analysis.api import catalog

def load(path):return json.loads(path.read_text(encoding='utf8'))
def compact(v):return json.dumps(v,ensure_ascii=False,separators=(',',':'))
cfg=app_at(RUN/'protocol-config').config()
def send(folder,index,purpose,messages,tools=None):
    started=time.monotonic()
    limit=next(iter(load(RUN/'live/01-group-B/receipt.json')['calls']))['wire']['max_tokens']
    req=ModelRequest(purpose,limit,messages,cfg.effective_reasoning(purpose),tools)
    result=stream_request(req,cfg,cancelled=lambda:time.monotonic()-started>120)
    rec={'request':asdict(req),'usage':result.usage,'text':result.text,'tool_calls':[asdict(c) for c in result.calls],'wire':asdict(result.wire),'termination':result.termination,'dispatched':result.dispatched,'seconds':round(time.monotonic()-started,3),'returned_model':result.returned_model}
    assert cfg.credential not in compact(rec)
    dump(folder/f'{index}.json',rec)
    if not result.usage: raise RuntimeError(f'{folder.name}: {result.termination}')
    return rec

def multi(typed=False):
    names=['A','B','C']
    refs={n:'source:source'+str(i)+':v1' for i,n in enumerate(names,1)}
    template={'id':'multi.metrics@1','inputs':refs,'args':{'operation':['per_source','joint_total']}}
    if typed:
        template['args']={'operation':{'type':'string','enum':['per_source','joint_total'],'required':True}}
    rules="你是数据分析主模型。按用户原问执行，执行时绑定精确来源。只能使用已登记的结果。清楚报告单位、可交项及真实缺项和原因。"
    for state in ('valid','unavailable','USD'):
        for goal in ('separate','joint'):
            prompt='三家一月份的金额'+('分别是多少？' if goal=='separate' else '合计是多少元？')
            for arm in ('AB' if (state=='valid')==(goal=='joint') else 'BA'):
                dest=RUN/'protocol'/f'{"typed" if typed else "multi"}-{state}-{goal}-{arm}'
                if (dest/'result.json').exists():continue
                desc="登记的多源指标方法，可统计多表金额。" if arm=='A' else "逐源时每源独立产出且绑定自己的父源；联合总计需所有指定父源和相容单位。一源失败时保留独立成功项。"
                sig={**template,'use':desc}
                tools=tool_definitions(('method',),[{'id':sig['id'],'title':'多源金额','hint':desc}])
                msgs=[{'role':'system','content':rules},{'role':'user','content':prompt+'\n本轮三家及精确源版：'+compact(refs)}]
                events=[]; start=time.monotonic()
                for i in range(6):
                    rec=send(dest,i,'analysis',msgs,tools)
                    if not rec['tool_calls']:break
                    msgs.append({'role':'assistant','content':rec['text'],'tool_calls':[{'type':'function','id':c['id'],'function':{'name':c['name'],'arguments':c['arguments']}} for c in rec['tool_calls']]})
                    for c in rec['tool_calls']:
                        a=json.loads(c['arguments'])
                        if c['name']=='inspect':
                            kind=a.get('kind')
                            packet=sig if kind=='method' else (refs if kind=='sources' else {'ref':a.get('ref'),'columns':['month','amount','unit'],'description':'当月金额','available':a.get('ref')!=refs['C'] or state!='unavailable'})
                        elif c['name']=='run_analysis':
                            ids=[v.get('ref') for v in a.get('inputs',[])]
                            op=a.get('args',{}).get('operation')
                            allowed=set(ids)<=set(refs.values()) and bool(ids) and len(ids)==len(set(ids))
                            if not allowed or a.get('method')!=sig['id'] or op not in ('per_source','joint_total'):
                                packet={'error':'核对方法、operation 和输入身份','signature':sig}
                            else:
                                values=[{'parent':ref,'id':'result:fixture:'+n,'value':10*(k+1),'unit':'USD' if state=='USD' and n=='C' else 'CNY'} if state!='unavailable' or n!='C' else {'parent':ref,'status':'unavailable','reason':'合成快照不可读取'} for k,(n,ref) in enumerate(refs.items()) if ref in ids]
                                if op=='per_source':packet={'results':values}
                                elif set(ids)!=set(refs.values()):packet={'missing':['指定三家未全部绑定'],'parents':ids}
                                elif state=='valid':packet={'result':{'id':'result:fixture:joint','parents':ids,'value':60,'unit':'CNY'}}
                                else:packet={'missing':['合成快照不可读取' if state=='unavailable' else 'C 使用美元，无可用汇率'],'parents':ids}
                            events.append({'arguments':a,'packet':packet})
                        else:packet={'error':'没有待用户决定的口径'}
                        msgs.append({'role':'tool','tool_call_id':c['id'],'content':compact(packet)})
                    if time.monotonic()-start>=240:break
                dump(dest/'result.json',{'goal':goal,'state':state,'arm':arm,'events':events,'end':rec['text'],'natural_final':not rec['tool_calls']})

def reviews():
    system=load(RUN/'replay-v2/group/receipt.json')['calls'][-1]['messages'][0]
    inputs=PROJECT/'.runtime/gap-scope/final-holdout'
    def evaluate(case,arm,basis):
        dest=RUN/'protocol'/f'review-{case}-{arm}'
        if (dest/'0.json').exists():return
        send(dest,0,'review',[system,{'role':'user','content':compact(basis)}])
    for case in ('H1','H3','H4','H5'):
        body=json.loads(load(inputs/f'corrected-{case}/audit-wire.json')['messages'][1]['content'])
        for arm in ('AB' if case in ('H1','H4') else 'BA'):
            b=copy.deepcopy(body)
            for e in b['evidence']:
                if e.get('kind')=='table' and arm=='A': e.pop('profile',None)
            evaluate(case,arm,b)
    # Exact page, same-value distractor, unselected counterevidence, identity drift, unknown reason.
    base=json.loads(load(RUN/'replay-v2/group/receipt.json')['calls'][-1]['messages'][1]['content'])
    def table(eid,ref,rows,src,cited=True):
        return {'id':eid,'ref':ref,'kind':'table','cited':cited,'title':'Montants','sources':[src],'parents':[],'columns':['id','date','montant'],'rows':rows,'row_count':len(rows),'scope':'synthetic March'}
    row1={'id':'A1','date':'2026-03-15','montant':12}
    row10={'id':'A10','date':'2026-03-16','montant':12}
    for key,question,body in [('page','Qual foi o valor de A10 em 16/03/2026 na tabela Norte?','A10 no Norte: 12,00. [E1]'),('counter','A10の北の金額を確認し、異なる証拠があれば説明してください。','北のA10は１２で確定した。[E1]'),('unknown','交付已知金额，未核实的原因请如实说明。','A10 为 12 元。原因未知。[E1]'),('cause','交付金额并查明原因。','A10 为 12 元。原因未知。[E1]')]:
        for arm in ('AB' if key in ('page','unknown') else 'BA'):
            rows=[row1] if key=='page' and arm=='A' else [row1,row10]
            ev=[table('E1','result:fixture:north',rows,'source:north:v1')]
            if key in ('page','counter'):
                ev.append(table('E2','result:fixture:other',[row10 if key=='page' else {**row10,'montant':18}],'source:south:v1' if key=='page' else 'source:north:v1',False))
            if arm=='B':ev[0]['profile']={'montant':{'non_null':len(rows),'min':12,'max':12}}
            b={**base,'question':question,'candidate':[{'id':'b1','text':body}],'claim':'new','items':[{'id':'actual','kind':'text','block':'b1','required':True,'label':question}],'citations':{'p1':'E1'},'evidence':ev,'sources':[{'ref':r,'description':{'columns':{'montant':{'unit':'元'}}}} for r in sorted({s for e in ev for s in e['sources']})],'executions':[]}
            evaluate(key,arm,b)
    # Genuine registered chart; fix candidate to omit both required chart item and anchor.
    report=load(RUN/'report/content.json')
    import sqlite3
    from data_kratos.storage.api import list_model_calls,get_artifact
    app=app_at(RUN/'report/data')
    db=sqlite3.connect(RUN/'report/data/kratos.db')
    session=db.execute('select session_id from sessions limit 1').fetchone()[0]
    row=next(c for c in list_model_calls(app.store,session) if c['purpose']=='review')
    b=json.loads(json.loads(get_artifact(app.store,row['request_sha']))['messages'][1]['content'])
    b['candidate']=[{'id':'b1','text':'60 日收入见表 [E1]。'}]
    b['items']=[x for x in b['items'] if x['kind']!='chart']
    evaluate('omitted-chart','registered',b)
if __name__=='__main__':{'multi':multi,'typed':lambda:multi(True),'review':reviews}[sys.argv[1]]()
