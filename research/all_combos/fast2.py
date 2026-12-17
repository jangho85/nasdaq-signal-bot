"""fast.py와 같은 결과를 내는 빠른 판: 신호가 있는 창구 봉만 돈다. X1 추적값(시작·간격·본절) 바꿀 수 있음."""
import os, sys; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
B_ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(B_, 'technique_grid'), os.path.join(B_, 'technique_scan'), os.path.join(B_, 'hold_longer'), os.path.join(B_, 'loss_reduction'), os.path.join(B_, 'regime_router')]

import numpy as np, pandas as pd
import fast as F
N,HR,T,O,H,L,C,ATR=F.N,F.HR,F.T,F.O,F.H,F.L,F.C,F.ATR
h5,l5,c5=F.h5,F.l5,F.c5
TS=T.values
CLOSE_AT=TS+np.timedelta64(1,'h')
SKEY=((T+pd.Timedelta(hours=1)-pd.Timedelta(hours=8)).dt.normalize()).values
WIN=np.isin(HR,(22,23))
MOVE=np.isin(HR,(23,0))
SLP=np.minimum(90.0,np.maximum(30.0,np.round(ATR*1.1)))
# 22시 봉: 23:30 진입가·직전 5분봉 구간 미리 계산
PX22={}; 
for i in np.nonzero(HR==22)[0]:
    if i<70 or i>=N-2: continue
    ca=pd.Timestamp(CLOSE_AT[i]); px=F.px_at(ca+pd.Timedelta(minutes=30))
    if px is None or abs(px-C[i])>max(15.0,0.3*ATR[i]): PX22[i]=None; continue
    a,b=F.five_between(ca+pd.Timedelta(minutes=30),ca+pd.Timedelta(hours=1)); PX22[i]=(round(px*4)/4,a,b)
YR=pd.DatetimeIndex(CLOSE_AT).year.values
def run(sig,ex=('X1',200.,100.,50.)):
    """반환: (진입봉 index 배열, pnl_pt 배열, side 배열)"""
    cand=np.nonzero(WIN&(sig!=0))[0]; cand=cand[(cand>=70)&(cand<N-2)]
    outi=[];outp=[];outs=[]; nxt=0; used=set()
    mode=ex[0]
    for i in cand:
        if i<nxt: continue
        s=SKEY[i]
        if s in used: continue
        sd=int(sig[i]); slp=SLP[i]
        if HR[i]==22:
            v=PX22.get(i)
            if v is None: continue
            en,a,b=v; i0=i+2
        else: en=round(C[i]*4)/4; a=b=0; i0=i+1
        j,pn=_exit(sd,en,en-sd*slp,i0,a,b,ex)
        outi.append(i); outp.append(pn); outs.append(sd); used.add(s); nxt=max(j,i+1)
    return np.array(outi,int),np.array(outp),np.array(outs,int)
def _exit(sd,en,sl,i0,a,b,ex):
    mode=ex[0]; pk=en; be=False
    if mode=='X1': ts,gap,bet=ex[1],ex[2],ex[3]
    for k in range(a,b):
        hi,lo=h5[k],l5[k]; op=c5[k-1] if k>0 else c5[k]
        if sd==1 and lo<=sl: return i0-1,min(op,sl)-en
        if sd==-1 and hi>=sl: return i0-1,en-max(op,sl)
        pk=max(pk,hi) if sd==1 else min(pk,lo); g=(pk-en)*sd
        if mode=='X2':
            if g>=90: sl=max(sl,pk-40) if sd==1 else min(sl,pk+40); be=True
            elif g>=35 and not be: sl=max(sl,en+5) if sd==1 else min(sl,en-5); be=True
    for i in range(i0,N):
        hi,lo,op=H[i],L[i],O[i]
        if sd==1 and lo<=sl: return i,min(op,sl)-en
        if sd==-1 and hi>=sl: return i,en-max(op,sl)
        pk=max(pk,hi) if sd==1 else min(pk,lo); g=(pk-en)*sd
        if mode=='X1':
            if MOVE[i]:
                ns=None
                if g>=ts: ns=pk-sd*gap
                elif g>=bet: ns=en+sd*5
                if ns is not None: sl=max(sl,ns) if sd==1 else min(sl,ns)
        else:
            if g>=90: sl=max(sl,pk-40) if sd==1 else min(sl,pk+40); be=True
            elif g>=35 and not be: sl=max(sl,en+5) if sd==1 else min(sl,en-5); be=True
            if HR[i]==0 and i-i0<=2 and not be: return i,(C[i]-en)*sd
    return N-1,(C[-1]-en)*sd
