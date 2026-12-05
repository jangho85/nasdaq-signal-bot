import os, sys; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
B_ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(B_, 'big_trend2'), os.path.join(B_, 'hold_longer'), os.path.join(B_, 'loss_reduction'), os.path.join(B_, 'regime_router')]
import sys
import bt_lib as B
m=B.m; bot=m.bot; V=B.V
V["M"]=None
def big_exit(bars,i0,side,entry,sl,pre):
    X=V["X"]; M=V["M"] or ("none",); sg=1 if side=="LONG" else -1
    R0=abs(entry-sl)
    if M[0]=="struct":
        si=i0-2 if pre else i0-1
        ext=min(b["low"] for b in bars[si-M[1]+1:si+1]) if sg==1 else max(b["high"] for b in bars[si-M[1]+1:si+1])
        d=(entry-ext+2) if sg==1 else (ext-entry+2)
        d=max(15.0,min(R0,d)); sl=entry-sg*d
    hard=entry-sg*2*R0 if M[0]=="close" else None
    st={"sl":sl,"peak":entry}; n1h=[0]
    def hit(b):
        if M[0]=="close":
            if (sg==1 and b["low"]<=hard) or (sg==-1 and b["high"]>=hard):
                return (min(b["open"],hard)-entry) if sg==1 else (entry-max(b["open"],hard))
            st["peak"]=max(st["peak"],b["high"]) if sg==1 else min(st["peak"],b["low"])
            if (sg==1 and b["close"]<=st["sl"]) or (sg==-1 and b["close"]>=st["sl"]): return (b["close"]-entry)*sg
            return None
        if sg==1 and b["low"]<=st["sl"]: return min(b["open"],st["sl"])-entry
        if sg==-1 and b["high"]>=st["sl"]: return entry-max(b["open"],st["sl"])
        st["peak"]=max(st["peak"],b["high"]) if sg==1 else min(st["peak"],b["low"]); return None
    for b in pre or []:
        r=hit(b)
        if r is not None: return i0-1,r
    for i in range(i0,len(bars)):
        b=bars[i]; r=hit(b)
        if r is not None: return i,r
        n1h[0]+=1; gain=(st["peak"]-entry)*sg
        if M[0]=="time" and n1h[0]==M[1] and gain<0.5*R0: return i,(b["close"]-entry)*sg
        if b["dt"].hour not in (23,0): continue
        ns=None
        be_trig=M[1]*R0 if M[0]=="be" else 50
        if gain>=be_trig:
            ns=entry+sg*5
            if X[0]=="ch":
                c=V["chan"].get((m.sess_of(b["dt"]),X[1]))
                if c and gain>=50: ns=max(ns,c[1]) if sg==1 else min(ns,c[0])
        if ns is not None: st["sl"]=max(st["sl"],ns) if sg==1 else min(st["sl"],ns)
    return len(bars)-1,(bars[-1]["close"]-entry)*sg
B.big_exit=big_exit
def run(bars,lower,ctx,M=None):
    V["M"]=M
    return B.run(bars,lower,ctx,S="S1",X=("ch",20),scope="al200")
