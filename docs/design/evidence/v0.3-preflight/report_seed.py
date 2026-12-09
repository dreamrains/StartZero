"""Make a real table and chart through normal local execution and publication."""
import csv
import io
import json
from app_trials import app_at, open_session, submit_request, upload_source, request_answer, final, tool, verdict, handoff, ScriptedTransport
from data_kratos.read.api import result_file
from fixtures import RUN,SAMPLES,dump
root=RUN/"report"
app=app_at(root/"data",ScriptedTransport([]))
session=open_session(app)
source=upload_source(app,session,"daily.csv",(SAMPLES/"daily.csv").read_bytes())
code="""f=data('daily').copy()
for n in range(2,10):
    f['情景 '+str(n)+' (CNY)']=f['amount']*n
emit_table('table',f,title='日收入及情景值',scope='合成 60 日，情景列为倍数推算')
emit_chart('trend','table','line','date','amount',title='日收入 Daily revenue（元）')"""
body="60 日合成收入从 1 元增加至 60 元。情景列仅表示基准金额乘以对应倍数，缺少实际成本，无法核算利润。[[p1]] [[p2]]"
app.transport.steps[:]=[lambda _:tool("report","run_analysis",mode="python",inputs=[{"name":"daily","ref":source["ref"]}],code=code),
    lambda _:final(handoff(body,{"kind":"table","block":"b1","ref":"p1"},{"kind":"chart","block":"b1","ref":"p2","chart_kind":"line"})),lambda _:verdict("b1")]
state=submit_request(app,session,"展示合成日收入的表和折线，并列出二至九倍情景，说明限制。")
a=request_answer(app,session,state["request_id"])
assert a['delivery']=='full' and len(a['product_views'])==2
table,chart=a['product_views']
def get(item,fmt):
    return result_file(app,session,item['ref'],fmt,a['answer_id'])['data']
values=list(csv.reader(io.StringIO(get(table,'csv').decode('utf-8-sig'))))
assert len(values)==61 and len(values[0])==10 and int(values[-1][-1])==540
(root/"chart.html").write_bytes(get(chart,'html'))
dump(root/"content.json",{"body":a["body"],"rows":values,"answer_id":a["answer_id"],"products":a["products"],"source_version":source["file_version_id"]})
print(a['answer_id'],len(values)-1,len(values[0]))
