import os, sys; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
B_ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(B_, 'hold_longer'), os.path.join(B_, 'loss_reduction'), os.path.join(B_, 'regime_router')]
import sys,pickle,time
import numpy as np
import run_lib as L
import sigs as G
m=L.m;R=L.R;O=L.O
FIN={'돈치안20':G.donchian(20),'슈퍼트렌드10_3':G.supertrend(10,3),'MACD19_39_9':G.macd(19,39,9),'볼린저돌파2':G.boll(2,'brk'),
     '피벗R1S1':G.pivot(1),'ATR수축돌파1.0':G.squeeze(1.0),'거래량급증3':G.volspike(3)}
EXTRA={"sig":{}}
_j=m.judge
def judge(bars,ctx,i):
    out=_j(bars,ctx,i)
    for nm,arr in EXTRA["sig"].items():
        v=int(arr[i])
        if v: out[nm]="LONG" if v==1 else "SHORT"
    # run_lib 의 pick 다시 계산(새 규칙 포함)
    L.Q["pick"]=next((r for r in m.RULE_ORDER if r in R.CFG["rules"] and r in out),None)
    return out
m.judge=judge
bars=m.load_csv(W+'/nq15_1h.csv'); lower=m.Lower(m.load_csv(W+'/nq15_5m_win.csv'))
assert len(bars)==len(G.C)
ctx=m.prepare(bars); R.CFG["feat"]=R.build_daily(bars); O.SMA.update(O.sma_feat(bars))
base_order=tuple(m.RULE_ORDER); base_pk=O.PK
def run_with(names):
    EXTRA["sig"]={n:FIN[n] for n in names}
    m.RULE_ORDER=base_order+tuple(names); O.PK=base_pk+tuple(names)
    L.TREND.clear(); L.TREND.update({"larry","prevday_break","donchian_55",*names})
    return L.run(bars,lower,ctx,g1=(200.,100.,50.))
out={};t0=time.time()
out['G1']=run_with([]); print('G1',len(out['G1']),round(time.time()-t0),flush=True)
for n in FIN:
    out[n]=run_with([n]); print(n,len(out[n]),round(time.time()-t0),flush=True)
    pickle.dump(out,open(W+'/addon.pkl','wb'))
out['전부']=run_with(list(FIN)); print('전부',len(out['전부']),flush=True)
pickle.dump(out,open(W+'/addon.pkl','wb'))
