import os, sys; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
B = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(B, 'hold_longer'), os.path.join(B, 'loss_reduction'), os.path.join(B, 'regime_router')]
import sys,pickle,time
import bt_lib as B
m=B.m;R=B.R;O=B.O
bars=m.load_csv(W+'/nq15_1h.csv'); lower=m.Lower(m.load_csv(W+'/nq15_5m_win.csv'))
ctx=m.prepare(bars); R.CFG["feat"]=R.build_daily(bars); O.SMA.update(O.sma_feat(bars)); B.build_chan(bars)
X={'XA':("tr",300.,200.,50.),'XB':("tr",500.,300.,100.),'XC':("ch",10),'XD':("ch",20)}
cfg={'G1':{}}
for S in ('S1','S2'):
    for xn,x in X.items():
        for sc in ('all','al200'): cfg[f'{S}_{xn}_{sc}']={'S':S,'X':x,'scope':sc}
out={};t0=time.time()
for k,c in cfg.items():
    out[k]=B.run(bars,lower,ctx,**c); print(k,len(out[k]),round(time.time()-t0),flush=True)
    pickle.dump(out,open(W+'/opt5.pkl','wb'))
