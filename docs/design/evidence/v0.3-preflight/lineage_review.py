"""Same actual registered inputs; separately audit positive and negative column identity."""
from protocol_trials import *
system=load(RUN/'replay-v2/group/receipt.json')['calls'][-1]['messages'][0]
for kind in ('direct','parent'):
    for state in ('correct','incorrect'):
        dest=RUN/'protocol'/f'review-lineage-{kind}-{state}'
        if (dest/'0.json').exists():continue
        basis=load(PROJECT/f'.runtime/r20-parent/edge-{kind}-{state}/audit.json')['basis']
        send(dest,0,'review',[system,{'role':'user','content':compact(basis)}])
