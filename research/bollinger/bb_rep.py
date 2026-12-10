import os, sys; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
B_ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(B_, 'technique_scan'), os.path.join(B_, 'hold_longer'), os.path.join(B_, 'loss_reduction'), os.path.join(B_, 'regime_router')]
import pickle
R=pickle.load(open(W + '/bb.pkl','rb'))
NS=(10,20,30,40,50); SS=(1.5,2.0,2.5,3.0)
m=lambda x:f"{x/1e4:+,.0f}"
out=[]; picks=[]
for mode in ('돌파','되돌림'):
    for ex in ('X1','X2'):
        exn='G1식 오버나잇' if ex=='X1' else '현행 1H(01시 정리)'
        for key,lab in (('tr1','2010~19 학습 1pt'),('te0','2020~26 0pt'),('te2','2020~26 2pt'),('y1','최근 1년'),('a152','15년 2pt')):
            out.append(f"\n**{mode} · {exn} · {lab} (만 원)**\n\n| 기간＼σ | "+" | ".join(str(s) for s in SS)+" |\n|---|"+"---|"*len(SS))
            for n in NS: out.append(f"| {n} | "+" | ".join(m(R[(mode,n,s,ex)][key]) for s in SS)+" |")
        best=max(((n,s) for n in NS for s in SS),key=lambda k:R[(mode,k[0],k[1],ex)]['tr1'])
        bi,bj=NS.index(best[0]),SS.index(best[1])
        nb=[(NS[i],SS[j]) for i,j in ((bi-1,bj),(bi+1,bj),(bi,bj-1),(bi,bj+1)) if 0<=i<len(NS) and 0<=j<len(SS)]
        ok=R[(mode,*best,ex)]['tr1']>0 and all(R[(mode,*k,ex)]['tr1']>0 for k in nb)
        r=R[(mode,*best,ex)]; conf=ok and r['te0']>0 and r['te2']>0 and r['y1']>0
        out.append(f"\n→ 학습 최고: 기간 {best[0]}, σ {best[1]} · 이웃 {nb} · 고원 {'통과' if ok else '탈락'} · 확인(2020~26 0/2pt·최근 1년 플러스) {'통과' if conf else '탈락'}")
        if conf: picks.append((mode,best,nb,ex))
print("\n".join(out)); print("\nPICKS",picks)
pickle.dump(picks,open(W + '/bb_picks.pkl','wb'))
