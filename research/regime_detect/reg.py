import os, sys; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
B_ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(B_, 'all_combos'), os.path.join(B_, 'technique_grid'), os.path.join(B_, 'technique_scan'), os.path.join(B_, 'hold_longer'), os.path.join(B_, 'loss_reduction'), os.path.join(B_, 'regime_router')]
import sys,pickle
import numpy as np, pandas as pd
import sigs2 as G
d=G.d.copy(); c=d.c
R=c.pct_change()
def state_hyst(on_bull,on_bear):
    s=np.zeros(len(c)); cur=0
    for i,(b,e) in enumerate(zip(on_bull,on_bear)):
        if b: cur=1
        elif e: cur=-1
        s[i]=cur
    return s
def persist(sig,k):
    s=np.zeros(len(sig)); cur=0; run=0; last=0
    for i,v in enumerate(sig):
        run=run+1 if v==last else 1; last=v
        if run>=k: cur=v
        s[i]=cur
    return s
S={}
sm={n:c.rolling(n).mean() for n in (50,100,200)}
for n in (50,100,200): S[f'{n}일선 위아래']=np.sign(c-sm[n]).fillna(0).values
S['200일선 기울기']=np.sign(sm[200]-sm[200].shift(20)).fillna(0).values
S['골든·데드크로스']=np.sign(sm[50]-sm[200]).fillna(0).values
side=np.sign(c-sm[200]).fillna(0).values
for k in (3,5,10): S[f'200일선 {k}일 유지']=persist(side,k)
S['60일 신고가·신저가']=state_hyst((c>=c.rolling(60).max()).values,(c<=c.rolling(60).min()).values)
dd=c/c.rolling(252,min_periods=20).max()-1
S['고점대비 -10%/-5%']=state_hyst((dd>-0.05).values,(dd<=-0.10).values)
S['고점대비 -15%/-7%']=state_hyst((dd>-0.07).values,(dd<=-0.15).values)
vol=R.rolling(20).std(); vq=vol.rolling(252,min_periods=60).quantile(0.8)
S['변동성 상위20%']=np.where(vol>vq,-1,1)*(vq.notna().values)
r20=c/c.shift(20)-1
S['20일 -8% 급락']=state_hyst((r20>0).values,(r20<=-0.08).values)
mon=c.groupby(c.index.to_period('M')).last(); m10=mon.rolling(10).mean(); ms=np.sign(mon-m10)
# 월 신호는 그 달이 끝난 뒤 다음 달에 적용
ms_next=ms.shift(1); S['월봉 10개월선']=ms_next.reindex(c.index.to_period('M')).fillna(0).values
md=G.ema(c.values,12)-G.ema(c.values,26); S['일봉 MACD 부호']=np.sign(md)
S['50·200일선 둘 다']=np.where((c>sm[50])&(c>sm[200]),1,np.where((c<sm[50])&(c<sm[200]),-1,0))
# 모두 하루 밀어서(직전 완료 세션 기준) 세션 시작에 적용 — 월봉은 이미 전월 기준
ST=pd.DataFrame(S,index=c.index)
mcol='월봉 10개월선'
ST2=ST.shift(1); ST2[mcol]=ST[mcol]
ST2=ST2.fillna(0)
pickle.dump(ST2,open(W+'/all/regime_states.pkl','wb'))
# ---- 정답: 지그재그
def zigzag(th):
    v=c.values; idx=c.index; piv=[(0,v[0],0)]; trend=0; ext=0
    for i in range(1,len(v)):
        if trend>=0 and v[i]>v[ext]: ext=i if trend==1 or trend==0 else ext
        if trend==0:
            if v[i]>=v[0]*(1+th): trend=1; ext=i
            elif v[i]<=v[0]*(1-th): trend=-1; ext=i
            continue
        if trend==1:
            if v[i]>v[ext]: ext=i
            elif v[i]<=v[ext]*(1-th): piv.append((ext,v[ext],1)); trend=-1; ext=i
        else:
            if v[i]<v[ext]: ext=i
            elif v[i]>=v[ext]*(1+th): piv.append((ext,v[ext],-1)); trend=1; ext=i
    piv.append((ext,v[ext],trend))
    legs=[]
    for a,b in zip(piv[1:-1],piv[2:]):
        legs.append(dict(start=a[0],end=b[0],dir=-1 if a[2]==1 else 1,chg=b[1]/a[1]-1))
    return legs
out={}
for th in (0.10,0.20):
    legs=zigzag(th); out[th]=legs
    print(f"\n=== {int(th*100)}% 구간 {len(legs)}개")
    for L in legs: print(c.index[L['start']].date(),c.index[L['end']].date(),'상승' if L['dir']==1 else '하락',f"{L['chg']*100:+.0f}%")
pickle.dump(out,open(W+'/all/regime_legs.pkl','wb'))
