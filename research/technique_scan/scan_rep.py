import os, sys; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
B_ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(B_, 'hold_longer'), os.path.join(B_, 'loss_reduction'), os.path.join(B_, 'regime_router')]
import pickle,sys
def m(x): return f"{x/1e4:+,.0f}만"
tot=0; out=[]
for fam in ('추세','모멘텀','구조'):
    R=pickle.load(open(fW + '/scan_{fam}.pkl','rb')); tot+=len(R)
    out.append(f"\n### {fam}군\n\n| 기법 | 값 | 청산 | 거래 | 2010~19 (학습, 1pt) | 2020~26 (0pt) | 2020~26 (2pt) | 최근 1년 | 고원 통과 |\n|---|---|---|---|---|---|---|---|---|")
    names=[]
    for (n,p,e) in R:
        if n not in names: names.append(n)
    for n in names:
        for e in ('X1','X2'):
            ks=[k for k in R if k[0]==n and k[2]==e]
            best=max(ks,key=lambda k:R[k]['tr1']); idx=ks.index(best)
            nb=[ks[j] for j in (idx-1,idx+1) if 0<=j<len(ks)]
            plateau=bool(nb) and R[best]['tr1']>0 and all(R[k]['tr1']>0 for k in nb)
            for k in ks:
                r=R[k]; mark=('★' if plateau else '✗')+(' (학습 최고)') if k==best else ''
                out.append(f"| {n} | {k[1]} | {e} | {r['n']} | {m(r['tr1'])} | {m(r['te0'])} | {m(r['te2'])} | {m(r['y1'])} | {mark} |")
print(f"시험 횟수: 단독 {tot}개 설정"); print("\n".join(out))
