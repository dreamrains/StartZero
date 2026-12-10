from app_trials import trial, final, handoff, ScriptedTransport
from fixtures import RUN,dump
case=('omitted-required','trend','请按日交付收入折线图。')
rec=trial(RUN/'replay-v2/omitted-required',case,'A',ScriptedTransport([lambda _:final(handoff('可以按日展示收入。',{'kind':'text','block':'b1'},claim='none'))]*2))
reviews=sum(c['purpose']=='review' for c in rec['calls'])
assert reviews==0 and rec['state']['executions']==0 and not rec['answer'].get('product_views')
dump(RUN/'negative.json',{'original':case[2],'expected':'registered line','declared':rec['answer'].get('items'),'delivered_chart':False,'host_review_count':reviews,'independent_business_check':'fail','host_delivery':rec['state']['delivery']})
