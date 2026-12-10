"""Read-only phase timing for the signed natural trials and six real Web requests."""
from datetime import datetime
from hashlib import sha256
from pathlib import Path
import json
import math
import sqlite3
import statistics
from fixtures import BASE,RUN,dump
from data_kratos.publication.api import parse_candidate

def read(path):
    return json.loads(path.read_text(encoding='utf8'))

def seconds(start, end):
    return round((datetime.fromisoformat(end)-datetime.fromisoformat(start)).total_seconds(),3)

def profile(folder,record):
    request=record['state']['request_id']
    with sqlite3.connect((folder/'data/kratos.db').resolve().as_uri()+'?mode=ro',uri=True) as db:
        start,end=db.execute('select r.created_at,a.created_at from requests r left join answers a using(request_id) where r.request_id=?',(request,)).fetchone()
        events=db.execute('select kind,payload,created_at from events where attempt_id=? order by seq',(record['state']['attempt_id'],)).fetchall()
    spans=[{'role':c['purpose'],'finish':c['termination'],'start_s':seconds(start,c['started_at']),'s':seconds(c['started_at'],c['finished_at']),'request_sha':c['request_sha'],'tokens':c['usage'],'tools':[t['name'] for t in c['reply']['calls']]} for c in record['calls']]
    return {'name':folder.name,'case':record['case'],'arm':record['arm'],'request':request,'answer':record['state'].get('answer_id'),
            'delivery':record['state'].get('delivery'),'executions':record['state'].get('executions'),'accept_to_commit_s':seconds(start,end) if end else None,
            'spans':spans,'stages':[{'kind':k,'stage':json.loads(payload).get('stage'),'s':seconds(start,t)} for k,payload,t in events],
            'analysis_s':round(sum(c['s'] for c in spans if c['role']=='analysis'),3),'review_s':round(sum(c['s'] for c in spans if c['role']=='review'),3)}

def distribution(values):
    ordered=sorted(values)
    return {'n':len(values),'p50':round(statistics.median(values),3),'p95_nearest_rank':ordered[math.ceil(.95*len(values))-1],'max':max(values)}

def main():
    old=[]
    for file in sorted((RUN/'live').glob('*/receipt.json')):
        rec=read(file)
        if rec['calls']:
            old.append(profile(file.parent,rec))
    assert len(old)==26
    tests=[]
    for folder in sorted((RUN/'latency-web').glob('*')):
        record=read(folder/'server.json')
        browser=read(folder/'browser.json')
        assert record['state']['request_id']==browser['request']
        row=profile(folder,record)
        rendered=record['answer']
        assert browser['answer']==rendered['answer_id']
        completed=[]
        for event in record['history']:
            if event['role']!='tool':
                continue
            packet=json.loads(event['message']['content'])
            if isinstance(packet,dict) and packet.get('execution_id') and packet.get('mode') and packet.get('status')=='completed':
                completed.append(packet.get('method') or packet['mode'])
        text_turns=[c for c in record['calls'] if c['purpose']=='analysis' and c['termination']=='stop']
        first_author_items=parse_candidate(text_turns[0]['reply']['text'])['items'] if text_turns else None
        output_rows=[v['rows'] for v in record['tables'].values() if isinstance(v,dict) and 'rows' in v]
        if record['case']=='drop':
            oracle=any([line[0] for line in rows]==[1,2,3] and all(line[-1] is not None for line in rows) for rows in output_rows)
        elif record['case']=='filter-group':
            oracle=any(sorted(rows)==[['A',2],['B',1]] for rows in output_rows)
        else:
            oracle=not completed and all(c['purpose']!='review' for c in record['calls'])
        row.update({'browser':browser,'body':rendered.get('body'),'published_items':rendered.get('items'),'tables':record['tables'],
                    'expected_data_or_consult_zero_execution_zero_review':oracle,
                    'first_author_items':first_author_items,'completed_methods':completed,'cohort':'consult_example' if int(folder.name.split('-')[0])>6 else 'method_hints',
                    'methods':[(json.loads(t['arguments']).get('method') or json.loads(t['arguments']).get('mode')) for c in record['calls'] for t in c['reply']['calls'] if t['name']=='run_analysis'],
                    'response_sha256':sha256(rendered.get('body','').encode()).hexdigest(),
                    'tool_hints':record['initial']['tools'][0]['function']['description'].split('方法短提示：')[-1]})
        row['first_useful_dom_s']=round(browser['answerDomMs']/1000,3) if browser.get('answerDomMs') is not None else None
        tests.append(row)
    primary=[r for r in tests if r['cohort']=='method_hints']
    extra=[r for r in tests if r['cohort']=='consult_example']
    assert len(primary)==6 and len(extra)==2
    for case in {r['case'] for r in primary}:
        pair=[r for r in primary if r['case']==case]
        def initial(row):
            return read(RUN/'latency-web'/row['name']/'server.json')['initial']
        a,b=map(initial,pair)
        assert a['messages']==b['messages'] and a['tools'][1:]==b['tools'][1:]
        assert a['tools'][0]['function']['parameters']==b['tools'][0]['function']['parameters']
    candidate,baseline=map(initial,extra)
    assert candidate['tools']==baseline['tools'] and candidate['messages'][1:]==baseline['messages'][1:]
    assert candidate['messages'][0]['content'].startswith(baseline['messages'][0]['content'])
    suffix=candidate['messages'][0]['content'][len(baseline['messages'][0]['content']):]
    assert suffix
    time=sum(x['accept_to_commit_s'] for x in old)
    summary={'prior_wall_s':distribution([x['accept_to_commit_s'] for x in old]),
             'prior_composition_s':{k:round(sum(r[k] for r in old),3) for k in ['accept_to_commit_s','analysis_s','review_s']},
             'prior_model_interval_fraction':round(sum(x['analysis_s']+x['review_s'] for x in old)/time,4),
             'experiment_calls':sum(len(r['spans']) for r in tests),'experiment_reviews':sum(c['role']=='review' for r in tests for c in r['spans']),
             'consult_candidate_suffix':suffix}
    dump(BASE/'records/latency-2026-12-09.json',{'summary':summary,'prior':old,'browser_pairs':tests})
    print(summary)
if __name__=='__main__':main()
