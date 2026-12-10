"""Rebuild the four saved originals before any seven-day result exists."""
from unittest.mock import patch
import json
from more_trials import history_setup
from app_trials import *
from data_kratos.runtime.api import confirm_source_description
from data_kratos.runtime import _loop

root=RUN/'before-seven'
def prepare():
    if (root/'receipt.json').exists():return
    app=app_at(root/'data',ScriptedTransport([]))
    session=open_session(app)
    for name,blob in [('daily',(SAMPLES/'daily.csv').read_bytes()),('online',b'id,amount\nA1,10\nA2,20\n'),('store',b'id,amount\nB1,10\nB2,20\n')]:
        s=upload_source(app,session,name+'.csv',blob)
        confirm_source_description(app,session,s['ref'],0,{'grain':'自然日每日一行' if name=='daily' else '每行一笔','columns':{'amount':{'meaning':'实际金额','unit':'元'}}})
    turns={}
    for key,src,question,code,body,kind in [
        ('daily','daily','保存 60 日金额日表',"emit_table('daily',data('s'),title='日表',scope='每自然日一行，元')",'完整日表。[[p1]]','table'),
        ('30_days','daily','保存截至 2026-03-01 含首尾的最近 30 日金额。',"f=data('s').sort_values('date');emit_value('window',int(f.tail(30)['amount'].sum()),unit='元',label='近30天',scope='2026-01-31 至 2026-03-01，含首尾')",'近 30 日合计 1365 元。[[p1]]','value'),
        ('online','online','保存线上 A 的金额汇总',"emit_value('total',int(data('s')['amount'].sum()),unit='元',label='金额',scope='线上 A')",'线上 A 合计 30 元。[[p1]]','value'),
        ('store','store','保存门店 B 的金额汇总',"emit_value('total',int(data('s')['amount'].sum()),unit='元',label='金额',scope='门店 B')",'门店 B 合计 30 元。[[p1]]','value'),
        ('topic',None,'四分位距是什么？',None,'第三四分位数与第一四分位数的差。','text')]:
        if code:
            steps=[lambda _,c=code,n=src:tool('compute','run_analysis',mode='python',inputs=[{'name':'s','ref':'source:'+n+':v1'}],code=c)]
            def page(msg):
                r=json.loads(msg['messages'][-1]['content'])['results']
                return tool('page','inspect',kind='result',ref=next(x['ref'] for x in r if x['kind']=='table'),offset=0,limit=3)
            if key=='daily':steps.append(page)
            steps.extend([lambda _,t=body,k=kind:final(handoff(t,{'kind':k,'ref':'p1'})),lambda _:verdict('b1')])
        else:steps=[lambda _:final(handoff(body,{'kind':'text','block':'b1'},claim='none'))]
        app.transport.steps[:]=steps
        state=submit_request(app,session,question)
        ans=request_answer(app,session,state['request_id'])
        assert ans and (not code or ans['products']),key
        turns[key]={'question':question,'answer':ans}
    hist=read_history(app.store,session)
    assert hist[18]['message']['content']=='四分位距是什么？'
    dump(root/'history.json',hist);dump(root/'receipt.json',{'session':session,'turns':turns})
if __name__=='__main__':
    prepare()
    if sys.argv[1]=='live':
        source,original,turns,normal,project=history_setup(root)
        session=original['session']
        q='Revise the saved 30-day daily amount to the last seven calendar days. Keep the end date of March 1, 2026, the source, unit and all other conditions. Compute and save the revised total. Answer in English.'
        for arm in 'BA':
            dest=RUN/'secondary'/('history-fresh-seven-'+arm)
            with patch.object(_loop,'model_view',project if arm=='B' else normal):
                if not (dest/'receipt.json').exists():trial(dest,('fresh-seven',None,q),'history'+arm,history=(root,session))
                nextdir=RUN/'secondary'/('history-fresh-tail-'+arm)
                if not (nextdir/'receipt.json').exists():
                    # Each continuation retains that arm's actual new result.
                    tail='日本語で、元の30日間の合計と、最初の日別表の末尾3行の日付・金額を再掲してください。計算は不要です。'
                    trial(nextdir,('fresh-tail',None,tail),'history'+arm,history=(dest,session))
