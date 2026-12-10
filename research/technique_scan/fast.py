import os, sys; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
B_ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(B_, 'hold_longer'), os.path.join(B_, 'loss_reduction'), os.path.join(B_, 'regime_router')]
"""빠른 단독 시험 엔진: 1H 신호 배열 → 창구 진입 → X1(G1식)/X2(TR90/40·C안) 청산."""
import numpy as np, pandas as pd, bisect
h=pd.read_csv(W+'/nq15_1h.csv',parse_dates=['time']).reset_index(drop=True)
f5=pd.read_csv(W+'/nq15_5m_win.csv',parse_dates=['time'])
O,H,L,C,V=(h[c].values for c in ('open','high','low','close','volume'))
T=h.time; HR=T.dt.hour.values; N=len(h)
SESS=((T-pd.Timedelta(hours=8)).dt.normalize()).values
YR=(T+pd.Timedelta(hours=1)).dt.year.values
pc=np.r_[C[0],C[:-1]]; TR=np.maximum(H-L,np.maximum(abs(H-pc),abs(L-pc)))
ATR=pd.Series(TR).rolling(14,min_periods=1).mean().values
t5=f5.time.values; c5=f5.close.values; h5=f5.high.values; l5=f5.low.values
def px_at(t):  # t 직전에 끝난 5분봉 종가
    k=np.searchsorted(t5,np.datetime64(t-pd.Timedelta(minutes=5)),side='right')-1
    if k<0: return None
    if (t-pd.Timestamp(t5[k])-pd.Timedelta(minutes=5))>pd.Timedelta(minutes=10): return None
    return c5[k]
def five_between(a,b):
    i=np.searchsorted(t5,np.datetime64(a)); j=np.searchsorted(t5,np.datetime64(b)); return i,j
def run(sig,exit_mode="X1"):
    """sig: np.int8 배열(1 롱, -1 숏, 0 없음). 반환: [(entry_time, pnl_pt)]"""
    out=[]; i=70; used=set()
    while i<N-2:
        if HR[i] in (22,23) and sig[i]!=0:
            close_at=T.iloc[i]+pd.Timedelta(hours=1); s=SESS[i+1] if HR[i]==23 else SESS[i]
            s=(close_at-pd.Timedelta(hours=8)).normalize()
            if s in used: i+=1; continue
            sd=int(sig[i]); atr=ATR[i]; slp=min(90.0,max(30.0,float(round(atr*1.1))))
            if HR[i]==22:
                px=px_at(close_at+pd.Timedelta(minutes=30))
                if px is None or abs(px-C[i])>max(15.0,0.3*atr): i+=1; continue
                en=round(px*4)/4; a,b=five_between(close_at+pd.Timedelta(minutes=30),close_at+pd.Timedelta(hours=1)); pre=(a,b); i0=i+2
            else:
                en=round(C[i]*4)/4; pre=None; i0=i+1
            j,pn=exit_(sd,en,en-sd*slp,i0,pre,exit_mode)
            out.append((close_at,pn,sd)); used.add(s); i=max(j,i+1); continue
        i+=1
    return out
def exit_(sd,en,sl,i0,pre,mode):
    pk=en; be=False
    def step(hi,lo,op,move,hour):
        nonlocal sl,pk,be
        if sd==1 and lo<=sl: return min(op,sl)-en
        if sd==-1 and hi>=sl: return en-max(op,sl)
        pk=max(pk,hi) if sd==1 else min(pk,lo); g=(pk-en)*sd
        if mode=="X1":
            if move:
                ns=None
                if g>=200: ns=pk-sd*100
                elif g>=50: ns=en+sd*5
                if ns is not None: sl=max(sl,ns) if sd==1 else min(sl,ns)
        else:
            if g>=90: sl=max(sl,pk-40) if sd==1 else min(sl,pk+40); be=True
            elif g>=35 and not be: sl=max(sl,en+5) if sd==1 else min(sl,en-5); be=True
        return None
    if pre:
        for k in range(pre[0],pre[1]):
            r=step(h5[k],l5[k],c5[k-1] if k>0 else c5[k],mode=="X2",23)
            if r is not None: return i0-1,r
    t0=i0
    for i in range(i0,N):
        r=step(H[i],L[i],O[i],HR[i] in (23,0),HR[i])
        if r is not None: return i,r
        if mode=="X2" and HR[i]==0 and i-t0<=2 and not be: return i,(C[i]-en)*sd
    return N-1,(C[-1]-en)*sd
PT=26800;FEE=6700
def stats(tr,a,b,slip=0):
    xs=[(p-slip)*PT-FEE for t,p,s in tr if a<=t.year<=b]; return sum(xs),len(xs)
