import os, sys; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
B_ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(B_, 'hold_longer'), os.path.join(B_, 'loss_reduction'), os.path.join(B_, 'regime_router')]
import sys,pickle
import run_lib as L
from datetime import timedelta
m=L.m;R=L.R;O=L.O
CAP=[]
_re=m.run_exit; _rb=m.run_exit_bitgak
def cap(f):
    def g(bars,i0,side,entry,sl,*a,**kw):
        j,p=f(bars,i0,side,entry,sl,*a,**kw); CAP.append(dict(i0=i0,pre=kw.get('pre') if 'pre' in kw else (a[1] if len(a)>1 else None),side=side,entry=entry,sl=sl,j=j,pnl=p)); return j,p
    return g
m.run_exit=cap(_re); m.run_exit_bitgak=cap(_rb)
bars=m.load_csv(W+'/nq15_1h.csv'); lower=m.Lower(m.load_csv(W+'/nq15_5m_win.csv'))
ctx=m.prepare(bars); R.CFG["feat"]=R.build_daily(bars); O.SMA.update(O.sma_feat(bars))
tr=L.run(bars,lower,ctx,g1=(200.,100.,50.))
print(len(tr),len(CAP))
pickle.dump({'tr':tr,'cap':CAP},open(W+'/split_cap.pkl','wb'))
