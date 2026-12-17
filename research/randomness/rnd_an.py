import os, sys; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
B_ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(B_, 'all_combos'), os.path.join(B_, 'technique_grid'), os.path.join(B_, 'technique_scan'), os.path.join(B_, 'hold_longer'), os.path.join(B_, 'loss_reduction'), os.path.join(B_, 'regime_router')]
import pickle,numpy as np,pandas as pd
X=pd.read_pickle(W+'/all/rnd_X.pkl')
PT=26800;FEE=6700
FE=[c for c in X.columns if '_' in c and c.split('_')[-1] in ('120','480')]
tr=X.y<=2019
# 1. 설명
rows=[]
for f in FE:
    q1,q2=X.loc[tr,f].quantile([1/3,2/3])
    b=np.where(X[f]<=q1,'하',np.where(X[f]<=q2,'중','상'))
    for per,m in (('2010~19',tr),('2020~26',~tr)):
        r={'지표':f,'구간':per}
        for g in ('하','중','상'):
            s=m&(b==g); r[f'{g}_거래당만']=round(((X.pnl[s]*PT-FEE).mean())/1e4,1); r[f'{g}_3배%']=round(100*(X.pnl[s]>=3*X.slp[s]).mean(),1)
        rows.append(r)
D=pd.DataFrame(rows); pd.set_option('display.width',250); print(D.to_string())
D.to_pickle(W+'/all/rnd_desc.pkl')
# 2. 선택지
def adj(f,mode,lo_q):   # lo_q: 경계 계산용 과거 마스크
    q1,q2,q5=X.loc[lo_q,f].quantile([1/3,2/3,0.5]); v=X[f].values; p=X.pnl.values.copy(); k=np.ones(len(X),bool)
    if mode=='하위3분위끔': k=~(v<=q1)
    elif mode=='상위3분위끔': k=~(v>q2)
    elif mode=='하위절반끔': k=~(v<=q5)
    elif mode=='상위3분위넓힘': p=p+np.where(v>q2,X.d300.values,0)
    elif mode=='상위절반넓힘': p=p+np.where(v>q5,X.d300.values,0)
    k&=~np.isnan(v)|True
    return k,p
MODES=['하위3분위끔','상위3분위끔','하위절반끔','상위3분위넓힘','상위절반넓힘']
OPTS=[(None,None)]+[(f,m) for f in FE for m in MODES]
def net(k,p,a,b,s=0):
    mm=k&(X.y>=a).values&(X.y<=b).values; return float(((p[mm]-s)*PT-FEE).sum())
def mdd(k,p,a=2013):
    mm=k&(X.y>=a).values; e=np.cumsum((p[mm]*PT-FEE)); return float((e-np.maximum.accumulate(e)).min())
base_k=np.ones(len(X),bool); base_p=X.pnl.values
# 고정(2010~19 경계) 표
rows=[]
for f,m in OPTS[1:]:
    k,p=adj(f,m,tr.values)
    rows.append(dict(지표=f,방식=m,학습1pt=net(k,p,2010,2019,1)-net(base_k,base_p,2010,2019,1),확인0pt=net(k,p,2020,2026)-net(base_k,base_p,2020,2026),확인2pt=net(k,p,2020,2026,2)-net(base_k,base_p,2020,2026,2)))
FX=pd.DataFrame(rows)
for c in ['학습1pt','확인0pt','확인2pt']: FX[c]=(FX[c]/1e4).round(0)
print(FX.sort_values('학습1pt',ascending=False).head(20).to_string()); print('두 구간 모두 +:',((FX.학습1pt>0)&(FX.확인0pt>0)).sum(),'/',len(FX))
FX.to_pickle(W+'/all/rnd_fixed.pkl')
# 3. 워크포워드
wk=np.ones(len(X),bool); wp=X.pnl.values.copy(); pick={}
for Y in range(2013,2027):
    past=(X.y<Y).values
    def score(o):
        if o[0] is None: return net(base_k,base_p,2010,Y-1,1)
        k,p=adj(o[0],o[1],past); return net(k,p,2010,Y-1,1)
    best=max(OPTS,key=score); pick[Y]=best
    m=(X.y==Y).values
    if best[0] is not None:
        k,p=adj(best[0],best[1],past); wk[m]=k[m]; wp[m]=p[m]
res={}
for lab,(a,b,s) in {'2013~19':(2013,2019,0),'2020~26':(2020,2026,0),'2020~26 2pt':(2020,2026,2),'2013~26 2pt':(2013,2026,2)}.items():
    res[lab]=(round(net(wk,wp,a,b,s)/1e4),round(net(base_k,base_p,a,b,s)/1e4))
res['MDD 2013~']=(round(mdd(wk,wp)/1e4),round(mdd(base_k,base_p)/1e4))
print(res); print(pick)
pickle.dump(dict(res=res,pick=pick),open(W+'/all/rnd_wf.pkl','wb'))
