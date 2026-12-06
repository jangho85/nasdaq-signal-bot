import os, sys; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
B_ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(B_, 'hold_longer'), os.path.join(B_, 'loss_reduction'), os.path.join(B_, 'regime_router')]
import numpy as np, pandas as pd
import fast as F
H,L,C,O,V,ATR,N=F.H,F.L,F.C,F.O,F.V,F.ATR,F.N
S=pd.Series
def first(cond_long,cond_short):
    cl=np.asarray(cond_long,bool); cs=np.asarray(cond_short,bool)
    pl=np.r_[False,cl[:-1]]; ps=np.r_[False,cs[:-1]]
    return np.where(cl&~pl,1,np.where(cs&~ps,-1,0)).astype(np.int8)
def cross(a,b):
    a=np.asarray(a); b=np.asarray(b); pa=np.r_[a[0],a[:-1]]; pb=np.r_[b[0],b[:-1]]
    return np.where((a>b)&(pa<=pb),1,np.where((a<b)&(pa>=pb),-1,0)).astype(np.int8)
ema=lambda x,n:S(x).ewm(span=n,adjust=False).mean().values
sma=lambda x,n:S(x).rolling(n).mean().values
def atr_n(n): return S(np.maximum(H-L,np.maximum(abs(H-np.r_[C[0],C[:-1]]),abs(L-np.r_[C[0],C[:-1]])))).ewm(alpha=1/n,adjust=False).mean().values
# 세션 일봉(직전 완료 세션) 값 → 1H에 매핑
sess=F.SESS
d=pd.DataFrame({'s':sess,'h':H,'l':L,'c':C}).groupby('s').agg(h=('h','max'),l=('l','min'),c=('c','last'))
prev=d.shift(1)
PH=prev.h.reindex(sess).values; PL=prev.l.reindex(sess).values; PC=prev.c.reindex(sess).values
def ma_cross(f,s): return cross(ema(C,f),ema(C,s))
def donchian(n):
    hh=S(H).rolling(n).max().shift(1).values; ll=S(L).rolling(n).min().shift(1).values; pcl=np.r_[C[0],C[:-1]]
    return np.where((C>hh)&(pcl<=hh),1,np.where((C<ll)&(pcl>=ll),-1,0)).astype(np.int8)
def supertrend(n,m):
    a=atr_n(n); hl=(H+L)/2; up=hl-m*a; dn=hl+m*a; fu=up.copy(); fd=dn.copy(); dr=np.ones(N)
    for i in range(1,N):
        fu[i]=max(up[i],fu[i-1]) if C[i-1]>fu[i-1] else up[i]
        fd[i]=min(dn[i],fd[i-1]) if C[i-1]<fd[i-1] else dn[i]
        dr[i]=1 if C[i]>fd[i-1] else (-1 if C[i]<fu[i-1] else dr[i-1])
    pdr=np.r_[dr[0],dr[:-1]]
    return np.where((dr==1)&(pdr==-1),1,np.where((dr==-1)&(pdr==1),-1,0)).astype(np.int8)
def adx_di(n=14):
    up=H-np.r_[H[0],H[:-1]]; dn=np.r_[L[0],L[:-1]]-L
    pdm=np.where((up>dn)&(up>0),up,0); ndm=np.where((dn>up)&(dn>0),dn,0)
    a=atr_n(n); pdi=100*S(pdm).ewm(alpha=1/n,adjust=False).mean().values/a; ndi=100*S(ndm).ewm(alpha=1/n,adjust=False).mean().values/a
    dx=100*abs(pdi-ndi)/np.maximum(pdi+ndi,1e-9); adx=S(dx).ewm(alpha=1/n,adjust=False).mean().values
    return pdi,ndi,adx
_P,_Nd,_A=adx_di()
def adx_sig(a):
    x=cross(_P,_Nd); return np.where(_A>=a,x,0).astype(np.int8)
def ichimoku(tk):
    t=(S(H).rolling(9).max()+S(L).rolling(9).min()).values/2; k=(S(H).rolling(26).max()+S(L).rolling(26).min()).values/2
    sa=S((t+k)/2).shift(26).values; sb=S((S(H).rolling(52).max()+S(L).rolling(52).min()).values/2).shift(26).values
    top=np.fmax(sa,sb); bot=np.fmin(sa,sb)
    lc=(C>top); sc=(C<bot)
    if tk: lc=lc&(t>k); sc=sc&(t<k)
    return first(lc,sc)
def psar(af0,afm):
    dr=np.ones(N); sar=L[0]; ep=H[0]; af=af0; out=np.zeros(N,np.int8); up=True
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
    return out
