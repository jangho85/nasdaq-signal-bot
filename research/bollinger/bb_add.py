import os, sys; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
B_ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(B_, 'technique_scan'), os.path.join(B_, 'hold_longer'), os.path.join(B_, 'loss_reduction'), os.path.join(B_, 'regime_router')]
import sys,pickle,time
src=open(os.path.join(B_, 'technique_scan', 'addon.py')).read().split("out={};t0=time.time()")[0]
exec(src)
from bbsig import boll
picks=pickle.load(open(W + '/bb_picks.pkl','rb'))
def run2(name,arr,trend):
    FIN[name]=arr; EXTRA["sig"]={name:arr}
    m.RULE_ORDER=base_order+(name,); O.PK=base_pk+(name,)
    L.TREND.clear(); L.TREND.update({"larry","prevday_break","donchian_55"}|({name} if trend else set()))
    return L.run(bars,lower,ctx,g1=(200.,100.,50.))
out={}; t0=time.time()
for mode,best,nb,ex in picks:
    for k in [best]+nb:
        nm=f"{mode}{k[0]}_{k[1]}_{ex}"+("(학습최고)" if k==best else "")
        out[nm]=run2(nm,boll(k[0],k[1],mode),ex=='X1'); print(nm,len(out[nm]),round(time.time()-t0),flush=True)
        pickle.dump(out,open(W + '/bb_add.pkl','wb'))
