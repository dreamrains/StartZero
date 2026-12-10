"""Collect sanitized fixture traces and directly measured counts, excluding inherited/simulated calls."""
from collections import Counter
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import re
import xml.etree.ElementTree as ET
from zipfile import ZIP_DEFLATED,ZipFile
from fixtures import BASE,CASES,ORDER,PROJECT,RUN,dump
from app_trials import app_at

def read(p):return json.loads(p.read_text(encoding='utf8'))
def metrics(calls):
    usage=[c['usage'] for c in calls if c.get('usage')]
    return {'calls':len(calls),'metered':len(usage),'input':sum(c['prompt_tokens'] for c in usage),'output':sum(c['completion_tokens'] for c in usage),'peak':max([c['prompt_tokens'] for c in usage] or [0]),'cache':sum(c.get('prompt_tokens_details',{}).get('cached_tokens',0) for c in usage),'review':sum(c.get('purpose',c.get('request',{}).get('purpose'))=='review' for c in calls)}
def app_record(path,rec):
    origin=read(path.parent/'origin.json') if (path.parent/'origin.json').exists() else {}
    prior=set(origin.get('prior_call_ids',[]))
    if 'resume' in path.parent.name:
        prior.add(rec['calls'][0]['call_id'])
    prefix=1 if path.parent.name.startswith('prefix-') else 0
    replay=path.parent.parent.name=='replay-v2'
    live=[] if replay else [c for c in rec['calls'][prefix:] if c['call_id'] not in prior]
    tools=[];execs=[]; searches=[]
    for c in rec['calls']:
        for t in c['reply'].get('calls',[]):
            try:a=json.loads(t['arguments'])
            except ValueError:a={'invalid':True}
            tools.append({k:v for k,v in {'name':t['name'],'method':a.get('method'),'mode':a.get('mode'),'kind':a.get('kind'),'ref':a.get('ref'),'offset':a.get('offset'),'inputs':a.get('inputs')}.items() if v is not None})
    for row in rec['history']:
        if row['message']['role']!='tool' or row['request_id']!=rec['state']['request_id']:continue
        try:v=json.loads(row['message']['content'])
        except ValueError:continue
        if not isinstance(v,dict):continue
        if 'has_standard_match' in v:searches.append({'standard':v['has_standard_match'],'ids':[x['id'] for x in v['candidates']]})
        if 'execution_id' in v and ('mode' in v or 'results' in v):
            execs.append({'id':v['execution_id'],'method':v.get('method') or v.get('mode'),'status':v.get('status'),'products':[z.get('ref') for z in v.get('results',[]) if isinstance(z,dict) and z.get('ref')]})
    s=rec['state'];ans=rec['answer']
    sec=(datetime.fromisoformat(live[-1]['finished_at'])-datetime.fromisoformat(live[0]['started_at'])).total_seconds() if live and live[-1].get('finished_at') else 0
    return {'case':rec['case'],'arm':rec['arm'],'request_id':s['request_id'],'attempt_id':s['attempt_id'],'answer_id':ans.get('answer_id'),'delivery':s.get('delivery'),'state':s['state'],'stop':s.get('stop_reason'),'exec_count':s.get('executions'),'executions':execs,'tools':tools,'searches':searches,'items':ans.get('items',[]),'notes':ans.get('notes',[]),'body':ans.get('body',''),'meters':metrics(live),'seconds':round(sec,2),'fixed_calls':len(rec['calls']) if replay else prefix,'call_ids':[c['call_id'] for c in live]}
