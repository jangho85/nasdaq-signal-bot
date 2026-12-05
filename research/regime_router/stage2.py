import os; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
import sys, pickle, time
from collections import defaultdict
from datetime import datetime
sys.path.insert(0,__import__('os').path.dirname(__import__('os').path.abspath(__file__)))
import regime_lib as R
m = R.m
S1 = pickle.load(open('' + W + '/stage1.pkl','rb'))
bars = m.load_csv('' + W + '/nq15_1h.csv'); lower = m.Lower(m.load_csv('' + W + '/nq15_5m_win.csv'))
ctx = m.prepare(bars); R.CFG["feat"] = R.build_daily(bars)
FEE=6700; PT=26800
def net(t,slip=0.0): return (t["pnl"]-slip)*PT-FEE
solo = [t|{"rule":r} for r in R.ALL_ORDER for t in S1['solo_'+r]]
years = range(2010, 2027)
def cells(trs):
    c=defaultdict(list)
    for t in trs:
        if t["reg"] is not None: c[(t["rule"],t["side"],t["reg"])].append(net(t))
    return c
def off_set(c, nmin=30):
    return {k for k,v in c.items() if len(v)>=nmin and sum(v)/len(v)<=0}
WF = {y: off_set(cells([t for t in solo if t["dt"].year < y])) for y in years}
allow_wf = lambda yr,r,s,reg: (r,s,reg) not in WF[yr]
OFF_A = off_set(cells([t for t in solo if t["dt"].year < 2020]))   # 앞 학습
OFF_B = off_set(cells([t for t in solo if t["dt"].year >= 2020]))  # 뒤 학습
allow_split = lambda yr,r,s,reg: (r,s,reg) not in (OFF_A if yr >= 2020 else OFF_B)
res = {'base': S1['base'], 'all6': S1['all6']}
res['router'] = R.run(bars, lower, ctx, R.ALL_ORDER, allow=allow_wf)
res['router5'] = R.run(bars, lower, ctx, R.BASE_ORDER, allow=allow_wf)
res['split'] = R.run(bars, lower, ctx, R.ALL_ORDER, allow=allow_split)
pk = tuple(r for r in R.BASE_ORDER if r!='ema20_pullback')+('donchian_55',)
res['kkomi'] = R.run(bars, lower, ctx, pk, bottom_short=True, sl_floor=30.0)
pickle.dump({'res':res,'WF':WF,'OFF_A':OFF_A,'OFF_B':OFF_B,'cells_all':{k:(len(v),sum(v)) for k,v in cells(solo).items()}}, open('' + W + '/stage2.pkl','wb'))
print('done')
