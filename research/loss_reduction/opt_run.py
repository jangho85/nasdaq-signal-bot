import os, sys; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'regime_router')); sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sys, pickle, time
import opt_lib as O
m=O.m; R=O.R
bars=m.load_csv(W + '/nq15_1h.csv'); lower=m.Lower(m.load_csv(W + '/nq15_5m_win.csv'))
ctx=m.prepare(bars); R.CFG["feat"]=R.build_daily(bars); O.SMA.update(O.sma_feat(bars))
cfgs={'E':{}, 'F1':{'scale':True}}
for n in (50,100,200): cfgs[f'F2_{n}']={'ma':n}
for a in (1.5,2.5,3.5):
    for g in (0.75,1.5): cfgs[f'F3_{a}_{g}']={'atr_exit':(a,g)}
out={}; t0=time.time()
for k,c in cfgs.items():
    out[k]=O.run(bars,lower,ctx,**c); print(k,len(out[k]),round(time.time()-t0),flush=True)
    pickle.dump(out,open(W + '/opt1.pkl','wb'))
