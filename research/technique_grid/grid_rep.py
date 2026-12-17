import os, sys; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
B_ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(B_, 'technique_scan'), os.path.join(B_, 'hold_longer'), os.path.join(B_, 'loss_reduction'), os.path.join(B_, 'regime_router')]
import sys,pickle,glob
import sigs2 as G2
R={}
for f in glob.glob(W+'/grid/g*.pkl'): R.update(pickle.load(open(f,'rb')))
m=lambda x:f"{x/1e4:+,.0f}"
tables=[]; summ=[]; picks=[]
for g in G2.GRID:
    fam,nm,fn,a1,a2,ok=g; cl=G2.cells(g)
    for ex in ('X1','X2'):
        exn='X1 G1식 오버나잇' if ex=='X1' else 'X2 현행 1H'
        def v(c,k): return R[(nm,c,ex)][k]
        best=max(cl,key=lambda c:v(c,'tr1'))
        if a2 is None:
            i=a1.index(best[0]); nb=[(a1[j],) for j in (i-1,i+1) if 0<=j<len(a1)]
        else:
            i,j=a1.index(best[0]),a2.index(best[1])
            nb=[(a1[x],a2[y]) for x,y in ((i-1,j),(i+1,j),(i,j-1),(i,j+1)) if 0<=x<len(a1) and 0<=y<len(a2) and (a1[x],a2[y]) in cl]
        pos=sum(v(c,'tr1')>0 for c in cl)
        plat=v(best,'tr1')>0 and all(v(c,'tr1')>0 for c in nb)
        r=R[(nm,best,ex)]; conf=plat and r['te0']>0 and r['te2']>0 and r['y1']>0
        summ.append(f"| {fam} | {nm} | {ex} | {pos}/{len(cl)} | {best} | {m(r['tr1'])} | {'통과' if plat else '탈락'} | {m(r['te0'])} | {m(r['te2'])} | {m(r['y1'])} | {r['n']} | {'**통과**' if conf else '탈락'} |")
        if conf: picks.append((nm,best,nb,ex))
        for key,lab in (('tr1','2010~19 학습 1pt'),('te0','2020~26 0pt'),('y1','최근 1년')):
            if a2 is None:
                tables.append(f"\n**{nm} · {exn} · {lab} (만 원)**\n\n| n | "+" | ".join(str(x) for x in a1)+" |\n|---|"+"---|"*len(a1)+"\n| 값 | "+" | ".join(m(v((x,),key)) for x in a1)+" |")
            else:
                rows=[f"\n**{nm} · {exn} · {lab} (만 원)**\n\n| 축1＼축2 | "+" | ".join(str(y) for y in a2)+" |\n|---|"+"---|"*len(a2)]
                for x in a1: rows.append(f"| {x} | "+" | ".join(m(v((x,y),key)) if (x,y) in cl else "·" for y in a2)+" |")
                tables.append("\n".join(rows))
hdr="| 묶음 | 기법 | 청산 | 학습 플러스 칸 | 학습 최고 칸 | 학습(1pt) | 고원 | 2020~26 0pt | 2020~26 2pt | 최근 1년 | 거래 수 | 확인 |\n|---|---|---|---|---|---|---|---|---|---|---|---|"
open(W+'/grid/summary.md','w').write(hdr+"\n"+"\n".join(summ))
open(W+'/grid/tables.md','w').write("\n".join(tables))
pickle.dump(picks,open(W+'/grid/picks.pkl','wb'))
print(hdr); print("\n".join(summ)); print("PICKS",picks)
