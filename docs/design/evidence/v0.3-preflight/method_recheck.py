from more_trials import run
from fixtures import CASES
for idx in (1,7):
    run('first-divergence-'+CASES[idx][0]+'-B',CASES[idx],'B')
