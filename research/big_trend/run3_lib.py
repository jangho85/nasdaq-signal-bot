import os, sys; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
B = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(B, 'hold_longer'), os.path.join(B, 'loss_reduction'), os.path.join(B, 'regime_router')]
import sys
import run_lib as L
from datetime import timedelta
m=L.m; R=L.R; O=L.O
Z={"T":None,"X":None,"wide":False}
_j=m.judge; _re=m.run_exit; _rb=L._rb
def judge(bars,ctx,i):
    out=_j(bars,ctx,i)
    Z["wide"]=False
    p=L.Q["pick"]
    if Z["T"] and p:
        side=out[p]; s=m.sess_of(bars[i]["dt"]+timedelta(hours=1))
        v=O.SMA.get(s); f=R.CFG["feat"].get(s)
        if v:
            c,ma=v[200 if Z["T"]=="T2" else 50]
            al=(c>ma) if side=="LONG" else (c<ma)
            if Z["T"]=="T3": al = al and f is not None and f["adx"] is not None and f["adx"]>=25
            Z["wide"]=al
    return out
def run_exit(bars,i0,side,entry,sl,fbp,pre=None,**kw):
    if Z["wide"]:
        m.BITGAK["exit"]=Z["X"]; r=_rb(bars,i0,side,entry,sl,pre=pre); m.BITGAK["exit"]=(150.,70.,50.); return r
    return _re(bars,i0,side,entry,sl,fbp,pre=pre,**kw)
def run_exit_bitgak(bars,i0,side,entry,sl,pre=None):
    if Z["wide"]:
        m.BITGAK["exit"]=Z["X"]; r=_rb(bars,i0,side,entry,sl,pre=pre); m.BITGAK["exit"]=(150.,70.,50.); return r
    return _rb(bars,i0,side,entry,sl,pre=pre)
m.judge=judge; m.run_exit=run_exit; m.run_exit_bitgak=run_exit_bitgak
def run(bars,lower,ctx,T=None,X=None):
    Z.update(T=T,X=X)
    return L.run(bars,lower,ctx,g1=(200.,100.,50.))
