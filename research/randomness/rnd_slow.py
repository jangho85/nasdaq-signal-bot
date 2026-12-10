import os, sys; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
B_ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(B_, 'all_combos'), os.path.join(B_, 'technique_grid'), os.path.join(B_, 'technique_scan'), os.path.join(B_, 'hold_longer'), os.path.join(B_, 'loss_reduction'), os.path.join(B_, 'regime_router')]
import sys,pickle
src=open(os.path.join(B_, 'technique_scan', 'addon.py')).read().split("out={};t0=time.time()")[0]
exec(src)
import numpy as np, pandas as pd, fast as F
from rnd_feat_lib import higuchi
X=pd.read_pickle(W+'/all/rnd_X.pkl'); q1=X.loc[X.y<=2019,'프랙탈차원_120'].quantile(1/3)
FD=np.full(len(G.C),np.nan); lp=np.log(F.C)
for i in np.nonzero(np.isin(F.HR,(22,23)))[0]:
    if i>=120: FD[i]=higuchi(lp[i-119:i+1])
_j2=m.judge
def judge2(bars,ctx,i):
    out=_j2(bars,ctx,i)
    if FD[i]<=q1 and out:
        out.clear(); L.Q["pick"]=None
    return out
m.judge=judge2
EXTRA["sig"]={}; m.RULE_ORDER=base_order; O.PK=base_pk
L.TREND.clear(); L.TREND.update({"larry","prevday_break","donchian_55"})
tr=L.run(bars,lower,ctx,g1=(200.,100.,50.)); print(len(tr),q1)
pickle.dump(tr,open(W+'/all/rnd_slow.pkl','wb'))
