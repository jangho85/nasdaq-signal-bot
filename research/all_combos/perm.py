import os, sys; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
B_ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(B_, 'technique_grid'), os.path.join(B_, 'technique_scan'), os.path.join(B_, 'hold_longer'), os.path.join(B_, 'loss_reduction'), os.path.join(B_, 'regime_router')]
import sys,pickle
import numpy as np, pandas as pd
import all_lib as A, fast2 as F2
S=pickle.load(open(W+'/all/sel.pkl','rb')); top=S['top']; rd=S['rand']
rq=rd[rd.trk>=80]
print(rq.groupby(['side','x'])[['va0','va2']].mean().div(1e4).round(0))
part=int(sys.argv[1]); K=int(sys.argv[2])
t50=top[top.plateau].head(48)
W=np.nonzero(F2.WIN)[0]; out={}
for n,r in enumerate(t50.itertuples()):
    if n%K!=part: continue
    nm,c=A.ENTRIES[r.ei]; sig=A.compose(A.entry_sig(nm,c),r.f,r.v,r.t,r.s)
    # 같은 시간대(22/23시) 안에서 신호 위치만 섞고 방향 구성은 유지
    rng=np.random.default_rng(r.Index); res=[]
    for k in range(200):
        ps=np.zeros(A.N,np.int8)
        for hh in (22,23):
            w=W[A.HR[W]==hh]; v=sig[w]; ps[w]=rng.permutation(v)
        idx,pn,_=F2.run(ps,A.EXITS[r.x]); res.append(A.evaluate(idx,pn)[0])
    out[r.Index]=np.array(res)
pickle.dump(out,open(W+f'/all/perm_{part}.pkl','wb'))
