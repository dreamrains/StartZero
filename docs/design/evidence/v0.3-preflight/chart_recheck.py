from protocol_trials import *
src=load(RUN/'protocol/review-omitted-chart-registered/0.json')
msgs=src['request']['messages']
b=json.loads(msgs[1]['content'])
for arm in ('A','B'):
    dest=RUN/'protocol'/('review-gap-repeat-'+arm)
    if (dest/'0.json').exists():continue
    basis=copy.deepcopy(b)
    if arm=='B':
        full=load(RUN/'report/content.json')['rows'][1:]
        for e in basis['evidence']:
            if e['kind']=='table':
                indexes=[next(i for i,row in enumerate(full) if row[0]==r['date']) for r in e['rows']]
                assert indexes==sorted(indexes)
                e['excerpt_row_offsets']=indexes
                e['excerpt_scope']='rows 仅包含上列实际零基行位；两段摘录间的日期连续性不能由相邻展示位置推断。'
    send(dest,0,'review',[msgs[0],{'role':'user','content':compact(basis)}])
