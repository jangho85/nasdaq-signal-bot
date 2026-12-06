import os, sys; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
B_ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(B_, 'technique_grid'), os.path.join(B_, 'technique_scan'), os.path.join(B_, 'hold_longer'), os.path.join(B_, 'loss_reduction'), os.path.join(B_, 'regime_router')]
import sys,pickle,glob
import numpy as np, pandas as pd
from scipy.stats import norm, skew, kurtosis
import all_lib as A, fast2 as F2
df=pd.read_pickle(W+'/all/s1.pkl')
NT=len(df)
rows=[]
for f in glob.glob(W+'/all/rand_*.pkl'): rows+=pickle.load(open(f,'rb'))
rd=pd.DataFrame(rows,columns=['seed','p','side','x','trn','trk','sh','va0','va2','vak'])
rq=rd[rd.trk>=80]
mu,sd=rq.trn.mean(),rq.trn.std()
z=norm.ppf(1-1/NT); thr_norm=mu+sd*z
# 극값: 무작위 결과의 상위 꼬리를 지수분포로 보고 N회 최대 추정(보수적 대안)
q90=rq.trn.quantile(0.9); tail=rq.trn[rq.trn>q90]-q90; thr_exp=q90+tail.mean()*np.log(NT*0.1)
THR=max(thr_norm,thr_exp)
print(f"무작위 {len(rq)}개(거래80+): 평균 {mu/1e4:,.0f}만, 표준편차 {sd/1e4:,.0f}만, 최고 {rq.trn.max()/1e4:,.0f}만, 99% {rq.trn.quantile(.99)/1e4:,.0f}만")
print(f"52만회 중 최고 기대값: 정규 {thr_norm/1e4:,.0f}만, 지수꼬리 {thr_exp/1e4:,.0f}만 → 기준 {THR/1e4:,.0f}만")
# 1. 학습 상위
q=df[df.trk>=80].sort_values('trn',ascending=False)
top=q.head(1000).copy()
key=df.set_index(['ei','f','v','t','s','x'])['trn']
EN=A.ENTRIES; pos={e:i for i,e in enumerate(EN)}
def nbrs(r):
    nm,c=EN[r.ei]; a1,a2=A.AX[nm]; out=[]
    if a2 is None:
        i=a1.index(c[0]); cs=[(a1[j],) for j in (i-1,i+1) if 0<=j<len(a1)]
    else:
        i,j=a1.index(c[0]),a2.index(c[1])
        cs=[(a1[x],a2[y]) for x,y in ((i-1,j),(i+1,j),(i,j-1),(i,j+1)) if 0<=x<len(a1) and 0<=y<len(a2)]
    for cc in cs:
        if (nm,cc) in pos: out.append((pos[(nm,cc)],r.f,r.v,r.t,r.s,r.x))
    xo=A.EXIT_ORDER
    if r.x!='1H현행':
        k=xo.index(r.x)
        for kk in (k-1,k+1):
            if 1<=kk<len(xo): out.append((r.ei,r.f,r.v,r.t,r.s,xo[kk]))
    return out
plat=[]
for r in top.itertuples():
    nb=[key[k] for k in nbrs(r)]
    ok=len(nb)>0 and all(v>0 for v in nb) and np.mean(nb)>=0.5*r.trn
    plat.append(ok)
top['plateau']=plat
top['beat_rand']=top.trn>THR
# DSR
srm=(q.sh/np.sqrt(12)); V=srm.var(); g=0.5772156649
SR0=np.sqrt(V)*((1-g)*norm.ppf(1-1/NT)+g*norm.ppf(1-1/(NT*np.e)))
def dsr(r):
    nm,c=EN[r.ei]; sig=A.compose(A.entry_sig(nm,c),r.f,r.v,r.t,r.s); idx,pn,_=F2.run(sig,A.EXITS[r.x])
    y=A.YR[idx]; tr=(y>=2010)&(y<=2019)
    ms=pd.Series((pn[tr]-1)*A.PT-A.FEE).groupby(A.MON[idx][tr]).sum().reindex(A.TRM,fill_value=0.0).values
    sr=ms.mean()/ms.std(); T=len(ms); sk=skew(ms); ku=kurtosis(ms,fisher=False)
    return float(norm.cdf((sr-SR0)*np.sqrt(T-1)/np.sqrt(1-sk*sr+(ku-1)/4*sr**2)))
cand=top[top.plateau&top.beat_rand].copy()
cand['dsr']=[dsr(r) for r in cand.itertuples()]
print(f"학습 상위 1000 → 고원 {top.plateau.sum()} → 무작위 기준 통과 {len(cand)} → DSR≥0.95 {(cand.dsr>=0.95).sum()}  (SR0 월 {SR0:.3f}, 연 {SR0*np.sqrt(12):.2f})")
c2=cand[cand.dsr>=0.95].copy()
# 4. 2020~24 확인 (여기서 처음 봄)
c2['val_ok']=(c2.va0>0)&(c2.va2>0)
c3=c2[c2.val_ok]
print("2020~24 확인 통과",len(c3))
c2['entry']=[f"{EN[e][0]}{EN[e][1]}" for e in c2.ei]
pickle.dump(dict(top=top,cand=cand,c2=c2,THR=THR,SR0=SR0,rand=rd,NT=NT),open(W+'/all/sel.pkl','wb'))
pd.set_option('display.width',250); pd.set_option('display.max_columns',20)
c2['trn']=c2.trn/1e4; c2['va0']=c2.va0/1e4; c2['va2']=c2.va2/1e4
print(c2[['entry','f','v','t','s','x','trn','trk','sh','dsr','va0','va2','vak','val_ok']].head(60).to_string())
