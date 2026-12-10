import os, sys; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
B = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(B, 'hold_longer'), os.path.join(B, 'loss_reduction'), os.path.join(B, 'regime_router')]
import sys
import run_lib as L
from datetime import timedelta
m=L.m; R=L.R; O=L.O; bot=m.bot
V={"S":"S1","X":None,"scope":"all","sl":None,"use":False,"chan":{}}
def sl_fn(atr):
    f=O.P.get("f",1.0)
    v=min(90.0,max(30.0,float(round(atr*1.1)))) if V["S"]=="S1" else min(60.0,max(20.0,float(round(atr*0.6))))
    V["sl"]=v; return v
m.sl_pts_of=sl_fn
def build_chan(bars):
    hl,order={},[]
    for b in bars:
        s=m.sess_of(b["dt"])
        if s not in hl: hl[s]=[b["high"],b["low"]]; order.append(s)
        else: hl[s][0]=max(hl[s][0],b["high"]); hl[s][1]=min(hl[s][1],b["low"])
    for k,s in enumerate(order):
        for n in (10,20):
            p=order[max(0,k-n):k]
            if p: V["chan"][(s,n)]=(max(hl[x][0] for x in p),min(hl[x][1] for x in p))
_j=m.judge
def judge(bars,ctx,i):
    out=_j(bars,ctx,i); p=L.Q["pick"]; V["use"]=False
    if V["X"] and p:
        if V["scope"]=="all": V["use"]=True
        else:
            v=O.SMA.get(m.sess_of(bars[i]["dt"]+timedelta(hours=1)))
            V["use"]=bool(v) and ((v[200][0]>v[200][1])==(out[p]=="LONG"))
    return out
def big_exit(bars,i0,side,entry,sl,pre):
    X=V["X"]; sg=1 if side=="LONG" else -1; st={"sl":sl,"peak":entry,"be":False}
    def hit(b):
        if sg==1 and b["low"]<=st["sl"]: return min(b["open"],st["sl"])-entry
        if sg==-1 and b["high"]>=st["sl"]: return entry-max(b["open"],st["sl"])
        st["peak"]=max(st["peak"],b["high"]) if sg==1 else min(st["peak"],b["low"]); return None
    for b in pre or []:
        r=hit(b)
        if r is not None: return i0-1,r
    for i in range(i0,len(bars)):
        b=bars[i]; r=hit(b)
        if r is not None: return i,r
        if b["dt"].hour not in (23,0): continue
        gain=(st["peak"]-entry)*sg
        if X[0]=="tr":
            ns=bot.bitgak_protect_sl(side,entry,st["peak"],X[1],X[2],X[3],5.0)
        else:
            ns=None
            if gain>=50: 
                ns=entry+sg*5
                c=V["chan"].get((m.sess_of(b["dt"]),X[1]))
                if c: ns=max(ns,c[1]) if sg==1 else min(ns,c[0])
        if ns is not None: st["sl"]=max(st["sl"],ns) if sg==1 else min(st["sl"],ns)
    return len(bars)-1,(bars[-1]["close"]-entry)*sg
_re=m.run_exit; _rb=m.run_exit_bitgak
def run_exit(bars,i0,side,entry,sl,fbp,pre=None,**kw):
    if V["use"]: return big_exit(bars,i0,side,entry,sl,pre)
    return _re(bars,i0,side,entry,sl,fbp,pre=pre,**kw)
def run_exit_bitgak(bars,i0,side,entry,sl,pre=None):
    if V["use"]: return big_exit(bars,i0,side,entry,sl,pre)
    return _rb(bars,i0,side,entry,sl,pre=pre)
m.judge=judge; m.run_exit=run_exit; m.run_exit_bitgak=run_exit_bitgak
def run(bars,lower,ctx,S="S1",X=None,scope="all"):
    V.update(S=S,X=X,scope=scope)
    return L.run(bars,lower,ctx,g1=(200.,100.,50.))