def rsi(n):
    ch=np.diff(C,prepend=C[0]); g=S(np.maximum(ch,0)).ewm(alpha=1/n,adjust=False).mean().values; l=S(np.maximum(-ch,0)).ewm(alpha=1/n,adjust=False).mean().values
    return 100-100/(1+g/np.maximum(l,1e-9))
def rsi_rev(n,lo,hi):
    r=rsi(n); pr=np.r_[r[0],r[:-1]]
    return np.where((pr<lo)&(r>=lo),1,np.where((pr>hi)&(r<=hi),-1,0)).astype(np.int8)
def macd(f,s,g):
    m=ema(C,f)-ema(C,s); return cross(m,ema(m,g))
def stoch(k):
    kk=100*(C-S(L).rolling(k).min().values)/np.maximum(S(H).rolling(k).max().values-S(L).rolling(k).min().values,1e-9)
    kk=S(kk).rolling(3).mean().values; dd=S(kk).rolling(3).mean().values; x=cross(kk,dd)
    return np.where((x==1)&(kk<20),1,np.where((x==-1)&(kk>80),-1,0)).astype(np.int8)
def boll(s,mode):
    m=sma(C,20); sd=S(C).rolling(20).std().values; u=m+s*sd; lw=m-s*sd; pc=np.r_[C[0],C[:-1]]; pu=np.r_[u[0],u[:-1]]; pl=np.r_[lw[0],lw[:-1]]
    if mode=='brk': return first(C>u,C<lw)
    return np.where((pc<pl)&(C>=lw),1,np.where((pc>pu)&(C<=u),-1,0)).astype(np.int8)
def keltner(c):
    m=ema(C,20); a=atr_n(20); return first(C>m+c*a,C<m-c*a)
E20=ema(C,20); E60=ema(C,60)
def fib(r):
    rng=PH-PL; lvl_l=PH-r*rng; lvl_s=PL+r*rng
    lc=(E20>E60)&(L<=lvl_l)&(C>lvl_l)&(C>O); sc=(E20<E60)&(H>=lvl_s)&(C<lvl_s)&(C<O)
    return np.where(lc,1,np.where(sc,-1,0)).astype(np.int8)
def pivot(lv):
    P=(PH+PL+PC)/3
    r=2*P-PL if lv==1 else P+(PH-PL); s=2*P-PH if lv==1 else P-(PH-PL)
    return first(C>r,C<s)
def nr(n):
    rng=(d.h-d.l); nrf=(rng<=rng.rolling(n).min()).shift(1).reindex(sess).values.astype(bool)
    return np.where(nrf,first(C>PH,C<PL),0).astype(np.int8)
_A14=atr_n(14); _A100=atr_n(100)
def squeeze(q):
    sig=donchian(20); return np.where((_A14/_A100)<q,sig,0).astype(np.int8)
def volspike(v):
    va=S(V).rolling(20).mean().shift(1).values
    return np.where((V>v*va)&(C>O),1,np.where((V>v*va)&(C<O),-1,0)).astype(np.int8)
GRID={
 '추세':[('이평교차',ma_cross,[(10,30),(20,60),(50,200)]),('돈치안',donchian,[(20,),(55,),(100,),(200,)]),('슈퍼트렌드',supertrend,[(10,2),(10,3),(10,4)]),
        ('ADX_DI',adx_sig,[(20,),(25,),(30,)]),('일목',ichimoku,[(False,),(True,)]),('파라볼릭',psar,[(0.01,0.1),(0.02,0.2),(0.03,0.3)])],
 '모멘텀':[('RSI되돌림',rsi_rev,[(2,10,90),(14,30,70),(14,20,80)]),('MACD',macd,[(8,21,5),(12,26,9),(19,39,9)]),('스토캐스틱',stoch,[(5,),(14,),(21,)]),
         ('볼린저돌파',lambda s:boll(s,'brk'),[(1.5,),(2,),(2.5,)]),('볼린저되돌림',lambda s:boll(s,'rev'),[(1.5,),(2,),(2.5,)]),('켈트너',keltner,[(1.5,),(2,),(2.5,)]),('피보나치',fib,[(0.382,),(0.5,),(0.618,)])],
 '구조':[('피벗',pivot,[(1,),(2,)]),('NR',nr,[(4,),(7,),(10,)]),('ATR수축돌파',squeeze,[(0.6,),(0.8,),(1.0,)]),('거래량급증',volspike,[(1.5,),(2,),(3,)])],
}
