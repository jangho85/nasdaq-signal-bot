import os, sys; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
B = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(B, 'hold_longer'), os.path.join(B, 'loss_reduction'), os.path.join(B, 'regime_router')]
import sys, pickle
from collections import defaultdict
from datetime import timedelta
import regime_lib as R, opt_lib as O
m=R.m
S1=pickle.load(open(W+'/stage1.pkl','rb'))
bars=m.load_csv(W+'/nq15_1h.csv'); lower=m.Lower(m.load_csv(W+'/nq15_5m_win.csv'))
m.prepare(bars); feat=R.build_daily(bars); sma=O.sma_feat(bars)
HOR=24*60  # 최대 약 60거래일
def run(t):
    i=t['bar_i']; b=bars[i]; close_at=b['dt']+timedelta(hours=1)
    if b['dt'].hour==22:
        entry=lower.price_at(close_at+timedelta(minutes=30)); pre=lower.between(close_at+timedelta(minutes=30),close_at+timedelta(hours=1)); j0=i+2
    else: entry=b['close']; pre=[]; j0=i+1
    if entry is None: return None
    sl=min(90.0,max(30.0,float(round(b['atr14']*1.1))))
    sg=1 if t['side']=='LONG' else -1; mfe=0.0
    for x in list(pre)+bars[j0:j0+HOR]:
        adv=(x['low']-entry) if sg==1 else (entry-x['high'])
        if adv<=-sl: break
        mfe=max(mfe,(x['high']-entry) if sg==1 else (entry-x['low']))
    return entry,sl,mfe
rows=[]
for r in R.ALL_ORDER:
    for t in S1['solo_'+r]:
        o=run(t)
        if o is None: continue
        entry,sl,mfe=o; b=bars[t['bar_i']]; s=m.sess_of(b['dt']+timedelta(hours=1))
        f=feat.get(s); v=sma.get(s)
        al200=None if not v else ((v[200][0]>v[200][1]) == (t['side']=='LONG'))
        al50=None if not v else ((v[50][0]>v[50][1]) == (t['side']=='LONG'))
        brk20=None if not f else ((b['close']>f['hi20']) if t['side']=='LONG' else (b['close']<f['lo20']))
        rows.append(dict(rule=r,side=t['side'],yr=t['dt'].year,reg=t['reg'],hr=b['dt'].hour,wd=(s.weekday()),sl=sl,mfe=mfe,R=mfe/sl,
                         al200=al200,al50=al50,brk20=brk20,adx=None if not f else f['adx'],atrp=None if not f else f['atrp_pct']))
pickle.dump(rows,open(W+'/bigrows.pkl','wb'))
print('done',len(rows))
