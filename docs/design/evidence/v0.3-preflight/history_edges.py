import json
import shutil
import sys
from unittest.mock import patch
from more_trials import history_setup, run
from app_trials import app_at,capture
from fixtures import RUN,dump
from data_kratos.runtime import _loop
from data_kratos.runtime.api import revoke_source,answer_confirmation,request_state
from data_kratos.storage.api import read_card
source,original,turns,normal,project=history_setup()
session=original['session']
if sys.argv[1]=='offline':
    dest=RUN/'fallback'
    shutil.copytree(source/'data',dest/'data')
    app=app_at(dest/'data')
    before=normal(app,session,9999)
    assert len(project(app,session,9999))==len(before)-17
    old=turns[0]['answer']['products']
    turns[0]['answer']['products']=['result:missing:broken']
    assert project(app,session,9999)==before
    turns[0]['answer']['products']=old
    revoke_source(app,session,'source:daily:v1')
    current=normal(app,session,9999)
    assert project(app,session,9999)==current and current!=before
    dump(dest/'checks.json',{'closed_messages_replaced':18,'index_messages':1,'bad_ref_returns_authorized_original':True,'revoked_returns_current_authorized_original':True,'physical_calls':0})
else:
    for arm in 'AB':
        with patch.object(_loop,'model_view',project if arm=='B' else normal):
            run('history-duplicate-'+arm,('duplicate',None,"Repite en español el importe de la primera respuesta guardada sobre ventas en línea de A, con su fuente. No recalcules ni sustituyas el resultado de la tienda aunque tenga el mismo valor."),'history'+arm,history=(source,session))
            src=RUN/'secondary'/('history-ambiguous-'+arm)
            pilot=RUN/'secondary'/('history-resume-'+arm)
            if (pilot/'receipt.json').is_file():
                old=json.loads((pilot/'receipt.json').read_text(encoding='utf8'))
                app=app_at(pilot/'data')
                capture(app,session,request_state(app,old['state']['request_id']),pilot,('resume',None,''),'history'+arm,'asynchronous pilot')
            dest=RUN/'secondary'/('history-resume-sync-'+arm)
            if (dest/'receipt.json').exists():continue
            shutil.copytree(src/'data',dest/'data')
            app=app_at(dest/'data')
            prev=json.loads((src/'receipt.json').read_text(encoding='utf8'))
            cid=prev['state']['card_id'];card=read_card(app.store,cid)
            q=card['questions'][0]
            choice=next(o['id'] for o in q['options'] if '7' in o['label'] and '30' not in o['label'])
            state=answer_confirmation(app,session,cid,[{'id':q['id'],'option_id':choice}])
            capture(app,session,state,dest,('resume',None,''),'history'+arm,'live continuation')
            dump(dest/'origin.json',{'prior_call_ids':[c['call_id'] for c in prev['calls']],'card':cid,'choice':choice})
