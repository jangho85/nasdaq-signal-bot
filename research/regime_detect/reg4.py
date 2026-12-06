import os, sys; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
B_ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(B_, 'all_combos'), os.path.join(B_, 'technique_grid'), os.path.join(B_, 'technique_scan'), os.path.join(B_, 'hold_longer'), os.path.join(B_, 'loss_reduction'), os.path.join(B_, 'regime_router')]
import sys,pickle
import numpy as np, pandas as pd
ST=pickle.load(open(W+'/all/regime_states.pkl','rb'))
G1=pickle.load(open(W+'/addon.pkl','rb'))['G1']
PT=26800;FEE=6700
df=pd.DataFrame([dict(dt=t['dt'],side=1 if t['side']=='LONG' else -1,pnl=t['pnl']) for t in G1])
df['sess']=[(pd.Timestamp(x).tz_localize(None)-pd.Timedelta(hours=9)).normalize() for x in df.dt]
df['y']=[x.year for x in df.dt]
for nm in ST.columns: df[nm]=ST[nm].reindex(df.sess,method='ffill').values
def keep(nm,mode):
    if nm is None: return np.ones(len(df),bool)
    s=df[nm].values; k=np.ones(len(df),bool)
    if mode in ('A','C'): k&=~((s==-1)&(df.side.values==1))
    if mode in ('B','C'): k&=~((s==1)&(df.side.values==-1))
    return k
def net(k,a,b,slip=0):
    m=k&(df.y>=a)&(df.y<=b); return float(((df.pnl[m]-slip)*PT-FEE).sum())
def mdd(k,a=2010,b=2026):
    m=k&(df.y>=a)&(df.y<=b); e=np.cumsum((df.pnl[m]*PT-FEE).values); return float((e-np.maximum.accumulate(e)).min())
OPTS=[(None,None)]+[(nm,md) for nm in ST.columns for md in 'ABC']
K={o:keep(*o) for o in OPTS}
rows=[]
for o in OPTS:
    k=K[o]; rows.append(dict(신호=o[0] or '조절 없음(G1)',방식=o[1] or '-',a1019=net(k,2010,2019,1),a2026=net(k,2020,2026),a2026_2=net(k,2020,2026,2),y15_2=net(k,2010,2026,2),mdd=mdd(k),빠진거래=int((~k).sum())))
T=pd.DataFrame(rows)
# 워크포워드
wf=np.zeros(len(df),bool); pick={}
for Y in range(2013,2027):
    best=max(OPTS,key=lambda o:net(K[o],2010,Y-1,1)); pick[Y]=best
    m=(df.y==Y).values; wf[m]=K[best][m]
base=K[(None,None)]
def seg(k,a,b,s=0): return net(k,a,b,s)
wk=wf|(df.y<2013).values  # 2010~12는 비교에서 제외
res=dict(wf_1319=seg(wf,2013,2019),g1_1319=seg(base,2013,2019),wf_2026=seg(wf,2020,2026),g1_2026=seg(base,2020,2026),
         wf_2026_2=seg(wf,2020,2026,2),g1_2026_2=seg(base,2020,2026,2),wf_all2=seg(wf,2013,2026,2),g1_all2=seg(base,2013,2026,2),wf_mdd=mdd(wf,2013),g1_mdd=mdd(base,2013))
pd.set_option('display.width',250)
for c_ in ['a1019','a2026','a2026_2','y15_2','mdd']: T[c_]=(T[c_]/1e4).round(0)
print(T.sort_values('a1019',ascending=False).to_string())
print({k:round(v/1e4) for k,v in res.items()})
print({y:(p[0],p[1]) for y,p in pick.items()})
# 연도별
print('연도별 wf-g1', {Y:round((seg(wf,Y,Y)-seg(base,Y,Y))/1e4) for Y in range(2013,2027)})
pickle.dump(dict(T=T,res=res,pick=pick),open(W+'/all/regime_g1.pkl','wb'))
