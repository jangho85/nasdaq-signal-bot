import os, sys; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
B_ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(B_, 'all_combos'), os.path.join(B_, 'technique_grid'), os.path.join(B_, 'technique_scan'), os.path.join(B_, 'hold_longer'), os.path.join(B_, 'loss_reduction'), os.path.join(B_, 'regime_router')]
import math
import numpy as np
def hurst_rs(r):
    n=len(r); ss=[s for s in (8,16,32,64,128) if s<=n//2]; xs=[];ys=[]
    for s in ss:
        k=n//s; x=r[:k*s].reshape(k,s); y=np.cumsum(x-x.mean(1,keepdims=True),1)
        R=y.max(1)-y.min(1); S=x.std(1); ok=S>0
        if ok.any(): xs.append(math.log(s)); ys.append(math.log((R[ok]/S[ok]).mean()))
    return np.polyfit(xs,ys,1)[0]
def hurst_dfa(r):
    y=np.cumsum(r-r.mean()); n=len(y); ss=[s for s in (8,16,32,64,128) if s<=n//4]; xs=[];ys=[]
    for s in ss:
        k=n//s; seg=y[:k*s].reshape(k,s); t=np.arange(s)
        A=np.vstack([t,np.ones(s)]).T; coef=np.linalg.lstsq(A,seg.T,rcond=None)[0]; res=seg-(A@coef).T
        xs.append(math.log(s)); ys.append(math.log(np.sqrt((res**2).mean())))
    return np.polyfit(xs,ys,1)[0]
def sampen(r,m=2):
    x=(r-r.mean())/(r.std()+1e-12); tol=0.2
    def cnt(mm):
        e=np.lib.stride_tricks.sliding_window_view(x,mm)[:len(x)-m]
        d=np.abs(e[:,None,:]-e[None,:,:]).max(2); return ((d<=tol).sum()-len(e))/2
    B=cnt(m); A=cnt(m+1); return -math.log(A/B) if A>0 and B>0 else np.nan
def permen(r,o=3):
    e=np.lib.stride_tricks.sliding_window_view(r,o); p=np.argsort(e,1); code=p[:,0]*9+p[:,1]*3+p[:,2]
    _,c=np.unique(code,return_counts=True); q=c/c.sum(); return float(-(q*np.log(q)).sum()/math.log(6))
def vr(r,q=4):
    v1=r.var(); rq=np.convolve(r,np.ones(q),'valid'); return float(rq.var()/(q*v1)) if v1>0 else np.nan
def higuchi(p,kmax=8):
    N=len(p); lk=[];lnk=[]
    for k in range(1,kmax+1):
        Lm=[]
        for m in range(k):
            idx=np.arange(m,N,k)
            if len(idx)<2: continue
            Lm.append(np.abs(np.diff(p[idx])).sum()*(N-1)/((len(idx)-1)*k)/k)
        lk.append(math.log(np.mean(Lm))); lnk.append(math.log(1/k))
    return np.polyfit(lnk,lk,1)[0]
def ac1(r): return float(np.corrcoef(r[:-1],r[1:])[0,1])
