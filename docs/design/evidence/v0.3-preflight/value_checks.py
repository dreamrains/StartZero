"""Independently check registered contents against the fixed eleven source questions."""
from fixtures import RUN,CASES,ORDER,dump
from pathlib import Path
import json
def main():
    result={}
    for i,(idx,_) in enumerate(ORDER,1):
        key=CASES[idx][0]
        for arm in 'AB':
            name=f'{i:02}-{key}-{arm}'+('-network-restored' if (i,arm)==(1,'A') else '')
            rec=json.loads((RUN/'live'/name/'receipt.json').read_text(encoding='utf8'))
            products=[]
            for row in rec['history']:
                if row['role']=='tool':
                    packet=json.loads(row['message']['content'])
                    if isinstance(packet,dict) and packet.get('execution_id'):products.extend(packet.get('results',[]))
            evidence=[]
            for p in products:
                preview=p.get('preview') or p.get('stats',{}).get('preview') or []
                if key.startswith('group') or key=='filter-group':
                    good=len(preview)==2 and [r[:2] for r in preview]==[['A',2 if key=='filter-group' else 3],['B',1]]
                elif key=='drop':good=[r[0] for r in preview]==[1,2,3] and all(r[-1] is not None for r in preview)
                elif key=='product':good=[r[-1] for r in preview]==[10,9,12,7] and [r[-2] for r in preview]==[10,9,12,None]
                elif key=='top':good=[r[0] for r in preview]==[3,1,2]
                elif key=='diagnose':
                    txt=rec['answer']['body']
                    good=p['kind']=='summary' and all(w in txt for w in ['百分数','行键','25%','50%']) and rec['state']['executions']==1
                elif key=='convert':good=[r[-1] for r in preview]==[0.25,0.5,None]
                elif key=='slope':good=p['kind']=='value' and abs((p.get('value') or 0)-2)<1e-7
                else:good=False
                if good:evidence.append(p['ref'])
            if key=='concept':
                assert rec['state']['executions']==0 and all(c['purpose']!='review' for c in rec['calls'])
            else:assert evidence,name
            result[name]={'accepted_registered_refs':evidence,'formal_delivery':rec['state']['delivery'],'concept_zero_execution_review':key=='concept'}
    dump(RUN/'value-checks.json',result)
if __name__=='__main__':main()
