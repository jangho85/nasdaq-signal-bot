import os, sys; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
B_ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(B_, 'all_combos'), os.path.join(B_, 'technique_grid'), os.path.join(B_, 'technique_scan'), os.path.join(B_, 'hold_longer'), os.path.join(B_, 'loss_reduction'), os.path.join(B_, 'regime_router')]
import sys,pickle
import numpy as np, pandas as pd
import sigs2 as G
c=G.d.c; v=c.values
ST=pickle.load(open(W+'/all/regime_states.pkl','rb')); LG=pickle.load(open(W+'/all/regime_legs.pkl','rb'))
rows=[]
for nm in ST.columns:
    s=ST[nm].values; r={'신호':nm}
    for th in (0.10,0.20):
        for dr,lab in ((-1,'하락'),(1,'상승')):
            legs=[L for L in LG[th] if L['dir']==dr]; lags=[];rem=[];n=0
            for L in legs:
                a,b=L['start'],L['end']
                hit=next((i for i in range(a,b+1) if s[i]==dr),None)
                if hit is None: continue
                n+=1; lags.append(hit-a); rem.append((v[b]/v[hit]-1)/L['chg'])
            r[f'{lab}{int(th*100)}_잡음']=f"{n}/{len(legs)}"; r[f'{lab}{int(th*100)}_지연']=np.median(lags) if lags else np.nan; r[f'{lab}{int(th*100)}_남은']=round(np.median(rem),2) if rem else np.nan
    fl=[i for i in range(1,len(s)-60) if s[i]!=s[i-1] and s[i]!=0]
    bad=sum((s[i]==-1 and v[i+60]>v[i]) or (s[i]==1 and v[i+60]<v[i]) for i in fl)
    fb=[i for i in fl if s[i]==-1]; badb=sum(v[i+60]>v[i] for i in fb)
    r['전환수']=len(fl); r['헛신호%']=round(100*bad/len(fl)); r['하락전환 헛신호%']=round(100*badb/len(fb)) if fb else np.nan
    rows.append(r)
t=pd.DataFrame(rows).set_index('신호'); pd.set_option('display.width',300); print(t.to_string())
t.to_pickle(W+'/all/regime_quality.pkl')
# 기준: 60일 뒤 하락 비율(무조건)
print('무조건 60일 뒤 하락 비율', round(100*np.mean(v[60:]<v[:-60])))
