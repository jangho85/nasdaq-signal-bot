import os, sys; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
B_ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(B_, 'technique_scan'), os.path.join(B_, 'hold_longer'), os.path.join(B_, 'loss_reduction'), os.path.join(B_, 'regime_router')]
import sys,pickle,time
import fast as F, sigs2 as G2
from datetime import timedelta
part=int(sys.argv[1]); K=int(sys.argv[2])
END=F.T.iloc[-1]; res={}; t0=time.time()
jobs=[(g,c) for g in G2.GRID for c in G2.cells(g)]
for idx,(g,c) in enumerate(jobs):
    if idx%K!=part: continue
    sig=g[2](*c)
    for ex in ('X1','X2'):
        tr=F.run(sig,ex)
        res[(g[1],c,ex)]=dict(n=len(tr),tr1=F.stats(tr,2010,2019,1)[0],te0=F.stats(tr,2020,2026,0)[0],te2=F.stats(tr,2020,2026,2)[0],
            a152=F.stats(tr,2010,2026,2)[0],y1=sum(p*F.PT-F.FEE for t,p,s in tr if t>=END-timedelta(days=365)))
    print(g[1],c,round(time.time()-t0),flush=True)
pickle.dump(res,open(W+f'/grid/g{part}.pkl','wb'))
