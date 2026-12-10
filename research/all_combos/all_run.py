import os, sys; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
B_ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(B_, 'technique_grid'), os.path.join(B_, 'technique_scan'), os.path.join(B_, 'hold_longer'), os.path.join(B_, 'loss_reduction'), os.path.join(B_, 'regime_router')]
import sys,pickle,time
import numpy as np, all_lib as A, fast2 as F2
part=int(sys.argv[1]); K=int(sys.argv[2]); rows=[]; t0=time.time()
for ei,(nm,c) in enumerate(A.ENTRIES):
    if ei%K!=part: continue
    base=A.entry_sig(nm,c)
    for f in A.FILTERS:
        for v in A.VOLS:
            for t in A.TIMES:
                for s in A.SIDES:
                    sig=A.compose(base,f,v,t,s)
                    for x,ex in A.EXITS.items():
                        idx,pn,sd=F2.run(sig,ex)
                        rows.append((ei,f,v,t,s,x)+A.evaluate(idx,pn))
    print(ei,nm,c,round(time.time()-t0),flush=True)
    if ei%20==part: pickle.dump(rows,open(W+f'/all/s1_{part}.pkl','wb'))
pickle.dump(rows,open(W+f'/all/s1_{part}.pkl','wb')); print('DONE',flush=True)
