import os, sys; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
B_ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(B_, 'all_combos'), os.path.join(B_, 'technique_grid'), os.path.join(B_, 'technique_scan'), os.path.join(B_, 'hold_longer'), os.path.join(B_, 'loss_reduction'), os.path.join(B_, 'regime_router')]
import sys,pickle,time
src=open(os.path.join(B_, 'technique_scan', 'addon.py')).read().split("out={};t0=time.time()")[0]
exec(src)
import numpy as np, pandas as pd
ST=pickle.load(open(W+'/all/regime_states.pkl','rb'))
nm=sys.argv[1]
SESS=pd.DatetimeIndex(G.sess)
st=ST[nm].reindex(SESS,method='ffill').values   # 1H 봉별 세션 상태
_j2=m.judge
def judge2(bars,ctx,i):
    out=_j2(bars,ctx,i)
    if st[i]==-1:
        for k in [k for k,v in out.items() if v=="LONG"]: del out[k]
        L.Q["pick"]=next((r for r in m.RULE_ORDER if r in R.CFG["rules"] and r in out),None)
    return out
m.judge=judge2
EXTRA["sig"]={}; m.RULE_ORDER=base_order; O.PK=base_pk
L.TREND.clear(); L.TREND.update({"larry","prevday_break","donchian_55"})
tr=L.run(bars,lower,ctx,g1=(200.,100.,50.)); print(nm,len(tr))
pickle.dump(tr,open(W+'/all/reg5_'+nm.replace('/','_')+'.pkl','wb'))
