"""모든 조합 탐색 공통: 블록 정의·평가."""
import os, sys; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
B_ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(B_, 'technique_grid'), os.path.join(B_, 'technique_scan'), os.path.join(B_, 'hold_longer'), os.path.join(B_, 'loss_reduction'), os.path.join(B_, 'regime_router')]

import numpy as np, pandas as pd
import fast as F, fast2 as F2, sigs2 as G
N=F.N; C=F.C; HR=F.HR
YR=F2.YR
MON=pd.DatetimeIndex(F2.CLOSE_AT).to_period('M').astype(str).values
# 진입 목록: (기법, 칸)
ENTRIES=[]
for g in G.GRID:
    for c in G.cells(g): ENTRIES.append((g[1],c))
for mode in ('돌파','되돌림'):
    for n in (10,20,30,40,50):
        for s in (1.5,2.0,2.5,3.0): ENTRIES.append(('볼린저'+mode,(n,s)))
FN={g[1]:g[2] for g in G.GRID}
FN['볼린저돌파']=lambda n,s:G.boll(n,s,'돌파'); FN['볼린저되돌림']=lambda n,s:G.boll(n,s,'되돌림')
AX={g[1]:(g[3],g[4]) for g in G.GRID}
AX['볼린저돌파']=AX['볼린저되돌림']=((10,20,30,40,50),(1.5,2.0,2.5,3.0))
def entry_sig(nm,c): return FN[nm](*c)
# 방향 필터 (롱 허용, 숏 허용)
E200=G.ema(C,200)
dsma=G.d.c.rolling(200).mean().shift(1).reindex(G.sess).values   # 직전 완료 세션까지 일봉 200일선
dr,_,_=G.supertrend_dir(10,3); _,_,ADX=G.adx_di(14); MC=G.ema(C,12)-G.ema(C,26)
T_=np.ones(N,bool)
FILTERS={'없음':(T_,T_),'EMA200':(C>E200,C<E200),'일봉200일선':(C>dsma,C<dsma),'슈퍼트렌드방향':(dr==1,dr==-1),
         'ADX20이상':(ADX>=20,ADX>=20),'ADX20미만':(ADX<20,ADX<20),'MACD선부호':(MC>0,MC<0)}
RV=G._A14/G._A100
VOLS={'전부':T_,'낮음만':RV<0.8,'낮음제외':RV>=0.8,'높음만':RV>1.2,'높음제외':RV<=1.2}
TIMES={'둘다':T_,'2330만':HR==22,'0000만':HR==23}
SIDES={'롱숏':(True,True),'롱만':(True,False),'숏만':(False,True)}
EXITS={'1H현행':('X2',0,0,0),'추적150/70':('X1',150.,70.,50.),'추적200/100':('X1',200.,100.,50.),'추적300/150':('X1',300.,150.,50.),'추적400/200':('X1',400.,200.,50.)}
EXIT_ORDER=list(EXITS)
def compose(sig,f,v,t,s):
    lo,sh=FILTERS[f]; m=VOLS[v]&TIMES[t]; al,as_=SIDES[s]
    return np.where((sig==1)&lo&m&al,1,np.where((sig==-1)&sh&m&as_,-1,0)).astype(np.int8)
PT=26800; FEE=6700
TRM=sorted(set(m for m,y in zip(MON,YR) if 2010<=y<=2019))
def evaluate(idx,pn):
    y=YR[idx]; k1=pn*PT-FEE
    tr=(y>=2010)&(y<=2019); va=(y>=2020)&(y<=2024)
    trn=float(((pn[tr]-1)*PT-FEE).sum()); van0=float(k1[va].sum()); van2=float(((pn[va]-2)*PT-FEE).sum())
    # 학습 월별 샤프(1pt)
    ms=pd.Series((pn[tr]-1)*PT-FEE).groupby(MON[idx][tr]).sum().reindex(TRM,fill_value=0.0).values
    sh=float(ms.mean()/ms.std()*np.sqrt(12)) if ms.std()>0 else 0.0
    return trn,int(tr.sum()),sh,van0,van2,int(va.sum())
