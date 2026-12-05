import os; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
import pickle, statistics, sys
from collections import defaultdict
from datetime import datetime, timedelta
D = pickle.load(open('' + W + '/stage2.pkl','rb')); res = D['res']
FEE=6700; PT=26800
END = max(t["dt"] for t in res['base'])
def krw(x): 
    s = '+' if x>=0 else '-'; x=abs(x); e=int(x//1e8); man=int(round((x%1e8)/1e4))
    return f"{s}{e}억 {man:,}만" if e else f"{s}{man:,}만"
def st(trs, slip=0.0):
    if not trs: return None
    p=[(t["pnl"]-slip) for t in trs]; nets=[x*PT-FEE for x in p]
    w=[x for x in p if x>0]; l=[x for x in p if x<=0]
    eq=pk=mdd=0
    for x in nets: eq+=x; pk=max(pk,eq); mdd=min(mdd,eq-pk)
    mo=defaultdict(float)
    for t,x in zip(trs,nets): mo[t["dt"].strftime('%Y-%m')]+=x
    mv=list(mo.values())
    return dict(n=len(p),win=len(w)/len(p)*100,pf=sum(w)/-sum(l) if sum(l)<0 else 99,net=sum(nets),mdd=mdd,
                mstd=statistics.pstdev(mv) if len(mv)>1 else 0, mpos=sum(1 for v in mv if v>0)/len(mv)*100, worst=min(mo.items(),key=lambda kv:kv[1]))
def per(trs, lo, hi): return [t for t in trs if lo <= t["dt"] < hi]
from datetime import timezone
tz=END.tzinfo
P = [("최근 1년", END-timedelta(days=365), END+timedelta(1)), ("최근 3년", END-timedelta(days=365*3), END+timedelta(1)),
     ("최근 5년", END-timedelta(days=365*5), END+timedelta(1)), ("전체 15년", datetime(2010,1,1,tzinfo=tz), END+timedelta(1)),
     ("2010~2019", datetime(2010,1,1,tzinfo=tz), datetime(2020,1,1,tzinfo=tz)), ("2020~2026", datetime(2020,1,1,tzinfo=tz), END+timedelta(1))]
NAMES = [('base','A. 현행 5종+빗각 (기준)'),('router','B. 라우터 주안 (6종·워크포워드, 사전 등록)'),('router5','B2. 라우터 (현행 5종만, 돈치안 없음)'),
         ('all6','C. 6종 전부 켬 (라우터 없음)'),('split','D. 참고: 고정 분할 라우터'),('kkomi','E. 참고: 꼬미 패키지 (사후 선택)')]
out=[]
for slip in (0.0,1.0,2.0):
    out.append(f"\n### 슬리피지 왕복 {slip:g}pt\n")
    out.append("| 구간 | "+" | ".join(n for _,n in NAMES)+" |"); out.append("|---"*(len(NAMES)+1)+"|")
    for pn,lo,hi in P:
        row=[pn]
        for k,_ in NAMES:
            s=st(per(res[k],lo,hi),slip)
            row.append(f"{krw(s['net'])} · {s['n']}회 · PF {s['pf']:.2f} · MDD {krw(s['mdd'])}")
        out.append("| "+" | ".join(row)+" |")
out.append("\n### 월별 편차 (슬리피지 0, 전체 15년)\n")
out.append("| 조합 | 월 손익 표준편차 | 플러스 달 비율 | 최악 월 |"); out.append("|---|---|---|---|")
for k,n in NAMES:
    s=st(res[k]); out.append(f"| {n} | {krw(s['mstd'])} | {s['mpos']:.0f}% | {s['worst'][0]} {krw(s['worst'][1])} |")
out.append("\n### 연도별 순손익 (슬리피지 0)\n")
out.append("| 연도 | "+" | ".join(n.split(' (')[0] for _,n in NAMES)+" |"); out.append("|---"*(len(NAMES)+1)+"|")
for y in range(2010,2027):
    row=[str(y)]
    for k,_ in NAMES:
        s=st([t for t in res[k] if t["dt"].year==y]); row.append(krw(s['net']) if s else '-')
    out.append("| "+" | ".join(row)+" |")
out.append("\n### 라우터 주안의 규칙별 기여 vs 기준 (15년)\n")
out.append("| 규칙 | 기준 회수 | 기준 순손익 | 라우터 회수 | 라우터 순손익 |"); out.append("|---|---|---|---|---|")
for r in ("prevday_break","ema20_pullback","daily_sr","larry","bitgak","donchian_55"):
    a=st([t for t in res['base'] if t["rule"]==r]); b=st([t for t in res['router'] if t["rule"]==r])
    out.append(f"| {r} | {a['n'] if a else 0} | {krw(a['net']) if a else '-'} | {b['n'] if b else 0} | {krw(b['net']) if b else '-'} |")
out.append("\n### 워크포워드로 꺼진 칸 수 (해마다)\n")
out.append(", ".join(f"{y}: {len(D['WF'][y])}" for y in range(2010,2027)))
out.append("\n### 2026년 적용 기준(2010~2025 학습)으로 꺼진 칸\n")
for k in sorted(D['WF'][2026]):
    n,s=D['cells_all'][k]; out.append(f"- {k[0]} {k[1]} @ {k[2]}")
print("\n".join(out))
