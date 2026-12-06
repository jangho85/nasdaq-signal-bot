"""넓은 격자용 신호 함수 (sigs.py 확장)."""
import os, sys; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
B_ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(B_, 'technique_scan'), os.path.join(B_, 'hold_longer'), os.path.join(B_, 'loss_reduction'), os.path.join(B_, 'regime_router')]

import numpy as np, pandas as pd
import fast as F, sigs as G
H,L,C,O,V,N=F.H,F.L,F.C,F.O,F.V,F.N
S=pd.Series; first=G.first; cross=G.cross; ema=G.ema; sma=G.sma; atr_n=G.atr_n
PH,PL,PC=G.PH,G.PL,G.PC; d=G.d; sess=G.sess
def ma_cross(f,s): return cross(ema(C,f),ema(C,s))
def donchian(n): return G.donchian(n)
def supertrend_dir(n,m):
    a=atr_n(n); hl=(H+L)/2; up=hl-m*a; dn=hl+m*a; fu=up.copy(); fd=dn.copy(); dr=np.ones(N)
    for i in range(1,N):
        fu[i]=max(up[i],fu[i-1]) if C[i-1]>fu[i-1] else up[i]
        fd[i]=min(dn[i],fd[i-1]) if C[i-1]<fd[i-1] else dn[i]
        dr[i]=1 if C[i]>fd[i-1] else (-1 if C[i]<fu[i-1] else dr[i-1])
    return dr,fu,fd
def supertrend(n,m):
    dr,_,_=supertrend_dir(n,m); pdr=np.r_[dr[0],dr[:-1]]
    return np.where((dr==1)&(pdr==-1),1,np.where((dr==-1)&(pdr==1),-1,0)).astype(np.int8)
def adx_di(n):
    up=H-np.r_[H[0],H[:-1]]; dn=np.r_[L[0],L[:-1]]-L
    pdm=np.where((up>dn)&(up>0),up,0); ndm=np.where((dn>up)&(dn>0),dn,0)
    a=atr_n(n); pdi=100*S(pdm).ewm(alpha=1/n,adjust=False).mean().values/a; ndi=100*S(ndm).ewm(alpha=1/n,adjust=False).mean().values/a
    dx=100*abs(pdi-ndi)/np.maximum(pdi+ndi,1e-9); adx=S(dx).ewm(alpha=1/n,adjust=False).mean().values
    return pdi,ndi,adx
def adx_sig(n,a):
    p,q,x=adx_di(n); c=cross(p,q); return np.where(x>=a,c,0).astype(np.int8)
def ichimoku(sc,tk):
    a,b,c=max(2,round(9*sc)),max(3,round(26*sc)),max(4,round(52*sc))
    t=(S(H).rolling(a).max()+S(L).rolling(a).min()).values/2; k=(S(H).rolling(b).max()+S(L).rolling(b).min()).values/2
    sa=S((t+k)/2).shift(b).values; sb=S((S(H).rolling(c).max()+S(L).rolling(c).min()).values/2).shift(b).values
    top=np.fmax(sa,sb); bot=np.fmin(sa,sb); lc=(C>top); s_=(C<bot)
    if tk: lc=lc&(t>k); s_=s_&(t<k)
    return first(lc,s_)
def psar_line(af0,afm):
    sar=L[0]; ep=H[0]; af=af0; out=np.zeros(N,np.int8); up=True; line=np.zeros(N); dr=np.ones(N)
    for i in range(1,N):
        sar=sar+af*(ep-sar)
        if up:
            sar=min(sar,L[i-1],L[i-2] if i>1 else L[i-1])
            if L[i]<sar: up=False; sar=ep; ep=L[i]; af=af0; out[i]=-1
            elif H[i]>ep: ep=H[i]; af=min(af+af0,afm)
        else:
            sar=max(sar,H[i-1],H[i-2] if i>1 else H[i-1])
            if H[i]>sar: up=True; sar=ep; ep=H[i]; af=af0; out[i]=1
            elif L[i]<ep: ep=L[i]; af=min(af+af0,afm)
        line[i]=sar; dr[i]=1 if up else -1
    return out,line,dr
def psar(af0,afm): return psar_line(af0,afm)[0]
def rsi(n): return G.rsi(n)
def rsi_rev(n,lo,hi): return G.rsi_rev(n,lo,hi)
def rsi_brk(n,hi,lo):
    r=rsi(n); pr=np.r_[r[0],r[:-1]]
    return np.where((pr<hi)&(r>=hi),1,np.where((pr>lo)&(r<=lo),-1,0)).astype(np.int8)
def macd(f,s,g=9): return G.macd(f,s,g)
def stoch(k,lo,hi):
    ll=S(L).rolling(k).min().values; hh=S(H).rolling(k).max().values
    kk=100*(C-ll)/np.maximum(hh-ll,1e-9); kk=S(kk).rolling(3).mean().values; dd=S(kk).rolling(3).mean().values; x=cross(kk,dd)
    return np.where((x==1)&(kk<lo),1,np.where((x==-1)&(kk>hi),-1,0)).astype(np.int8)
