import os, sys; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
B = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(B, 'hold_longer'), os.path.join(B, 'loss_reduction'), os.path.join(B, 'regime_router')]
import sys, pickle
from collections import defaultdict
from datetime import timedelta
import regime_lib as R
m=R.m
S1=pickle.load(open(W+'/stage1.pkl','rb'))
bars=m.load_csv(W+'/nq15_1h.csv'); lower=m.Lower(m.load_csv(W+'/nq15_5m_win.csv'))
m.prepare(bars)
HOR=72  # 최대 72개 1H 봉(약 3거래일) 안에서 판정
def mfe_r(t):
    i=t['bar_i']; b=bars[i]; close_at=b['dt']+timedelta(hours=1)
    if b['dt'].hour==22:
        entry=lower.price_at(close_at+timedelta(minutes=30)); pre=lower.between(close_at+timedelta(minutes=30),close_at+timedelta(hours=1)); j0=i+2
    else:
        entry=b['close']; pre=[]; j0=i+1
    if entry is None: return None
    sl=min(90.0,max(45.0,float(round(b['atr14']*1.1))))
    sg=1 if t['side']=='LONG' else -1
    for x in list(pre)+bars[j0:j0+HOR]:
        adv=(x['low']-entry)*sg if sg==1 else (entry-x['high'])
        fav=(x['high']-entry) if sg==1 else (entry-x['low'])
        if adv<=-sl: return ('stop', None)          # 같은 봉이면 손절 먼저
        if fav>=3*sl: return ('3R', None)
    return ('none', None)
rows=[]
for r in R.ALL_ORDER:
    for t in S1['solo_'+r]:
        o=mfe_r(t)
        if o is None: continue
        b=bars[t['bar_i']]
        rows.append(dict(rule=r,side=t['side'],yr=t['dt'].year,reg=t['reg'],hr=b['dt'].hour,wd=(b['dt']+timedelta(hours=1)-timedelta(hours=8)).weekday(),out=o[0],pnl=t['pnl']))
pickle.dump(rows,open(W+'/r3rows.pkl','wb'))
def show(key,name):
    d=defaultdict(lambda:[0,0])
    for x in rows: k=key(x); d[k][0]+=1; d[k][1]+=x['out']=='3R'
    print(f"\n[{name}] (신호 수, 3배 도달 %)")
    for k,v in sorted(d.items(),key=lambda kv:str(kv[0])): print(f"  {k}: {v[0]}회, {v[1]/v[0]*100:.1f}%")
tot=len(rows); h=sum(x['out']=='3R' for x in rows); print('전체',tot,'3R',h, f"{h/tot*100:.1f}%", '손절 먼저', sum(x['out']=='stop' for x in rows))
show(lambda x:x['rule'],'기법')
show(lambda x:(x['rule'],x['side']),'기법×방향')
show(lambda x:'2010~19' if x['yr']<2020 else '2020~26','시대')
show(lambda x:x['reg'],'레짐')
show(lambda x:{22:'23:30 진입',23:'00:00 진입'}.get(x['hr'],x['hr']),'진입 시각')
show(lambda x:'월화수목금토일'[x['wd']],'요일(거래일 기준)')
