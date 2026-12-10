import os; W=os.environ.get('NQ15_WORK','/tmp/work')
import pickle
from datetime import timedelta
O=pickle.load(open(W+'/opt6.pkl','rb'))
PT=26800;FEE=6700
def krw(x):
    s='+' if x>=0 else '-'; x=abs(x); e=int(x//1e8); man=int(round((x%1e8)/1e4))
    return f"{s}{e}억 {man:,}만" if e else f"{s}{man:,}만"
def net(ts,slip=0): return sum((t['pnl']-slip)*PT-FEE for t in ts)
def mdd(ts):
    eq=pk=md=0
    for t in ts: eq+=t['pnl']*PT-FEE; pk=max(pk,eq); md=min(md,eq-pk)
    return md
def streak(ts):
    b=c=0
    for t in ts:
        c=c+1 if t['pnl']<=0 else 0; b=max(b,c)
    return b
yr=lambda ts,a,b:[t for t in ts if a<=t['dt'].year<=b]
END=max(t['dt'] for t in O['G1'])
print("| 설정 | 2010~19 (학습, 1pt) | 2020~26 (0pt) | 2020~26 (2pt) | 15년 (2pt) | 최근 1년 | 15년 MDD | 최장 연속 손실 | 승률 | 최대 이익 | 거래 수 | 평균 손실폭 |")
print("|---|---|---|---|---|---|---|---|---|---|---|---|")
for k,ts in O.items():
    w=sum(t['pnl']>0 for t in ts)/len(ts)*100
    print(f"| {k} | {krw(net(yr(ts,2010,2019),1))} | {krw(net(yr(ts,2020,2026)))} | {krw(net(yr(ts,2020,2026),2))} | {krw(net(ts,2))} | {krw(net([t for t in ts if t['dt']>=END-timedelta(days=365)]))} | {krw(mdd(ts))} | {streak(ts)}회 | {w:.0f}% | {max(t['pnl'] for t in ts):,.0f}pt | {len(ts)} | {-sum(t["pnl"] for t in ts if t["pnl"]<=0)/max(1,sum(t["pnl"]<=0 for t in ts)):.0f}pt |")
