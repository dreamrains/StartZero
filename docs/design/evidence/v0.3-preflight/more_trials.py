"""Isolated, one-variable GLM method, history, and handoff probes."""
import json
import sys
from contextlib import ExitStack
from unittest.mock import patch
from app_trials import trial, ScriptedTransport, tool
from fixtures import RUN, PROJECT, CASES, dump
from data_kratos.runtime import _loop, _tools
from data_kratos.analysis import _python
from data_kratos.llm.api import HttpTransport
from data_kratos.evidence.read_api import session_answers

ZERO="只有本次查词没有命中标准方法。省略 query 用 inspect(kind='method',limit=5,offset=0) 浏览目录，沿 next_offset 翻页。按 ref 读取确切版本签名。"
PURPOSE="标准方法未覆盖的自由计算，例如最小二乘趋势估计；先查可组合的现有方法。"
QUERIES={1:"每家门店各有几笔订单",3:"帮我把钱没填的那笔拿掉",9:"这几天平均每天多赚多少"}
ORIGINAL=_tools._inspect_method
def feedback(args):
    out=ORIGINAL(args)
    if 'query' in args and out.get('has_standard_match') is False:
        return {**out,'next':ZERO}
    return out

class Prefix:
    def __init__(self,query):
        assert ORIGINAL({'query':query})['has_standard_match'] is False
        self.first=ScriptedTransport([lambda _:tool('fixed-search','inspect',kind='method',query=query)])
        self.live=HttpTransport()
    def send(self,*args,**kw):
        return (self.first if self.first.steps else self.live).send(*args,**kw)

def run(key,case,arm,transport=None,history=None):
    dest=RUN/'secondary'/key
    if (dest/'receipt.json').is_file():
        previous=json.loads((dest/'receipt.json').read_text(encoding='utf8'))
        if previous['state'].get('stop_reason')!='rate_limited':return
        dest=dest.with_name(dest.name+'-after-throttle')
        if (dest/'receipt.json').is_file():return
    rec=trial(dest,case,arm,transport,history)
    physical=rec['calls'][1:] if isinstance(transport,Prefix) else rec['calls']
    dump(dest/'origin.json',{'fixed_prefix_calls':int(isinstance(transport,Prefix)),'live_calls':len(physical),'history_seed':str(history[0].name) if history else None})
    if not any(c['usage'] for c in physical): raise RuntimeError('No metered provider result: '+key)

def methods():
    for idx,q in QUERIES.items():
        for arm in ('BA' if idx==3 else 'AB'):
            with patch.object(_tools,'_inspect_method',feedback if arm=='B' else ORIGINAL):
                run('prefix-'+CASES[idx][0]+'-'+arm,CASES[idx],'7'+arm,Prefix(q))
        # Unmodified natural control is the same seed and 7 hints in the primary batch.
        with patch.object(_tools,'_inspect_method',feedback):
            run('zero-natural-'+CASES[idx][0]+'-B',CASES[idx],'7B')
    for idx in (4,6,9,10):
        with ExitStack() as stack:
            stack.enter_context(patch.object(_python,'HINT',PURPOSE))
            orig=_python.contract
            def revised():
                c=orig()
                return {**c,'applicable':PURPOSE,'example':{'mode':'python','inputs':[{'name':'series','ref':'source:trend:v1'}],'code':"f=data('series')\ny=f.iloc[:,1].to_numpy(dtype=float)\nx=np.arange(len(y))\nemit_value('slope',float(np.polyfit(x,y,1)[0]),unit='元／天',label='日趋势',scope='等间隔自然日')"}}
            stack.enter_context(patch.object(_python,'contract',revised))
            run('python-'+CASES[idx][0]+'-B',CASES[idx],'7B')

def history_setup(source=None):
    source=source or PROJECT/'.runtime/r22-r23/closed-history'
    original=json.loads((source/'receipt.json').read_text(encoding='utf8'))
    turns=list(original['turns'].values())
    signed=json.loads((source/'history.json').read_text(encoding='utf8'))
    normal=_loop.model_view
    # Cut after four whole closed requests. Only index entries verified by the current read view.
    def project(app,session,seq,converge=False):
        current=normal(app,session,seq,converge)
        visible={a['answer_id']:a for a in session_answers(app.store,session,limit=100)}
        cut=18
        records=[]
        for t in turns[:4]:
            a=t['answer']
            if a['answer_id'] not in visible or visible[a['answer_id']].get('redacted'):
                return current
            from data_kratos.evidence.read_api import answer_view
            active=answer_view(app.store,session,a['answer_id'])
            if active.get('redacted') or not set(a['products'])<=set(active['products']): return current
            records.append({'question':t['question'],'answer_ref':'answer:'+a['answer_id'],'products':a['products'],'sources':[x['ref'] if isinstance(x,dict) and 'ref' in x else x for x in active['sources']]})
        if len(current)<=cut or current[cut]['role']!='user' or current[cut]['content']!=signed[cut]['message']['content']:return current
        return [{'role':'user','content':'以下已闭合请求的授权索引，可按引用读取原答。'+json.dumps(records,ensure_ascii=False)}]+current[cut:]
    return source,original,turns,normal,project

def histories():
    source,original,turns,normal,project=history_setup()
    questions={'revision':"Change the original daily window to the last seven calendar days, ending March 1 inclusive. Keep the other conditions and use the existing saved result when applicable. Answer in English.",
               'restore':"日本語で、保存済みの当初30日間の合計と、最初の日別表の末尾3行の日付・金額をそのまま再掲してください。再計算は不要です。",
               'ambiguous':"Compare the saved daily result to the recent period. I have not decided whether recent means 7 or 30 days; please ask me to choose in English before calculating.",
               'short':"谢谢，明白了。"}
    for i,(name,q) in enumerate(questions.items()):
        for arm in ('AB' if i%2==0 else 'BA'):
            with patch.object(_loop,'model_view',project if arm=='B' else normal):
                run('history-'+name+'-'+arm,(name,None,q),'history'+arm,history=(source,original['session']))

def handoffs():
    cases={'line':'请用日收入作一张折线图，并同时交付每日收入表。','table':'只给每日收入表，不要图。','optional':'说明三天收入变化，若确有帮助可以配图。','withdraw':'原想要折线和表，现在撤回折线，只要每日收入表。'}
    for name,q in cases.items():
        run('handoff-'+name,(name,'trend',q),'7A')
if __name__=='__main__':
    {'methods':methods,'history':histories,'handoff':handoffs}[sys.argv[1]]()
