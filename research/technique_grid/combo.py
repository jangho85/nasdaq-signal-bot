import os, sys; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
B_ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(B_, 'technique_scan'), os.path.join(B_, 'hold_longer'), os.path.join(B_, 'loss_reduction'), os.path.join(B_, 'regime_router')]
import sys,pickle,time
import numpy as np, pandas as pd
import fast as F, sigs2 as G
from datetime import timedelta
S=pd.Series; C,H,L,O,N,HR,T=F.C,F.H,F.L,F.O,F.N,F.HR,F.T
END=T.iloc[-1]
def st(tr):
    return dict(n=len(tr),tr1=F.stats(tr,2010,2019,1)[0],te0=F.stats(tr,2020,2026,0)[0],te2=F.stats(tr,2020,2026,2)[0],
        a152=F.stats(tr,2010,2026,2)[0],y1=sum(p*F.PT-F.FEE for t,p,s in tr if t>=END-timedelta(days=365)))
# ---- 선 청산(B4)
def run_line(sig,lline,sline):
    out=[]; i=70; used=set()
    while i<N-2:
        if HR[i] in (22,23) and sig[i]!=0:
            close_at=T.iloc[i]+pd.Timedelta(hours=1); s=(close_at-pd.Timedelta(hours=8)).normalize()
            if s in used: i+=1; continue
            sd=int(sig[i]); slp=min(90.0,max(30.0,float(round(F.ATR[i]*1.1))))
            if HR[i]==22:
                px=F.px_at(close_at+pd.Timedelta(minutes=30))
                if px is None or abs(px-C[i])>max(15.0,0.3*F.ATR[i]): i+=1; continue
                en=round(px*4)/4; a,b=F.five_between(close_at+pd.Timedelta(minutes=30),close_at+pd.Timedelta(hours=1)); i0=i+2
            else: en=round(C[i]*4)/4; a=b=0; i0=i+1
            sl=en-sd*slp; res=None
            for k in range(a,b):
                if sd==1 and F.l5[k]<=sl: res=(i0-1,sl-en); break
                if sd==-1 and F.h5[k]>=sl: res=(i0-1,en-sl); break
            if res is None:
                for j in range(i0,N):
                    if HR[j] in (23,0):
                        ln=lline[j-1] if sd==1 else sline[j-1]
                        if not np.isnan(ln):
                            if (sd==1 and ln>=O[j]) or (sd==-1 and ln<=O[j]): res=(j,(O[j]-en)*sd); break
                            sl=max(sl,ln) if sd==1 else min(sl,ln)
                    if sd==1 and L[j]<=sl: res=(j,min(O[j],sl)-en); break
                    if sd==-1 and H[j]>=sl: res=(j,en-max(O[j],sl)); break
                if res is None: res=(N-1,(C[-1]-en)*sd)
            out.append((close_at,res[1],sd)); used.add(s); i=max(res[0],i+1); continue
        i+=1
    return out
dr,fu,fd=G.supertrend_dir(10,3)
STL=np.where(dr==1,fu,np.inf); STS=np.where(dr==-1,fd,-np.inf)   # 반대 방향이면 즉시 청산
_,ps,pdr=G.psar_line(0.02,0.2)
PSL=np.where(pdr==1,ps,np.inf); PSS=np.where(pdr==-1,ps,-np.inf)
def dc(n): return S(L).rolling(n).min().values, S(H).rolling(n).max().values
D20=dc(20); D10=dc(10)
LINES={'슈퍼트렌드선':(STL,STS),'파라볼릭선':(PSL,PSS),'돈치안20채널':D20,'돈치안10채널':D10}
# ---- 진입 후보
FIN={'돈치안20':G.donchian(20),'슈퍼트렌드10_3':G.supertrend(10,3),'MACD19_39_9':G.macd(19,39,9),'볼린저돌파2':G.boll(20,2),
     '피벗R1S1':G.pivot(1,0),'ATR수축돌파1.0':G.squeeze(1.0,20),'거래량급증3':G.volspike(3,20)}
ENT={'돈치안20':FIN['돈치안20'],'볼린저20_2':FIN['볼린저돌파2'],'켈트너20_2':G.keltner(20,2),'슈퍼트렌드10_3':FIN['슈퍼트렌드10_3'],'MACD19_39_9':FIN['MACD19_39_9']}
E200=G.ema(C,200); _,_,ADX=G.adx_di(14); MC=G.ema(C,12)-G.ema(C,26)
FLT={'EMA200방향':(C>E200,C<E200),'슈퍼트렌드방향':(dr==1,dr==-1),'ADX20이상':(ADX>=20,ADX>=20),'MACD선부호':(MC>0,MC<0)}
def apply(sig,lo,sh): return np.where((sig==1)&lo,1,np.where((sig==-1)&sh,-1,0)).astype(np.int8)
m20=G.sma(C,20); sd20=S(C).rolling(20).std().values; bbw=4*sd20/m20
pct=S(bbw).rolling(120).quantile(0.2).values
S_atr=(G._A14/G._A100)<0.8
S_bbw=np.r_[False,(bbw<=pct)[:-1]]
k20=G.ema(C,20); ka=G.atr_n(20); inside=((m20+2*sd20)<(k20+1.5*ka))&((m20-2*sd20)>(k20-1.5*ka))
S_ttm=S(inside.astype(float)).shift(1).rolling(5).max().fillna(0).values>0
SQ={'ATR비율0.8':S_atr,'볼린저폭하위20%':S_bbw,'볼린저켈트너안':S_ttm}
ENT2={k:ENT[k] for k in ('돈치안20','볼린저20_2','켈트너20_2')}
def recent(a,k=3):
    lo=S((a==1).astype(float)).rolling(k,min_periods=1).max().values>0; sh=S((a==-1).astype(float)).rolling(k,min_periods=1).max().values>0; return lo,sh
def agree(a,b):
    al,as_=recent(a); bl,bs=recent(b)
    return np.where(((a==1)&bl)|((b==1)&al),1,np.where(((a==-1)&bs)|((b==-1)&as_),-1,0)).astype(np.int8)
res={}; t0=time.time()
for nm,s in ENT.items():
    for ex in ('X1','X2'): res[('단독',nm,ex)]=st(F.run(s,ex))
for nm,s in FIN.items(): res[('단독',nm,'X1')]=st(F.run(s,'X1'))
for fn,(lo,sh) in FLT.items():
    for en,s in ENT.items():
        for ex in ('X1','X2'): res[('B1',f'{fn}+{en}',ex)]=st(F.run(apply(s,lo,sh),ex))
print('B1',round(time.time()-t0),flush=True)
for qn,q in SQ.items():
    for en,s in ENT2.items():
        for ex in ('X1','X2'): res[('B2',f'{qn}+{en}',ex)]=st(F.run(np.where(q,s,0).astype(np.int8),ex))
print('B2',round(time.time()-t0),flush=True)
ks=list(FIN)
for i in range(len(ks)):
    for j in range(i+1,len(ks)): res[('B3',f'{ks[i]}&{ks[j]}','X1')]=st(F.run(agree(FIN[ks[i]],FIN[ks[j]]),'X1'))
print('B3',round(time.time()-t0),flush=True)
for en,s in FIN.items():
    for ln,(a,b) in LINES.items(): res[('B4',f'{en}→{ln}','선')]=st(run_line(s,a,b))
print('B4',round(time.time()-t0),flush=True)
pickle.dump(res,open(W+'/grid/combo.pkl','wb'))
print(sum(k[0]!='단독' for k in res))
