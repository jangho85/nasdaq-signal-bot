import os, sys; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
B_ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(B_, 'all_combos'), os.path.join(B_, 'technique_grid'), os.path.join(B_, 'technique_scan'), os.path.join(B_, 'hold_longer'), os.path.join(B_, 'loss_reduction'), os.path.join(B_, 'regime_router')]
import sys,pickle,time
src=open(os.path.join(B_, 'technique_scan', 'addon.py')).read().split("out={};t0=time.time()")[0]
exec(src)
import numpy as np, all_lib as A, sigs2 as G2
LA=A.compose(G2.volspike(2.5,50),'MACD선부호','전부','둘다','롱만')
_rx=m.run_exit
def rx(*a,**k):
    if L.Q["pick"]=="L-A":
        old=L.Q["g1"]; L.Q["g1"]=(400.,200.,50.)
        try: return _rx(*a,**k)
        finally: L.Q["g1"]=old
    return _rx(*a,**k)
m.run_exit=rx
FIN['L-A']=LA; EXTRA["sig"]={'L-A':LA}
m.RULE_ORDER=base_order+('L-A',); O.PK=base_pk+('L-A',)
L.TREND.clear(); L.TREND.update({"larry","prevday_break","donchian_55","L-A"})
t0=time.time(); tr=L.run(bars,lower,ctx,g1=(200.,100.,50.)); print(len(tr),round(time.time()-t0))
pickle.dump(tr,open(W+'/all/g1la.pkl','wb'))