def main():
    dest=BASE/'records'
    dest.mkdir(exist_ok=True)
    secret=app_at(RUN/'protocol-config').config().credential
    app_runs={}; direct={}; calls={}; primary={}
    def pack(z,key,value):
        data=json.dumps(value,ensure_ascii=False,separators=(',',':')).encode()
        assert secret.encode() not in data
        bad=re.search(rb'Bearer [a-zA-Z0-9_.-]{18,}|"(?:api_key|credential|reasoning_content)"\s*:',data)
        if bad:raise ValueError('sensitive field in '+key)
        z.writestr(key,data)
    with ZipFile(dest/'traces.zip','w',ZIP_DEFLATED,compresslevel=8) as z:
        for group in ('live','secondary','replay-v2'):
            for path in sorted((RUN/group).glob('*/receipt.json')):
                name=group+'/'+path.parent.name; rec=read(path)
                r=app_record(path,rec);app_runs[name]=r
                for c in rec['calls']:
                    if c['call_id'] in r['call_ids']:calls[c['call_id']]=c
                pack(z,name+'.json',{'kind':('fixed prefix + live' if r['fixed_calls']==1 and group=='secondary' else rec['kind']),'case':rec['case'],'arm':rec['arm'],'state':rec['state'],'answer':rec['answer'],'calls':rec['calls'],'request_history':[v for v in rec['history'] if v['request_id']==r['request_id']],'fixed_calls':r['fixed_calls'],'incremental_physical':r['call_ids']})
        for folder in sorted((RUN/'protocol').iterdir()):
            records=[read(f) for f in sorted(folder.glob('[0-9].json'))];name=folder.name
            direct[name]={'meters':metrics(records),'seconds':round(sum(r['seconds'] for r in records),2)}
            for i,r in enumerate(records):
                if r['dispatched']:calls[name+'/'+str(i)]=r
            if (folder/'result.json').exists():direct[name].update(read(folder/'result.json'))
            elif records:
                try:direct[name]['verdict']=json.loads(records[-1]['text'])
                except ValueError:direct[name]['text']=records[-1]['text']
            pack(z,'protocol/'+name+'.json',records)
        for n in ['expected.json','sample-manifest.json','offline.json','web.json','sample-check.json','negative.json','value-checks.json','fixture-checks/checks.json','fallback/checks.json']:
            pack(z,'oracles/'+n,read(RUN/n))
        for f in sorted((RUN/'samples').iterdir()):
            z.write(f,'synthetic/'+f.name)
        z.write(RUN/'fixture-checks/two-parent.zip','synthetic/two-parent.zip')
        z.write(RUN/'web.png','web/edge-result.png')
        web_files=sorted(f for f in (RUN/'web/out').rglob('*') if f.is_file())
        pack(z,'web/static-manifest.json',{f.relative_to(RUN/'web/out').as_posix():sha256(f.read_bytes()).hexdigest() for f in web_files})
        z.write(RUN/'report/pdfpages/contact.jpg','report/pdf-pages.jpg')
        if (RUN/'before-seven/receipt.json').exists():
            pack(z,'oracles/history-before-seven.json',read(RUN/'before-seven/receipt.json'))
    for arm in 'AB':
        denom=hit=py=pyfree=0; cases=[]; mets=[];times=[]
        for i,(idx,unused) in enumerate(ORDER,1):
            name=f'live/{i:02}-{CASES[idx][0]}-{arm}'
            if name=='live/01-group-A':name+='-network-restored'
            r=app_runs[name];expected=CASES[idx][3] if idx<9 else []
            proposed=[t.get('method') or t.get('mode') for t in r['tools'] if t['name']=='run_analysis']
            executed=[e['method'] for e in r['executions'] if e['status']=='completed']
            found=sum(t in executed for t in expected)
            denom+=len(expected);hit+=found
            py+=len(expected) if proposed[:1]==['python'] else 0
            if idx==9:pyfree+=int('python' in executed and r['delivery']=='full')
            cases.append({'name':name,'targets':len(expected),'named_standard_hits':found,'first_proposed':proposed[:1],'executed':executed,'delivery':r['delivery']})
            mets+=[calls[k] for k in r['call_ids']];times.append(r['seconds'])
        primary[arm]={'denominator':denom,'named_standard_hits':hit,'python_first_on_covered':py,'slope_full':pyfree,'deliveries':dict(Counter(x['delivery'] for x in cases)),'meters':metrics(mets),'sum_turn_seconds':round(sum(times),2),'cases':cases}
    dump(dest/'runs.json',app_runs);dump(dest/'protocol.json',direct)
    suite=ET.parse(RUN/'replay-suite.xml').getroot()[0]
    nodes=[n.attrib['classname']+'.'+n.attrib['name'] for n in suite.findall('testcase')]
    dump(dest/'offline.json',{'source':'c08e3a6','checkout':'a0358b2','archive_sha256':sha256((PROJECT/'.runtime/r23-reentry/frozen/candidate-source.zip').read_bytes()).hexdigest(),'lock_sha256':sha256((PROJECT/'uv.lock').read_bytes()).hexdigest(),'start_sha256':sha256((PROJECT/'start.bat').read_bytes()).hexdigest(),'samples':read(RUN/'sample-manifest.json'),'fixture':read(RUN/'fixture-checks/checks.json'),'computations':read(RUN/'offline.json'),'fallback':read(RUN/'fallback/checks.json'),'negative':read(RUN/'negative.json'),'web':read(RUN/'web.json'),'report':read(RUN/'sample-check.json'),'pytest':{k:suite.attrib[k] for k in ('tests','failures','errors','skipped','time')},'replay_nodes':nodes})
    paired_controls=[]
    for left,right in zip(primary['A']['cases'],primary['B']['cases'],strict=True):
        a=read(RUN/left['name']/'receipt.json')['calls'][0]
        b=read(RUN/right['name']/'receipt.json')['calls'][0]
        assert a['messages']==b['messages'] and a['tools'][1:]==b['tools'][1:]
        assert a['tools'][0]['function']['parameters']==b['tools'][0]['function']['parameters']
        paired_controls.append({'A':a['request_sha'],'B':b['request_sha'],'same_messages_and_other_tools':True})
    summary={'baseline':primary,'paired_controls':paired_controls,'all_incremental_model_calls':metrics(list(calls.values())),'trace_sha256':sha256((dest/'traces.zip').read_bytes()).hexdigest()}
    dump(dest/'summary.json',summary)
if __name__=='__main__':main()
