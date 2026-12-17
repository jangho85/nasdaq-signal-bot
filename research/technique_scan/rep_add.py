import os, sys; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
B_ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(B_, 'hold_longer'), os.path.join(B_, 'loss_reduction'), os.path.join(B_, 'regime_router')]
import pickle, statistics
from collections import defaultdict
from datetime import datetime, timedelta
O=pickle.load(open(W + '/addon.pkl','rb'))
PT=26800;FEE=6700
def krw(x):
    s='+' if x>=0 else '-'; x=abs(x); e=int(x//1e8); man=int(round((x%1e8)/1e4))
    return f"{s}{e}억 {man:,}만" if e else f"{s}{man:,}만"
def net(ts,slip=0): return sum((t['pnl']-slip)*PT-FEE for t in ts)
def mdd(ts):
    eq=pk=md=0
    for t in ts: eq+=t['pnl']*PT-FEE; pk=max(pk,eq); md=min(md,eq-pk)
    return md
def yr(ts,a,b): return [t for t in ts if a<=t['dt'].year<=b]
END=max(t['dt'] for t in O['G1'])
def last(ts,days): return [t for t in ts if t['dt']>=END-timedelta(days=days)]
print("| 설정 | 2010~19 (1pt, 학습) | 2020~26 (0pt) | 2020~26 (2pt) | 15년 (0pt) | 15년 (2pt) | 최근 1년 | 15년 MDD | 적자 연도 수 |")
print("|---|---|---|---|---|---|---|---|---|")
for k,ts in O.items():
    ys=[net([t for t in ts if t['dt'].year==y]) for y in range(2010,2027)]
    print(f"| {k} | {krw(net(yr(ts,2010,2019),1))} | {krw(net(yr(ts,2020,2026)))} | {krw(net(yr(ts,2020,2026),2))} | {krw(net(ts))} | {krw(net(ts,2))} | {krw(net(last(ts,365)))} | {krw(mdd(ts))} | {sum(y<0 for y in ys)} |")
print()
for k in O:
    print(k, " ".join(f"{y%100}:{net([t for t in O[k] if t['dt'].year==y])/1e4:+.0f}" for y in range(2010,2027)))
