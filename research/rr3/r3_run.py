import os, sys; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
B = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(B, 'hold_longer'), os.path.join(B, 'loss_reduction'), os.path.join(B, 'regime_router')]
import sys,pickle,time
import r3_lib as Z
m=Z.m;R=Z.R;O=Z.O
bars=m.load_csv(W+'/nq15_1h.csv'); lower=m.Lower(m.load_csv(W+'/nq15_5m_win.csv'))
ctx=m.prepare(bars); R.CFG["feat"]=R.build_daily(bars); O.SMA.update(O.sma_feat(bars))
out={};t0=time.time()
for k,mode in (('G1',None),('P1_3대1괄호',"P1"),('P2_G1+3R목표',"P2")):
    out[k]=Z.run(bars,lower,ctx,mode); print(k,len(out[k]),round(time.time()-t0),flush=True)
    pickle.dump(out,open(W+'/opt4.pkl','wb'))
