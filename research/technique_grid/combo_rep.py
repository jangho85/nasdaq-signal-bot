import os, sys; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
B_ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(B_, 'technique_scan'), os.path.join(B_, 'hold_longer'), os.path.join(B_, 'loss_reduction'), os.path.join(B_, 'regime_router')]
import pickle
R=pickle.load(open(W+'/grid/combo.pkl','rb'))
m=lambda x:f"{x/1e4:+,.0f}"
def comp(k):
    g,nm,ex=k
    if g=='B1': return [('단독',nm.split('+')[1],ex)]
    if g=='B2': return [('단독',nm.split('+')[1],ex)]
    if g=='B3': return [('단독',x,'X1') for x in nm.split('&')]
    return [('단독',nm.split('→')[0],'X1')]
out=["| 묶음 | 조합 | 청산 | 거래 | 학습(1pt) | 구성 단독 최고 학습 | 2020~26 0pt | 2020~26 2pt | 최근 1년 | 15년 2pt | 통과 |","|---|---|---|---|---|---|---|---|---|---|---|"]
picks=[]
for k,r in R.items():
    if k[0]=='단독': continue
    cb=max(R[c]['tr1'] for c in comp(k))
    ok=r['tr1']>cb and r['te0']>0 and r['te2']>0 and r['y1']>0
    if ok: picks.append((k,r['tr1']))
    out.append(f"| {k[0]} | {k[1]} | {k[2]} | {r['n']} | {m(r['tr1'])} | {m(cb)} | {m(r['te0'])} | {m(r['te2'])} | {m(r['y1'])} | {m(r['a152'])} | {'**통과**' if ok else '탈락'} |")
out.append("\n단독 기준값\n\n| 기법 | 청산 | 학습(1pt) | 2020~26 0pt | 2020~26 2pt | 최근 1년 |\n|---|---|---|---|---|---|")
for k,r in R.items():
    if k[0]=='단독': out.append(f"| {k[1]} | {k[2]} | {m(r['tr1'])} | {m(r['te0'])} | {m(r['te2'])} | {m(r['y1'])} |")
open(W+'/grid/combo.md','w').write("\n".join(out))
print("\n".join(out)); picks.sort(key=lambda x:-x[1]); print(picks)
pickle.dump(picks,open(W+'/grid/combo_picks.pkl','wb'))