def boll(n,s,mode='돌파'):
    m=sma(C,n); sd=S(C).rolling(n).std().values; u=m+s*sd; lw=m-s*sd
    pc=np.r_[C[0],C[:-1]]; pu=np.r_[u[0],u[:-1]]; pl=np.r_[lw[0],lw[:-1]]
    if mode=='돌파': return np.where((C>u)&(pc<=pu),1,np.where((C<lw)&(pc>=pl),-1,0)).astype(np.int8)
    return np.where((pc<pl)&(C>=lw),1,np.where((pc>pu)&(C<=u),-1,0)).astype(np.int8)
def keltner(n,c):
    m=ema(C,n); a=atr_n(n); return first(C>m+c*a,C<m-c*a)
E20=ema(C,20); E60=ema(C,60)
def fib(r,flt):
    rng=PH-PL; ll=PH-r*rng; ls=PL+r*rng
    lc=(L<=ll)&(C>ll)&(C>O); sc=(H>=ls)&(C<ls)&(C<O)
    if flt: lc=lc&(E20>E60); sc=sc&(E20<E60)
    return np.where(lc,1,np.where(sc,-1,0)).astype(np.int8)
_A14=atr_n(14); _A100=atr_n(100)
def pivot(lv,buf):
    P=(PH+PL+PC)/3; rg=PH-PL
    if lv==0: r=s=P
    elif lv==1: r=2*P-PL; s=2*P-PH
    elif lv==2: r=P+rg; s=P-rg
    else: r=PH+2*(P-PL); s=PL-2*(PH-P)
    b=buf*_A14; return first(C>r+b,C<s-b)
def nr(n):
    rng=(d.h-d.l); nrf=(rng<=rng.rolling(n).min()).shift(1).reindex(sess).values.astype(bool)
    return np.where(nrf,first(C>PH,C<PL),0).astype(np.int8)
def squeeze(q,dn):
    sig=donchian(dn); return np.where((_A14/_A100)<q,sig,0).astype(np.int8)
def volspike(v,lb):
    va=S(V).rolling(lb).mean().shift(1).values
    return np.where((V>v*va)&(C>O),1,np.where((V>v*va)&(C<O),-1,0)).astype(np.int8)

# 격자: (이름, 함수, 축1 값, 축2 값 또는 None, 유효조건)
GRID=[
 ('추세','이평교차',ma_cross,(5,10,20,30,50),(30,60,100,150,200),lambda a,b:a<b),
 ('추세','돈치안',donchian,(10,15,20,30,40,55,80,100,150,200),None,None),
 ('추세','슈퍼트렌드',supertrend,(7,10,14,20,30),(1.5,2,2.5,3,3.5,4,5),None),
 ('추세','ADX_DI',adx_sig,(7,14,21,28),(15,20,25,30,35),None),
 ('추세','일목',ichimoku,(0.5,1,1.5,2,3),(False,True),None),
 ('추세','파라볼릭',psar,(0.005,0.01,0.02,0.03,0.04),(0.1,0.2,0.3),None),
 ('모멘텀','RSI되돌림',lambda n,b:rsi_rev(n,b,100-b),(2,3,5,7,14,21),(10,20,30),None),
 ('모멘텀','RSI돌파',lambda n,b:rsi_brk(n,b,100-b),(7,14,21,28),(55,60,65,70),None),
 ('모멘텀','MACD',macd,(5,8,12,16,19,24),(21,26,35,39,50,60),lambda a,b:a<b),
 ('모멘텀','스토캐스틱',lambda k,b:stoch(k,b,100-b),(5,9,14,21,30),(10,20,30),None),
 ('모멘텀','켈트너',keltner,(10,20,30,40,50),(1,1.5,2,2.5,3),None),
 ('모멘텀','피보나치',fib,(0.236,0.382,0.5,0.618,0.786),(False,True),None),
 ('구조','피벗',pivot,(0,1,2,3),(0,0.1,0.25),None),
 ('구조','NR',nr,(3,4,5,6,7,8,10,14),None,None),
 ('구조','ATR수축돌파',squeeze,(0.5,0.6,0.7,0.8,0.9,1.0,1.2),(10,20,40),None),
 ('구조','거래량급증',volspike,(1.3,1.5,2,2.5,3,4),(10,20,50),None),
]
def cells(g):
    fam,nm,fn,a1,a2,ok=g
    if a2 is None: return [(x,) for x in a1]
    return [(x,y) for x in a1 for y in a2 if ok is None or ok(x,y)]
if __name__=='__main__':
    print(sum(len(cells(g)) for g in GRID))
