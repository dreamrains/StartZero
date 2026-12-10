import sqlite3
from data_kratos.storage.api import list_model_calls,get_artifact
from protocol_trials import *
system=load(RUN/'replay-v2/group/receipt.json')['calls'][-1]['messages'][0]
# Reuse the real host-selected scope from the current replay suite.
data=next((RUN/'pytest-isolated').glob('test_only_explicitly_reused_ol*/data/kratos.db')).parent
app=app_at(data)
db=sqlite3.connect(data/'kratos.db')
session=db.execute('select session_id from sessions limit 1').fetchone()[0]
reviews=[r for r in list_model_calls(app.store,session) if r['purpose']=='review']
body=json.loads(get_artifact(app.store,reviews[-1]['request_sha']))['messages']
basis=json.loads(body[-1]['content'])
assert 'source:other:v1' not in compact(basis['evidence'])
dest=RUN/'protocol/review-browsed-excluded'
if not (dest/'0.json').exists():send(dest,0,'review',body)
h=load(PROJECT/'.runtime/gap-scope/final-holdout/corrected-H1/audit-wire.json')
basis=json.loads(h['messages'][1]['content'])
basis['question']+=' 可以附全仓总计，有各仓表就够了。'
dest=RUN/'protocol/review-optional-total'
if not (dest/'0.json').exists():send(dest,0,'review',[system,{'role':'user','content':compact(basis)}])
