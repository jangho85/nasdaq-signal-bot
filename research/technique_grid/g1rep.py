import os, sys; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
B_ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(B_, 'technique_scan'), os.path.join(B_, 'hold_longer'), os.path.join(B_, 'loss_reduction'), os.path.join(B_, 'regime_router')]
import pickle,glob,sys
from datetime import timedelta
base=pickle.load(open(W+'/addon.pkl','rb'))['G1']
O={}
for f in sorted(glob.glob(W+f'/grid/{sys.argv[1]}_out*.pkl')): O.update(pickle.load(open(f,'rb')))
PT=26800;FEE=6700
def net(ts,a=2010,b=2026,slip=0): return sum((t['pnl']-slip)*PT-FEE for t in ts if a<=t['dt'].year<=b)
def mdd(ts):
    eq=pk=md=0
    for t in ts: eq+=t['pnl']*PT-FEE; pk=max(pk,eq); md=min(md,eq-pk)
    return md
END=max(t['dt'] for t in base)
def y1(ts): return sum(t['pnl']*PT-FEE for t in ts if t['dt']>=END-timedelta(days=365))
m=lambda x:f"{x/1e4:+,.0f}"
def row(ts): return dict(tr=net(ts,2010,2019,1),te=net(ts,2020,2026),te2=net(ts,2020,2026,2),y=y1(ts),a2=net(ts,slip=2),md=mdd(ts),n=len(ts))
b=row(base)
print("| 설정 | 거래 | 2010~19 1pt (G1 대비) | 2020~26 0pt (G1 대비) | 2020~26 2pt (대비) | 최근 1년 (대비) | 15년 2pt | MDD | 판정 |\n|---|---|---|---|---|---|---|---|---|")
print(f"| G1 기준 | {b['n']} | {m(b['tr'])} | {m(b['te'])} | {m(b['te2'])} | {m(b['y'])} | {m(b['a2'])} | {m(b['md'])} | — |")
good=[]
for k,ts in O.items():
    r=row(ts); ok=r['tr']>b['tr'] and r['te']>b['te'] and r['te2']>=b['te2'] and r['y']>=b['y']
    if ok: good.append(k)
    print(f"| {k} | {r['n']} | {m(r['tr']-b['tr'])} | {m(r['te']-b['te'])} | {m(r['te2']-b['te2'])} | {m(r['y']-b['y'])} | {m(r['a2'])} | {m(r['md'])} | {'1차 통과' if ok else '미달'} |")
print("GOOD",good)
