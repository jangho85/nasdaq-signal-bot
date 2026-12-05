import os, sys; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
B = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(B, 'hold_longer'), os.path.join(B, 'loss_reduction'), os.path.join(B, 'regime_router')]
import sys,pickle,time
import run3_lib as L3
m=L3.m;R=L3.R;O=L3.O
bars=m.load_csv(W + '/nq15_1h.csv'); lower=m.Lower(m.load_csv(W + '/nq15_5m_win.csv'))
ctx=m.prepare(bars); R.CFG["feat"]=R.build_daily(bars); O.SMA.update(O.sma_feat(bars))
cfg={'G1':{}}
for T in ('T1','T2','T3'):
    for xn,X in (('X1',(300.,150.,50.)),('X2',(400.,200.,50.))): cfg[f'H_{T}_{xn}']={'T':T,'X':X}
out={};t0=time.time()
for k,c in cfg.items():
    out[k]=L3.run(bars,lower,ctx,**c); print(k,len(out[k]),round(time.time()-t0),flush=True)
    pickle.dump(out,open(W + '/opt3.pkl','wb'))
