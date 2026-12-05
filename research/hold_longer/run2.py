import os, sys; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
B = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(B, 'loss_reduction'), os.path.join(B, 'regime_router')]
import sys,pickle,time
import run_lib as L
m=L.m;R=L.R;O=L.O
bars=m.load_csv(W + '/nq15_1h.csv'); lower=m.Lower(m.load_csv(W + '/nq15_5m_win.csv'))
ctx=m.prepare(bars); R.CFG["feat"]=R.build_daily(bars); O.SMA.update(O.sma_feat(bars))
cfg={'E':{}, 'G1_150_70_50':{'g1':(150.,70.,50.)}, 'G1_90_60_35':{'g1':(90.,60.,35.)}, 'G1_200_100_50':{'g1':(200.,100.,50.)},
     'G2_90_60':{'gap':60.}, 'G2_90_80':{'gap':80.}}
out={};t0=time.time()
for k,c in cfg.items():
    out[k]=L.run(bars,lower,ctx,**c); print(k,len(out[k]),round(time.time()-t0),flush=True)
    pickle.dump(out,open(W + '/opt2.pkl','wb'))
